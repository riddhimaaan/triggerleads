"""Check, Score, Reach (Stage 4) without the network: fake pages and the fake Treg server."""
from __future__ import annotations

import json
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_paid import PaidBase  # noqa: E402  (also points the data folder at a temp dir)

from engine import reach  # noqa: E402
from engine.check import NO_WEBSITE, apply_verdicts, check_one, parse_day  # noqa: E402
from engine.lead import Lead  # noqa: E402
from engine.paths import runs_dir  # noqa: E402
from engine.recipes import load_recipes  # noqa: E402
from engine.run import enrich, judge_apply, judge_rows  # noqa: E402
from engine.score import score  # noqa: E402
from engine.web import Page  # noqa: E402

RECIPES = load_recipes()
TODAY = date(2026, 12, 8)


def rkey(rid):
    return next(k for k, r in RECIPES.items() if r["id"] == rid)


def lead(rid="CE-1", when="2026-12-06", entity="company:acme", website="acme.io", **kw):
    return Lead(recipe=rkey(rid), trigger_id=rid, entity=entity, name=kw.pop("name", "Acme"),
                summary=kw.pop("summary", "Hiring an SDR"), proof_url=kw.pop("proof_url", "https://jobs/1"),
                when=when, website=website, **kw)


class CheckTests(unittest.TestCase):
    def status(self, l):
        return check_one(l, RECIPES[l.recipe], TODAY)

    def test_dates(self):
        self.assertEqual(parse_day("Mon, 01 Dec 2026 10:00:00 GMT"), date(2026, 12, 1))
        self.assertEqual(parse_day("2026-12-01T10:00:00Z"), date(2026, 12, 1))
        self.assertIsNone(parse_day("last week"))

    def test_statuses(self):
        self.assertEqual(self.status(lead()), ("ready", None))
        self.assertEqual(self.status(lead(proof_url=""))[1], "no proof link")
        self.assertIn("too old", self.status(lead(when="2026-10-01"))[1])  # CE-1 counts for 14 days
        self.assertEqual(self.status(lead(new=False))[0], "seen")
        self.assertEqual(self.status(lead(unproven="owner not proven")), ("dropped", "owner not proven"))
        self.assertEqual(self.status(lead(website=None)), ("dropped", NO_WEBSITE))
        self.assertEqual(self.status(lead("TH-1", entity="yt:UC1", website=None))[0], "ready")  # a creator: the channel is enough
        self.assertEqual(self.status(lead(needs_judge=True))[0], "to_judge")

    def test_state_trigger_has_no_window(self):  # 'stopped posting' is true today, whatever its date
        self.assertEqual(self.status(lead("VE-2", when="2026-06-01", entity="yt:UC1", website=None))[0], "ready")

    def test_verdicts(self):
        rows = [{"n": 1, "status": "to_judge"}, {"n": 2, "status": "to_judge"}, {"n": 3, "status": "dropped"}]
        done = apply_verdicts(rows, keep=[1], drop={2: "a designer", 3: "x"})
        self.assertEqual(done, {"kept": 1, "dropped": 1, "skipped": 1})
        self.assertEqual(rows[0]["status"], "ready")
        self.assertEqual(rows[1]["status_reason"], "Claude: a designer")
        rows = [{"n": 1, "status": "to_judge"}, {"n": 2, "status": "to_judge"}]
        done = apply_verdicts(rows, keep=[1], drop={}, notes={2: "outbound tool: also a competitor"})
        self.assertEqual((done["kept"], rows[1]["status"]), (2, "ready"))
        self.assertEqual(rows[1]["status_reason"], "Claude: outbound tool: also a competitor")  # shows in Notes


class ScoreTests(unittest.TestCase):
    def run_score(self, leads, seen=None):
        for l in leads:
            l.status = "ready"
        score(leads, RECIPES, seen, TODAY)
        return leads

    def test_fresh_job_post_is_hot(self):
        l, = self.run_score([lead(when="2026-12-07")])
        self.assertEqual(l.heat, "Hot")
        self.assertIn("(yesterday)", l.why_now)
        self.assertIn("Tip:", l.why_now)

    def test_older_job_post_is_warm(self):
        self.assertEqual(self.run_score([lead(when="2026-11-28")])[0].heat, "Warm")

    def test_state_alone_is_cold_but_stacks(self):
        alone, = self.run_score([lead("WD-1", entity="domain:acme.io")])
        self.assertEqual(alone.heat, "Cold")
        a, b = self.run_score([lead("WD-1", entity="domain:acme.io"), lead("WD-2", entity="domain:www.acme.io")])
        self.assertEqual(a.heat, "Warm")
        self.assertIn("Also:", a.why_now)

    def test_stacks_with_earlier_runs(self):
        l, = self.run_score([lead("WD-1", entity="domain:acme.io")], seen={f"{rkey('WD-4')}|domain:acme.io": "2026-11-20"})
        self.assertEqual(l.score, 4)


class ReachRules(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(reach.classify("jane@acme.io", "acme.io", True), "person")
        self.assertEqual(reach.classify("hello@acme.io", "www.acme.io", True), "generic")
        self.assertEqual(reach.classify("support@acme.io", "acme.io", True), "support")
        self.assertIsNone(reach.classify("privacy@acme.io", "acme.io", True))
        self.assertIsNone(reach.classify("jane@other.com", "acme.io", True))  # another company
        self.assertEqual(reach.classify("jane@gmail.com", "acme.io", True), "personal")  # they published it
        self.assertIsNone(reach.classify("jane@gmail.com", "acme.io", False))  # from a data vendor

    def test_creator_site_only_when_it_is_theirs(self):  # real links from the 8 Dec run
        self.assertIsNone(reach.own_site("Shaleen Shrotriya", ["open.spotify.com"]))
        self.assertIsNone(reach.own_site("The Better Men Project", ["stan.store"]))
        self.assertIsNone(reach.own_site("Pace Morby", ["sjv.io", "subto.com"]))
        self.assertEqual(reach.own_site("Luisa Zhou", ["podcasts.apple.com", "luisazhou.com"]), "luisazhou.com")
        self.assertEqual(reach.own_site("Real Estate Skills", ["realestateskills.com"]), "realestateskills.com")
        self.assertEqual(reach.own_site("Brandon Clark", ["youngla.com", "brandonclarkfitness.com"]), "brandonclarkfitness.com")
        self.assertIsNone(reach.own_site("Reuben Brooks", ["fitbossblueprint.com"]))
        self.assertEqual(reach.own_site("Krista Kathleen", ["borntocoach.org"], labelled="borntocoach.org"), "borntocoach.org")
        self.assertIsNone(reach.own_site("Health Lab", [], labelled="linktr.ee"))
        for h in ("open.spotify.com", "stan.store", "linktr.ee", "bit.ly", "t.me", "amzn.to", "sjv.io", "www.pexels.com"):
            self.assertTrue(reach.LINK_HUB.search(h), h)
        self.assertFalse(reach.LINK_HUB.search("luisazhou.com"))
        from engine.web import company_site  # CE-2 and VE-4 websites from profiles
        self.assertIsNone(company_site("https://linktr.ee/perfectted"))
        self.assertIsNone(company_site("https://www.linkedin.com/company/acme"))
        self.assertIsNone(company_site("tiny.cc/abc"))
        self.assertEqual(company_site("https://app.cognition.ai/x"), "cognition.ai")

    def test_channel_links_box(self):  # shape of the real /about page, 8 Dec
        html = ('"channelExternalLinkViewModel":{"title":{"content":"Instagram"},"link":{"content":"instagram.com/shaleenshrotriya"}}'
                '"channelExternalLinkViewModel":{"title":{"content":"linkedin"},"link":{"content":"linkedin.com/in/shaleen-s-30a91445"}}'
                '"channelExternalLinkViewModel":{"title":{"content":"My Website"},"link":{"content":"shaleen.co/start"}}')
        box = reach.about_links(html)
        self.assertEqual(box[0], ("Instagram", "https://instagram.com/shaleenshrotriya"))
        links = reach.sort_links([u for _, u in box])
        self.assertEqual(links["instagram"], "https://instagram.com/shaleenshrotriya")
        self.assertEqual(links["linkedin"], "https://linkedin.com/in/shaleen-s-30a91445")
        self.assertEqual(links["channel_sites"], ["shaleen.co"])
        self.assertTrue(reach.SITE_LABEL.search("My Website"))

    def test_emails_in(self):
        self.assertEqual(reach.emails_in('<a href="mailto:Jane@Acme.io">x</a> logo@2x.png'), ["jane@acme.io"])

    def test_pick_person(self):
        contacts = [
            {"full_name": "Sam Legal", "title": "General Counsel", "email": "sam@acme.io"},
            {"full_name": "Pat Lee", "title": "Co-Founder & CEO", "email": "pat@gmail.com"},
            {"full_name": "Old Boss", "title": "CEO", "company_domain": "previous.com"},
        ]
        p = reach.pick_person(contacts, "acme.io")
        self.assertEqual(p["name"], "Pat Lee")
        self.assertIsNone(p["email"])  # personal mailbox from a vendor: dropped, person kept

    def test_how_to_reach_order_and_labels(self):
        l = lead()
        best, label, ways = reach.how_to_reach(l, {"contact_page": "https://acme.io/contact", "linkedin": "https://linkedin.com/company/acme"})
        self.assertEqual((label, best), ("Not found", "Contact page https://acme.io/contact"))
        best, label, _ = reach.how_to_reach(l, {"public_emails": ["hello@acme.io"], "contact_page": "u"})
        self.assertEqual((label, best), ("Risky", "Email hello@acme.io (public)"))
        best, label, _ = reach.how_to_reach(l, {"email": "pat@acme.io", "email_status": "verified", "person": "Pat Lee"})
        self.assertEqual(label, "Verified")
        ask = lead("CE-5", entity="x:pat", proof_url="https://x.com/pat/status/1")
        self.assertTrue(reach.how_to_reach(ask, {"x": "https://x.com/pat"})[0].startswith("Reply to their post"))


class FreeReach(unittest.TestCase):
    PAGES = {
        "https://acme.io": '<a href="https://www.linkedin.com/company/acme-io/">in</a> <a href="https://x.com/acmeio">x</a>',
        "https://acme.io/contact": "Write to hello@acme.io or jane@acme.io. Our partner: bob@agency.com",
    }

    def setUp(self):
        self._f, self._fs = reach.fetch, reach.fetch_site

        def fake(url, timeout=10, **kw):
            if url not in self.PAGES:
                raise OSError("404")
            return Page(url, 200, "", self.PAGES[url])
        reach.fetch, reach.fetch_site = fake, (lambda d, timeout=10: fake(f"https://{d}"))

    def tearDown(self):
        reach.fetch, reach.fetch_site = self._f, self._fs

    def test_reads_company_site(self):
        class M:
            def count_free(self, *a):
                pass
        ctx = type("C", (), {"meter": M()})()
        l = lead()
        reach.free_reach_one(ctx, l)
        r = l.reach
        self.assertEqual(r["public_emails"], ["jane@acme.io", "hello@acme.io"])  # named person first, other company dropped
        self.assertEqual(r["contact_page"], "https://acme.io/contact")
        self.assertEqual(r["linkedin"], "https://www.linkedin.com/company/acme-io")
        self.assertEqual(r["x"], "https://x.com/acmeio")
        self.assertEqual(r["label"], "Risky")


class PaidReach(PaidBase):
    def row(self, **kw):
        return {"n": 1, "recipe": rkey("CE-1"), "trigger_id": "CE-1", "entity": "company:acme", "name": "Acme",
                "summary": "Hiring an SDR", "proof_url": "https://jobs/1", "when": "2026-12-06", "website": "acme.io",
                "facts": {}, "reach": {"public_emails": ["hello@acme.io"]}, **kw}

    def test_person_then_find_then_verify(self):
        self.fake.routes[reach.DECISION] = (200, {"X-Treg-Cost-Micro": "1710"}, {"contacts": [
            {"full_name": "Pat Lee", "title": "Founder", "email": "pat@otherco.com"},
            {"full_name": "Sam Ops", "title": "Office Manager", "email": "sam@acme.io"}]})
        self.fake.routes[reach.FIND] = (200, {"X-Treg-Cost-Micro": "950"}, {"output": {"email": "pat@acme.io"}})
        self.fake.routes[reach.VERIFY] = (200, {"X-Treg-Cost-Micro": "180"}, {"status": "verified"})
        c = self.ctx()
        r = reach.enrich_one(c, self.row())
        eps = [q["endpoint"] for q in self.fake.requests]
        self.assertEqual(eps, [reach.DECISION, reach.FIND, reach.VERIFY])
        self.assertEqual(self.fake.requests[0]["body"]["limit"], 3)
        self.assertEqual(self.fake.requests[1]["headers"]["X-Treg-Route-Domain-Match"], "strict")
        self.assertEqual(float(self.fake.requests[1]["headers"]["X-Treg-Route-Max-Cost"]), 0.005)
        self.assertEqual(self.fake.requests[1]["body"], {"domain": "acme.io", "full_name": "Pat Lee"})
        self.assertEqual((r["email"], r["label"], r["person"]), ("pat@acme.io", "Verified", "Pat Lee, Founder"))
        self.assertAlmostEqual(c.meter.run_spent, 0.00171 + 0.00095 + 0.00018)

    def test_off_domain_find_and_invalid(self):
        self.fake.routes[reach.DECISION] = (200, {}, {"contacts": [{"full_name": "Pat Lee", "title": "CEO"}]})
        self.fake.routes[reach.FIND] = (200, {"X-Treg-Cost-Micro": "950"}, {"output": {"email": "pat@otherco.com"}})
        r = reach.enrich_one(self.ctx(), self.row())
        self.assertIsNone(r["email"])
        self.assertEqual([q["endpoint"] for q in self.fake.requests], [reach.DECISION, reach.FIND])  # nothing to verify
        self.assertEqual(r["label"], "Risky")  # the public hello@ is still there
        self.assertIn("off-domain", r["enrich_steps"][-1])

    def test_named_person_skips_people_search(self):
        self.fake.routes[reach.FIND] = (200, {}, {"output": {"email": None}})
        row = self.row(trigger_id="CE-2", recipe=rkey("CE-2"),
                       facts={"person": "Pat Lee", "title": "VP Sales", "linkedin": "https://linkedin.com/in/pat"})
        reach.enrich_one(self.ctx(), row)
        self.assertEqual(self.fake.requests[0]["endpoint"], reach.FIND)
        self.assertEqual(self.fake.requests[0]["body"]["linkedin_url"], "https://linkedin.com/in/pat")


class RunFiles(PaidBase):
    def setUp(self):
        super().setUp()
        rows = []
        for n, (heat, status, site) in enumerate([("Hot", "ready", "acme.io"), ("Hot", "ready", "acme.io"),
                                                  ("Warm", "ready", "beta.io"), ("Hot", "to_judge", "gamma.io"),
                                                  ("Hot", "ready", None)], 1):
            rows.append({"n": n, "recipe": rkey("CE-1"), "trigger_id": "CE-1", "entity": f"company:{n}", "name": f"C{n}",
                         "summary": "s", "proof_url": "p", "when": "2026-12-06", "website": site, "facts": {},
                         "heat": heat, "status": status, "reach": {}})
        self.path = runs_dir() / "20261208-000000-test.leads.json"
        self.path.write_text(json.dumps({"run_id": "20261208-000000-test", "leads": rows}))

    def tearDown(self):
        self.path.unlink()
        super().tearDown()

    def test_enrich_dry_run_every_ready_row_once_per_company(self):
        res = enrich("000000-test", dry_run=True)
        self.assertEqual((res["rows"], res["paid_rows"]), (4, 2))  # rows 1,2,3,5; paid: acme.io and beta.io
        self.assertAlmostEqual(res["estimate"]["most_usd"], 2 * (3 * 0.000855 + 0.005 + 0.00018))
        self.assertEqual(self.fake.requests, [])
        free = enrich("000000-test", dry_run=True, free_only=True)
        self.assertEqual((free["rows"], free["paid_rows"], free["estimate"]["most_usd"]), (4, 0, 0.0))

    def test_enrich_without_treg_key_is_free_only(self):
        import os
        os.environ.pop("TREG_TOKEN", None)
        res = enrich("000000-test", dry_run=True)
        self.assertEqual(res["paid_rows"], 0)
        self.assertIn("no Treg key", res["notes"][0])

    def test_enrich_runs_free_then_paid_and_shares_the_company_result(self):
        import engine.run as run_mod

        def fake_free(ctx, leads):
            for l in leads:
                l.reach = {"public_emails": [f"hello@{l.website}"] if l.website else [], "label": "Risky"}
        self.fake.routes[reach.DECISION] = (200, {"X-Treg-Cost-Micro": "1710"}, {"contacts": [
            {"full_name": "Pat Lee", "title": "Founder", "email": "pat@acme.io"}]})
        self.fake.routes[reach.VERIFY] = (200, {"X-Treg-Cost-Micro": "180"}, {"status": "verified"})
        self.fake.routes[reach.FIND] = (200, {"X-Treg-Cost-Micro": "950"}, {"output": {"email": None}})
        real, run_mod.free_reach = run_mod.free_reach, fake_free
        try:
            res = enrich("000000-test")
        finally:
            run_mod.free_reach = real
        self.assertEqual(res["done"], [1, 2, 3, 5])
        rows = {l["n"]: l for l in json.loads(self.path.read_text())["leads"]}
        self.assertTrue(all(rows[n]["enriched"] for n in (1, 2, 3, 5)))
        self.assertEqual(rows[2]["reach"]["email"], "pat@acme.io")  # same company as row 1: no second search
        self.assertEqual(sum(q["endpoint"] == reach.DECISION for q in self.fake.requests), 2)  # acme.io, beta.io
        self.assertNotIn("enrich_steps", rows[5]["reach"])  # no website: free data only
        self.assertEqual(res["receipt"]["kind"], "enrich")
        again = enrich("000000-test", dry_run=True)
        self.assertEqual((again["rows"], again["paid_rows"]), (0, 0))  # done rows are not done again

    def test_drops_are_remembered_for_later_runs(self):
        from datetime import date, timedelta
        from engine.check import check_one
        from engine.lead import Lead
        from engine.state import Dropped
        judge_apply("000000-test", keep=[], drop={4: "a staffing agency"})
        key = f"{rkey('CE-1')}|company:4"
        why = Dropped().active()[key]
        self.assertEqual(why, "Claude: a staffing agency")
        l = Lead(recipe=rkey("CE-1"), trigger_id="CE-1", entity="company:4", name="C4", summary="s",
                 proof_url="p", when=date.today().isoformat(), needs_judge=True)
        l.new = True
        status, reason = check_one(l, RECIPES[rkey("CE-1")], date.today(), why)
        self.assertEqual((status, reason), ("dropped", "Claude: a staffing agency (an earlier run)"))
        self.assertNotIn(key, Dropped().active(date.today() + timedelta(days=Dropped.DAYS + 1)))  # forgotten later
        Dropped().path.unlink()

    def test_judge_round_trip(self):
        self.assertEqual([r["n"] for r in judge_rows("000000-test")["to_judge"]], [4])
        res = judge_apply("000000-test", keep=[4], drop={})
        self.assertEqual(res["left_to_judge"], 0)
        self.assertEqual(enrich("000000-test", dry_run=True)["rows"], 5)  # row 4 is ready now


if __name__ == "__main__":
    unittest.main()

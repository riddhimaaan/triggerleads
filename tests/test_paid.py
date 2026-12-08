"""Paid triggers (Stage 3) without spending anything: a fake Treg server plus the pure checks.

    uv run --python 3.12 --with pyyaml python -m unittest discover -s tests
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["TRIGGERLEADS_HOME"] = tempfile.mkdtemp()  # never touch the real data folder

from engine import treg  # noqa: E402
from engine.finders import chatter, linkedin, people  # noqa: E402
from engine.ledger import LimitReached, Limits, Meter, read_ledger  # noqa: E402
from engine.recipes import load_prices, load_recipes  # noqa: E402
from engine.run import Ctx, run_find  # noqa: E402
from engine.state import Seen, SubscriberHistory  # noqa: E402

PRICES = load_prices()
RECIPES = load_recipes()
NOW = time.time()


def recipe(rid):
    return next(r for r in RECIPES.values() if r["id"] == rid)


class FakeTreg:
    """Answers /call/<endpoint> from a table: endpoint -> (status, headers, body). Records every request."""

    def __init__(self):
        self.routes: dict[str, tuple[int, dict, object]] = {}
        self.requests: list[dict] = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def _serve(self):
                u = urlparse(self.path)
                ep = u.path.rsplit("/", 1)[-1]
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                fake.requests.append({"endpoint": ep, "method": self.command, "query": parse_qs(u.query),
                                      "body": body, "headers": dict(self.headers)})
                status, headers, out = fake.routes.get(ep, (404, {}, {"error": "unknown tool"}))
                data = json.dumps(out).encode()
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _serve

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.server.server_port}/call/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class PaidBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.fake = FakeTreg()
        self._base, treg.BASE = treg.BASE, self.fake.base
        os.environ["TREG_TOKEN"] = "test-token-123"

    def tearDown(self):
        treg.BASE = self._base
        os.environ.pop("TREG_TOKEN", None)
        self.fake.close()

    def ctx(self, inputs=None, **lim) -> Ctx:
        meter = Meter(PRICES, Limits(**lim), self.tmp / "ledger.jsonl", self.tmp / "runs")
        return Ctx(meter=meter, seen=Seen(self.tmp / "seen.json"), history=SubscriberHistory(),
                   inputs=inputs or {}, log=lambda m: None, files=self.tmp)


class TregClient(PaidBase):
    def test_records_real_cost_and_sends_max_cost(self):
        self.fake.routes[chatter.X] = (200, {"X-Treg-Cost-Micro": "750"}, {"output": {"data": {"items": [{"id": 1}]}}})
        c = self.ctx()
        out = treg.call(c, chatter.X, {"query": "q"}, method="POST", trigger="TH-4")
        req = self.fake.requests[0]
        self.assertEqual(req["headers"]["X-Treg-Token"], "test-token-123")
        self.assertEqual(float(req["headers"]["X-Treg-Route-Max-Cost"]), 0.002)  # usd_max for X search
        self.assertEqual(req["body"], {"query": "q"})
        self.assertAlmostEqual(out["_treg"]["cost_usd"], 0.00075)
        self.assertEqual(treg.find_list(out), [{"id": 1}])
        self.assertAlmostEqual(c.meter.run_spent, 0.00075)
        e = read_ledger(self.tmp / "ledger.jsonl")[0]
        self.assertFalse(e.get("estimated"))

    def test_no_cost_header_records_the_most(self):
        self.fake.routes[chatter.REDDIT] = (200, {}, {"posts": []})
        c = self.ctx()
        treg.call(c, chatter.REDDIT, {"query": "q", "trim": True})
        self.assertEqual(self.fake.requests[0]["query"]["trim"], ["true"])
        self.assertAlmostEqual(c.meter.run_spent, 0.00188)
        self.assertTrue(read_ledger(self.tmp / "ledger.jsonl")[0].get("estimated"))

    def test_refusal_costs_nothing(self):
        self.fake.routes[people.SEARCH] = (402, {}, {"error": "insufficient balance"})
        c = self.ctx()
        with self.assertRaises(treg.TregError) as e:
            treg.call(c, people.SEARCH, {}, method="POST", units=15)
        self.assertEqual(e.exception.status, 402)
        self.assertEqual(c.meter.run_spent, 0.0)

    def test_limit_blocks_before_any_request(self):
        c = self.ctx(per_run=0.05)
        with self.assertRaises(LimitReached):
            treg.call(c, people.SEARCH, {}, method="POST", units=15)  # 15 x $0.009 = $0.135 > $0.05
        self.assertEqual(self.fake.requests, [])

    def test_key_never_in_error(self):
        self.fake.routes[chatter.X] = (400, {}, {"error": "bad token test-token-123"})
        with self.assertRaises(treg.TregError) as e:
            treg.call(self.ctx(), chatter.X, {}, method="POST")
        self.assertNotIn("test-token-123", str(e.exception))

    def test_empty_result_flag(self):
        self.fake.routes[chatter.REDDIT] = (200, {"X-Treg-Result-State": "empty", "X-Treg-Cost-Micro": "0"}, {"posts": []})
        out = treg.call(self.ctx(), chatter.REDDIT, {"query": "q"})
        self.assertTrue(out["_treg"]["empty"])


def post(text, ts=None, author="someone", name="Some One", links=()):
    return {"platform": "x", "id": "1", "author": author, "author_name": name, "text": text,
            "url": "https://x.com/a/status/1", "ts": ts or NOW - 3600, "where": "X", "links": list(links)}


class ChatterRules(unittest.TestCase):
    since = NOW - 14 * 86400

    def test_thumbnail_ask_kept(self):
        self.assertEqual(chatter.keep("TH-4", post("Which thumbnail should I use for my new video? A or B"), self.since), (True, ""))

    def test_designer_dropped(self):
        ok, why = chatter.keep("TH-4", post("Thumbnail feedback welcome! DM me for commissions"), self.since)
        self.assertFalse(ok)
        self.assertEqual(why, "selling the same service")
        self.assertFalse(chatter.keep("TH-4", post("which thumbnail?", name="Sam | Thumbnail Designer"), self.since)[0])

    def test_old_and_off_topic(self):
        self.assertEqual(chatter.keep("TH-4", post("which thumbnail", ts=NOW - 30 * 86400), self.since)[1], "too old")
        self.assertEqual(chatter.keep("CE-5", post("great weather today"), self.since)[1], "off topic")

    def test_first_customers(self):
        self.assertTrue(chatter.keep("CE-5", post("How do I get my first 10 paying customers for my SaaS?"), self.since)[0])
        self.assertFalse(chatter.keep("CE-5", post("I help founders get their first customers. Book a call"), self.since)[0])

    def test_website_only_when_exactly_one(self):
        self.assertEqual(chatter.website_in(post("Built https://acme.io, struggling to get my first users")), "acme.io")
        self.assertIsNone(chatter.website_in(post("see https://acme.io and https://other.com")))
        self.assertIsNone(chatter.website_in(post("my https://twitter.com/me post https://i.imgur.com/x.png")))
        # a link page or a store is not their website
        self.assertIsNone(chatter.website_in(post("all my links: https://linktr.ee/acme")))
        self.assertEqual(chatter.website_in(post("https://acme.io and https://acme.gumroad.com/l/x")), "acme.io")

    def test_timestamps(self):
        self.assertEqual(chatter.to_ts(1765180800), 1765180800)
        self.assertEqual(chatter.to_ts(1765180800000), 1765180800)
        self.assertEqual(chatter.to_ts("2025-12-08T08:00:00Z"), 1765180800)
        self.assertEqual(chatter.to_ts("Mon Dec 08 08:00:00 +0000 2025"), 1765180800)
        self.assertIsNone(chatter.to_ts("soon"))


class ChatterRun(PaidBase):
    def test_finds_creator_drops_designer(self):
        ts = int(NOW - 7200)
        self.fake.routes[chatter.X] = (200, {"X-Treg-Cost-Micro": "750"}, {"output": {"data": {"items": [
            {"id": "1", "authorUsername": "creator1", "authorName": "Creator", "createdUtc": ts, "isReply": False,
             "text": "Which thumbnail is better? https://youtube.com/@creator1", "url": "https://x.com/creator1/status/1"},
            {"id": "2", "authorUsername": "thumbpro", "authorName": "Thumbnail Designer", "createdUtc": ts,
             "isReply": False, "text": "Which thumbnail wins? DM me"},
            {"id": "3", "authorUsername": "replier", "createdUtc": ts, "isReply": True, "text": "which thumbnail"},
        ]}}})
        self.fake.routes[chatter.REDDIT] = (200, {"X-Treg-Cost-Micro": "1880"}, {"posts": []})
        c = self.ctx()
        r = recipe("TH-4")
        leads = chatter.run(c, [r])
        self.assertEqual([l.entity for l in leads], ["x:creator1"])
        self.assertEqual(leads[0].facts["channel_url"], "https://youtube.com/@creator1")
        n = len(r["hit_when"]["searches"])
        self.assertEqual(len(self.fake.requests), 2 * n)
        self.assertAlmostEqual(c.meter.run_spent, n * (0.00075 + 0.00188))

    def test_out_of_money_stops_quietly(self):
        self.fake.routes[chatter.X] = (402, {}, {"error": "balance"})
        c = self.ctx()
        self.assertEqual(chatter.run(c, [recipe("CE-5")]), [])
        self.assertEqual(len(self.fake.requests), 1)
        self.assertTrue(any("balance" in n for n in c.notes))


class PeopleRules(unittest.TestCase):
    rules = recipe("CE-2")["hit_when"]
    today = date(2026, 12, 8)

    def person(self, title, start, band="11-50", site="https://acme.io"):
        return {"basic_profile": {"name": "Pat Lee"}, "experience": {"employment_details": {"current": [
            {"name": "Acme", "title": title, "start_date": start, "company_headcount_range": band, "company_website": site}]}}}

    def test_bands(self):
        self.assertEqual(people.bands_for(11, 200), ["11-50", "51-200"])

    def test_body(self):
        b = people.build_body(self.rules, self.today, 15, "United States")
        self.assertEqual(b["limit"], 15)
        conds = b["filters"]["conditions"]
        self.assertEqual(len(conds[0]["conditions"]), len(self.rules["titles"]))
        self.assertEqual(conds[1]["value"], "2026-09-09")
        self.assertEqual(conds[2]["value"], ["11-50", "51-200"])
        self.assertIn("experience.employment_details.current", b["fields"])

    def test_matching(self):
        ok = lambda *a, **k: people.matching_role(self.person(*a, **k), self.rules, self.today)
        self.assertIsNotNone(ok("VP of Sales", "2026-11-01")[0])
        self.assertIsNotNone(ok("Vice President, Sales", "2026-11-01")[0])
        self.assertIsNotNone(ok("Head of Growth", "2026-10-01")[0])
        self.assertIn("dropped", ok("VP Sales Engineering", "2026-11-01")[1])
        self.assertIn("dropped", ok("Regional VP Sales", "2026-11-01")[1])
        self.assertEqual(ok("VP Sales", "2026-01-01")[1], "started too long ago")
        self.assertEqual(ok("VP Sales", "2026-11-01", band="501-1000")[1], "company size 501-1000")
        self.assertIsNone(ok("Sales Manager", "2026-11-01")[0])


class PeopleRun(PaidBase):
    def test_one_search_priced_by_limit(self):
        start = (date.today() - timedelta(days=20)).isoformat()
        self.fake.routes[people.SEARCH] = (200, {"X-Treg-Cost-Micro": "18000"}, {"total_count": 900, "profiles": [
            {"basic_profile": {"name": "Pat Lee"}, "experience": {"employment_details": {"current": [
                {"name": "Acme", "title": "VP Sales", "start_date": start, "company_headcount_range": "51-200",
                 "company_website": "https://www.acme.io/"}]}},
             "social_handles": {"professional_network_identifier": {"profile_url": "https://linkedin.com/in/pat"}}},
            {"basic_profile": {"name": "No Site"}, "experience": {"employment_details": {"current": [
                {"name": "Beta", "title": "Head of Sales", "start_date": start, "company_headcount_range": "11-50"}]}}},
        ]})
        c = self.ctx({"max_people": 2})
        leads = people.run(c, [recipe("CE-2")])
        req = self.fake.requests[0]
        self.assertEqual(req["body"]["limit"], 2)
        self.assertAlmostEqual(float(req["headers"]["X-Treg-Route-Max-Cost"]), 0.018)
        self.assertEqual(leads[0].website, "acme.io")
        self.assertEqual(leads[0].proof_url, "https://linkedin.com/in/pat")
        self.assertIsNone(leads[1].website)  # no company site: check_one drops it as 'Website not found'


class LinkedInRules(unittest.TestCase):
    def test_group_by_author(self):
        a = {"id": "1", "publicIdentifier": "pat", "type": "profile", "name": "Pat Lee"}
        posts = [{"id": "p1", "author": a, "postedAt": {"timestamp": (NOW - 86400) * 1000}, "linkedinUrl": "u1"},
                 {"id": "p2", "author": a, "postedAt": {"date": datetime.fromtimestamp(NOW - 2 * 86400, timezone.utc).isoformat()}},
                 {"id": "p3", "author": a, "postedAt": {"timestamp": (NOW - 40 * 86400) * 1000}},
                 {"id": "p4", "author": {"id": "9", "type": "company"}, "postedAt": {"timestamp": NOW * 1000}}]
        g = linkedin.group_by_author(posts, NOW)
        self.assertEqual(list(g), ["pat"])
        self.assertEqual(len(g["pat"]["posts"]), 2)

    def test_candidate(self):
        self.assertTrue(linkedin.is_candidate({"info": "Founder & CEO at Acme"})[0])
        self.assertFalse(linkedin.is_candidate({"info": "Founder, video editing agency"})[0])
        self.assertFalse(linkedin.is_candidate({"info": "Marketing Manager"})[0])

    def test_name_matches_channel(self):
        self.assertTrue(linkedin.name_matches_channel("Pat Lee", "Pat Lee"))
        self.assertTrue(linkedin.name_matches_channel("Pat Lee", "PatLee Official"))
        self.assertFalse(linkedin.name_matches_channel("Pat Lee", "Pat's Kitchen"))


class RunPlanning(unittest.TestCase):
    def test_no_key_skips_paid_triggers(self):
        os.environ.pop("TREG_TOKEN", None)
        res = run_find("cold-email-agency", ["CE-2", "CE-5"], {}, log=lambda m: None, dry_run=True)
        self.assertEqual(res["would_run"], {})
        self.assertEqual(res["estimate"]["usual_usd"], 0.0)
        self.assertTrue(all("Treg key" in n for n in res["notes"]))

    def test_dry_run_estimate(self):
        os.environ["TREG_TOKEN"] = "x"
        try:
            res = run_find("cold-email-agency", ["CE-2", "CE-5"], {"max_people": 10}, log=lambda m: None, dry_run=True)
        finally:
            os.environ.pop("TREG_TOKEN", None)
        self.assertEqual(res["would_run"], {"people": ["CE-2"], "chatter": ["CE-5"]})
        n = len(recipe("CE-5")["hit_when"]["searches"])
        self.assertAlmostEqual(res["estimate"]["usual_usd"], 10 * 0.009 + n * (0.0004 + 0.00188), places=6)
        self.assertAlmostEqual(res["estimate"]["most_usd"], 10 * 0.009 + n * (0.002 + 0.00188), places=6)
        self.assertEqual(res["run_id"], None)  # nothing recorded


if __name__ == "__main__":
    unittest.main()

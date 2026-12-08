"""Tests for the free trigger rules, with made-up data (no network)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.finders import youtube as yt  # noqa: E402
from engine.finders.domains import lookalike_candidates, sample_for_pages, sending_domain_owner  # noqa: E402
from engine.finders.jobs import filter_posts, size_band  # noqa: E402
from engine.finders.launches import parse_feed  # noqa: E402
from engine.finders.news import NAME_FUNDED, website_from_article  # noqa: E402
from engine.finders.websites import site_facts  # noqa: E402
from engine.recipes import load_recipes  # noqa: E402
from engine.web import name_matches_domain, site_of  # noqa: E402

R = {r["id"]: r for r in load_recipes().values()}
NOW = 1_800_000_000.0
DAY = 86400


def rules(rid):
    return R[rid]["hit_when"] | {"fresh_within_days": R[rid].get("fresh_within_days")}


def channel(subs, videos):
    """videos: list of (age_days, views), newest first."""
    return {"id": "UC123", "name": "Test", "subs": subs, "subs_source": "channel page",
            "videos": [{"id": f"v{i}", "title": f"Video {i}", "views": v, "age_days": a, "ts": NOW - a * DAY}
                       for i, (a, v) in enumerate(videos)]}


class YouTubeRules(unittest.TestCase):
    def test_new_channel_weekly(self):
        ch = channel(2000, [(3 + 7 * i, 1000) for i in range(8)])  # 8 videos, oldest 52 days
        self.assertIsNotNone(yt.check_new_channel(ch, rules("VE-1")))

    def test_new_channel_too_small_or_too_old(self):
        self.assertIsNone(yt.check_new_channel(channel(300, [(3 + 7 * i, 100) for i in range(8)]), rules("VE-1")))
        self.assertIsNone(yt.check_new_channel(channel(2000, [(3 + 15 * i, 100) for i in range(8)]), rules("VE-1")))

    def test_new_channel_needs_whole_history(self):  # 60 videos = we may not have seen the first one
        self.assertIsNone(yt.check_new_channel(channel(9000, [(1 + i, 100) for i in range(60)]), rules("VE-1")))

    def test_stopped_posting(self):
        ch = channel(5000, [(30, 900), (37, 900), (44, 900), (51, 900), (58, 900)])
        h = yt.check_stopped(ch, rules("VE-2"))
        self.assertIsNotNone(h)
        self.assertEqual(h["facts"]["days_since_last_video"], 30)

    def test_stopped_needs_regular_posting_before(self):
        ch = channel(5000, [(30, 900), (200, 900), (300, 900)])
        self.assertIsNone(yt.check_stopped(ch, rules("VE-2")))

    def test_still_posting_is_not_stopped(self):
        self.assertIsNone(yt.check_stopped(channel(5000, [(5, 900), (12, 900), (19, 900), (26, 900)]), rules("VE-2")))

    def test_views_dropping(self):
        vids = [(8 + i * 3, 1000) for i in range(5)] + [(30 + i * 3, 4000) for i in range(10)]
        self.assertIsNotNone(yt.check_views_dropping(channel(20000, vids), rules("VE-3")))

    def test_views_dropping_ignores_tiny_channels(self):
        vids = [(8 + i * 3, 50) for i in range(5)] + [(30 + i * 3, 200) for i in range(10)]  # median 200 < 500
        self.assertIsNone(yt.check_views_dropping(channel(20000, vids), rules("VE-3")))

    def test_milestone_first_run_and_later(self):
        self.assertIsNotNone(yt.check_milestone(channel(10_400, []), rules("VE-6"), None))
        self.assertIsNone(yt.check_milestone(channel(12_000, []), rules("VE-6"), None))
        self.assertIsNotNone(yt.check_milestone(channel(12_000, []), rules("VE-6"), ("2026-11-01", 9_500)))
        self.assertIsNone(yt.check_milestone(channel(12_000, []), rules("VE-6"), ("2026-11-01", 10_500)))

    def test_low_views_vs_subs(self):
        vids = [(8 + i * 3, 3000) for i in range(10)]
        self.assertIsNotNone(yt.check_low_views(channel(50_000, vids), rules("TH-1")))   # 6%
        self.assertIsNone(yt.check_low_views(channel(20_000, vids), rules("TH-1")))      # 15%

    def test_one_hit_then_drop(self):
        vids = [(8, 1000), (12, 1100), (20, 9000)] + [(25 + 4 * i, 1000) for i in range(10)]
        h = yt.check_one_hit(channel(20_000, vids), rules("TH-3"), NOW)
        self.assertIsNotNone(h)
        self.assertEqual(h["facts"]["hit_views"], 9000)

    def test_one_hit_still_going_is_not_a_drop(self):
        vids = [(8, 6000), (12, 6000), (20, 9000)] + [(25 + 4 * i, 1000) for i in range(10)]
        self.assertIsNone(yt.check_one_hit(channel(20_000, vids), rules("TH-3"), NOW))


class JobRules(unittest.TestCase):
    def test_size_band(self):
        self.assertEqual(size_band("11 to 50"), (11, 50))
        self.assertEqual(size_band("10,000+"), (10000, 10**9))
        self.assertIsNone(size_band(None))

    def test_filters(self):
        posts = [
            {"company": "Acme SaaS", "title": "Founding SDR"},
            {"company": "Acme SaaS", "title": "Founding SDR"},                 # duplicate
            {"company": "Robert Half", "title": "SDR"},                       # staffing
            {"company": "BigCo", "title": "BDR", "company_num_employees": "1,001 to 5,000"},
            {"company": "Shop", "title": "Cashier"},                          # wrong title
        ]
        kept, dropped = filter_posts("CE-1", posts)
        self.assertEqual([p["company"] for p in kept], ["Acme SaaS"])
        self.assertEqual(dropped, {"staffing firm or competitor": 1, "company too big": 1, "wrong title": 1})

    def test_video_agencies_are_competitors(self):
        kept, _ = filter_posts("VE-5", [{"company": "Bright Productions", "title": "Video Editor"},
                                        {"company": "Jane Doe Coaching", "title": "YouTube Video Editor"}])
        self.assertEqual([p["company"] for p in kept], ["Jane Doe Coaching"])


class DomainRules(unittest.TestCase):
    def test_lookalikes(self):
        r = rules("CE-3")
        c = lookalike_candidates(["getacme.com", "acmehq.io", "thebest.com", "getmy-shop.com", "random.com"],
                                 r["prefixes"], r["suffixes"])
        self.assertEqual({(x["domain"], x["brand"]) for x in c}, {("getacme.com", "acme"), ("acmehq.io", "acme")})

    def test_sending_domain_owner(self):
        self.assertEqual(sending_domain_owner("acme.com", {"moved_to": "www.acme.com"}), "redirects to brand")
        self.assertEqual(sending_domain_owner("acme.com", {"moved_to": "other.com"}), "redirects elsewhere")
        self.assertEqual(sending_domain_owner("acme.com", {"error": "timeout"}), "no site")
        self.assertEqual(sending_domain_owner("acme.com", {"words": 5, "parked": False}), "no site")
        self.assertEqual(sending_domain_owner("acme.com", {"words": 400, "parked": False}), "own website")

    def test_site_of(self):
        self.assertEqual(site_of("https://app.acme.com/x"), "acme.com")
        self.assertEqual(site_of("https://acme.vercel.app/"), "acme.vercel.app")
        self.assertEqual(site_of("shop.acme.co.uk"), "acme.co.uk")

    def test_sample_skips_junk(self):
        s = sample_for_pages(["acme.com", "x1y2z3w4.com", "a-b-c.com", "verylongdomainnamethatisjunk.com",
                              "acme.xyz", "bright.io"], 10, "2026-12-07")
        self.assertEqual(sorted(s), ["acme.com", "bright.io"])


class WebsiteRules(unittest.TestCase):
    def test_old_footer_and_wix(self):
        page = '<html><meta name="viewport"><img src="https://static.wixstatic.com/x.png"><footer>© 2021 Acme</footer></html>'
        f = site_facts("acme.com", page, "", "https://acme.com", this_year=2026)
        self.assertEqual(f["copyright_year"], 2021)
        self.assertIn("wix", f["tech"])
        self.assertTrue(f["viewport"])

    def test_year_range_takes_latest(self):
        f = site_facts("a.com", "<p>Copyright 2015 - 2026 A</p>", "", "https://a.com", this_year=2026)
        self.assertEqual(f["copyright_year"], 2026)

    def test_coming_soon_words(self):
        f = site_facts("n.com", "<h1>Coming soon</h1><p>Join the waitlist</p>", "", "https://n.com",
                       soon_words=rules("WD-5")["soon_words"])
        self.assertEqual(f["soon_words"], ["coming soon", "join the waitlist"])


class NewsRules(unittest.TestCase):
    def test_name_from_headline(self):
        self.assertEqual(NAME_FUNDED.match("QIZ Security Raises $19 Million in Series A").group(1), "QIZ Security")
        self.assertEqual(NAME_FUNDED.match("Pangram raises $50M in Series A Funding").group(1), "Pangram")

    def test_name_matches_domain(self):
        self.assertTrue(name_matches_domain("QIZ Security", "qizsecurity.com"))
        self.assertTrue(name_matches_domain("JusToken", "www.justoken.com"))
        self.assertTrue(name_matches_domain("Acme", "getacme.com"))
        self.assertFalse(name_matches_domain("Acme", "acmetools.com"))
        self.assertFalse(name_matches_domain("Augment", "augmentcode.com"))
        self.assertFalse(name_matches_domain("AI", "ai.com"))

    def test_website_from_article_links(self):
        html = '<a href="https://www.pangram.com/">Pangram</a><a href="https://twitter.com/pangram">x</a>'
        self.assertEqual(website_from_article("Pangram", "https://www.finsmes.com/x.html", html), "pangram.com")

    def test_article_on_own_site(self):
        self.assertEqual(website_from_article("Blue Origin", "https://www.blueorigin.com/news/x", ""), "blueorigin.com")

    def test_no_link_means_no_website(self):
        self.assertIsNone(website_from_article("Cymbiotika", "https://news.example.com/x", '<a href="https://other.com">'))

    def test_two_matches_is_ambiguous(self):
        html = '<a href="https://acme.com">a</a><a href="https://getacme.com">b</a>'
        self.assertIsNone(website_from_article("Acme", "https://news.example.com/x", html))


class LaunchFeed(unittest.TestCase):
    def test_parse(self):
        xml = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <published>2026-12-06T16:37:07-08:00</published>
          <link rel="alternate" type="text/html" href="https://www.producthunt.com/products/verduni"/>
          <title>Verduni</title>
          <content type="html">&lt;p&gt;Tap-to-translate PDF reader&lt;/p&gt;&lt;p&gt;&lt;a href="x"&gt;Discussion&lt;/a&gt;</content>
          <author><name>Dax</name></author></entry></feed>"""
        e = parse_feed(xml)[0]
        self.assertEqual((e["name"], e["published"], e["maker"]), ("Verduni", "2026-12-06", "Dax"))
        self.assertEqual(e["tagline"], "Tap-to-translate PDF reader")


if __name__ == "__main__":
    unittest.main()

"""Tests for the cost meter. Run from the plugin folder:

    uv run --with pyyaml python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.ledger import Limits, LimitReached, Meter, UnpricedTool, estimate, read_ledger, spend_summary  # noqa: E402
from engine.recipes import load_prices, validate  # noqa: E402

PRICES = load_prices()


class Clock:
    def __init__(self, t: datetime):
        self.t = t

    def __call__(self) -> datetime:
        return self.t


class MeterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.ledger = self.tmp / "ledger.jsonl"
        self.runs = self.tmp / "runs"
        self.clock = Clock(datetime(2026, 12, 8, 10, 0).astimezone())

    def meter(self, **lim) -> Meter:
        return Meter(PRICES, Limits(**lim), self.ledger, self.runs, now=self.clock)

    def test_records_actual_cost(self):
        m = self.meter()
        with m.charge("treg", "crustdata.people.search", units=15, trigger="CE-2") as c:
            c.actual = 0.135
        entries = read_ledger(self.ledger)
        self.assertEqual(len(entries), 1)
        self.assertAlmostEqual(entries[0]["usd"], 0.135)
        self.assertFalse(entries[0]["estimated"])
        self.assertAlmostEqual(m.run_spent, 0.135)

    def test_unknown_cost_records_the_most_it_could_be(self):
        m = self.meter()
        with m.charge("treg", "crustdata.people.search", units=10):
            pass
        e = read_ledger(self.ledger)[0]
        self.assertAlmostEqual(e["usd"], 0.09)
        self.assertTrue(e["estimated"])

    def test_run_limit_stops_before_the_call(self):
        m = self.meter(per_run=0.10)
        called = []
        with self.assertRaises(LimitReached) as ctx:
            with m.charge("treg", "crustdata.people.search", units=15):  # up to $0.135
                called.append(1)
        self.assertEqual(called, [])
        self.assertEqual(ctx.exception.scope, "per-run")
        self.assertEqual(read_ledger(self.ledger), [])

    def test_hold_counts_against_the_limit(self):
        # a hold counts in full, even if the real charge is small
        m = self.meter(per_run=0.05)
        with self.assertRaises(LimitReached):
            with m.charge("treg", "getleadsio.people.decision_makers", hold_usd=0.0855):
                pass

    def test_waterfall_uses_max_cost_as_hold(self):
        m = self.meter(per_run=0.004)
        with self.assertRaises(LimitReached):  # our cap per call is $0.005
            with m.charge("treg", "treg.people.email.find", step="reach"):
                pass
        with m.charge("treg", "treg.people.email.find", step="reach", hold_usd=0.003) as c:
            c.actual = 0.00095
        self.assertAlmostEqual(m.run_spent, 0.00095)

    def test_daily_limit_includes_earlier_runs(self):
        first = self.meter()
        with first.charge("treg", "harvestapi.linkedin.post.search", units=60) as c:
            c.actual = 0.12
        first.finish()
        second = self.meter(per_day=0.15)
        self.assertAlmostEqual(second.day_spent, 0.12)
        with self.assertRaises(LimitReached) as ctx:
            with second.charge("treg", "harvestapi.linkedin.post.search", units=60):
                pass
        self.assertEqual(ctx.exception.scope, "daily")

    def test_yesterday_does_not_count_today(self):
        first = self.meter()
        with first.charge("treg", "anyapi.x.search.posts") as c:
            c.actual = 0.0004
        self.clock.t += timedelta(days=1)
        self.assertEqual(self.meter().day_spent, 0.0)
        self.assertAlmostEqual(self.meter().month_spent, 0.0004)

    def test_unpriced_tool_is_refused(self):
        m = self.meter()
        with self.assertRaises(UnpricedTool):
            with m.charge("treg", "no.such.endpoint"):
                pass

    def test_free_calls_counted_not_written(self):
        m = self.meter()
        for _ in range(3):
            m.count_free("yt-dlp", "channel-videos")
        self.assertEqual(read_ledger(self.ledger), [])
        self.assertEqual(m.calls["yt-dlp:channel-videos"], 3)

    def test_failed_call_is_still_recorded(self):
        m = self.meter()
        with self.assertRaises(RuntimeError):
            with m.charge("treg", "anyapi.x.search.posts"):
                raise RuntimeError("timeout")
        e = read_ledger(self.ledger)[0]
        self.assertTrue(e["estimated"])
        self.assertIn("timeout", e["error"])

    def test_failed_call_marked_free_costs_nothing(self):
        m = self.meter()
        with self.assertRaises(RuntimeError):
            with m.charge("treg", "anyapi.x.search.posts") as c:
                c.actual = 0.0  # tool said: not charged
                raise RuntimeError("402")
        self.assertEqual(m.run_spent, 0.0)

    def test_receipt(self):
        m = self.meter()
        with m.charge("treg", "anyapi.x.search.posts", trigger="TH-4", step="find") as c:
            c.actual = 0.0004
        with m.charge("treg", "filtrat.people.email.verify", step="reach") as c:
            c.actual = 0.00018
        r = m.finish(leads=10, actionable=4)
        saved = json.loads((self.runs / f"{m.run_id}.json").read_text())
        self.assertEqual(saved, r)
        self.assertAlmostEqual(r["spent_usd"], 0.0006, places=4)
        self.assertAlmostEqual(r["by_step"]["reach"], 0.0002, places=4)
        self.assertAlmostEqual(r["cost_per_actionable_lead"], 0.0001, places=4)

    def test_spend_summary(self):
        m = self.meter()
        with m.charge("treg", "anyapi.x.search.posts") as c:
            c.actual = 0.0004
        with m.charge("treg", "harvestapi.linkedin.post.search", units=2):
            pass  # estimated
        m.finish(leads=2)
        s = spend_summary(self.ledger, self.runs, now=self.clock.t)
        self.assertAlmostEqual(s["today_usd"], 0.0084, places=4)
        self.assertEqual(set(s["month_by_provider"]), {"treg"})
        self.assertAlmostEqual(s["estimated_usd_month"], 0.008, places=4)
        self.assertEqual(len(s["last_runs"]), 1)

    def test_corrupt_ledger_line_is_skipped(self):
        self.ledger.write_text('{"ts": "2026-12-08T09:00:00+00:00", "provider": "treg", "usd": 0.01}\n{broken\n')
        self.assertEqual(len(read_ledger(self.ledger)), 1)


class EstimateTests(unittest.TestCase):
    def test_estimate_usual_and_most(self):
        est = estimate(PRICES, [
            {"tool": "treg", "endpoint": "getleadsio.people.decision_makers", "units": 5},
            {"tool": "treg", "endpoint": "treg.people.email.find", "units": 2},
            {"tool": "treg", "endpoint": "no.such.endpoint", "units": 10},
        ])
        self.assertAlmostEqual(est["usual_usd"], 5 * 0.000855 + 2 * 0.00095, places=6)
        self.assertAlmostEqual(est["most_usd"], 5 * 0.000855 + 2 * 0.005, places=6)
        self.assertEqual(est["unpriced"], ["treg/no.such.endpoint"])


class FilesTests(unittest.TestCase):
    def test_recipe_and_offer_files_are_consistent(self):
        self.assertEqual(validate(), [])


if __name__ == "__main__":
    unittest.main()

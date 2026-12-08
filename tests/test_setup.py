"""Stage 6: what /setup saves and checks. Nothing real is called."""
from __future__ import annotations

import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_paid  # noqa: E402,F401  (points the data folder at a temp dir)
from test_sheet import FakeSheet  # noqa: E402

from engine import setup as su  # noqa: E402
from engine import sheet as sh  # noqa: E402
from engine.paths import profile_file  # noqa: E402
from engine.profile import DEFAULTS, load_profile  # noqa: E402
from engine.recipes import load_offers, load_recipes  # noqa: E402
from engine.run import run_find  # noqa: E402

RECIPES, OFFERS = load_recipes(), load_offers()


def by_id(rid):
    return next(r for r in RECIPES.values() if r["id"] == rid)


class Needs(unittest.TestCase):
    def test_what_each_trigger_needs(self):
        self.assertEqual(su.recipe_needs(by_id("TH-4")), ["Treg key (paid)"])
        self.assertIn("YouTube niche keywords", su.recipe_needs(by_id("VE-1")))
        self.assertIn("YouTube niche keywords", su.recipe_needs(by_id("VE-4")))
        self.assertIn("free Google PageSpeed key", su.recipe_needs(by_id("WD-2")))
        self.assertEqual(su.recipe_needs(by_id("CE-4")), [])

    def test_missing_counts_offers_with_all_triggers(self):
        p = {**DEFAULTS, "offers": ["web-design"], "triggers": {},
             "inputs": {**DEFAULTS["inputs"], "queries": [], "sites": None}}
        self.assertEqual(su.missing_inputs(p, RECIPES, OFFERS), ["a list of business websites"])
        p["triggers"] = {"web-design": [by_id("WD-3")["key"]]}
        self.assertEqual(su.missing_inputs(p, RECIPES, OFFERS), [])


class Settings(unittest.TestCase):
    def apply(self, **kw):
        return su.apply_settings(load_profile(), OFFERS, RECIPES, **kw)

    def test_ids_become_keys_and_offers_are_added(self):
        p = self.apply(triggers={"youtube-thumbnails": ["th-1", "TH-3", "TH-1"]})
        self.assertEqual(p["offers"], ["youtube-thumbnails"])
        self.assertEqual(p["triggers"]["youtube-thumbnails"], [by_id("TH-1")["key"], by_id("TH-3")["key"]])

    def test_refuses_bad_values(self):
        for kw, word in ((dict(offers=["nope"]), "Unknown offer"),
                         (dict(triggers={"web-design": ["TH-1"]}), "Not a trigger for Web design"),
                         (dict(triggers={"cold-email-agency": ["CE-6"]}), "Not a trigger"),  # not working: hidden
                         (dict(limits={"per_run": 5}), "per run <= per day"),
                         (dict(limits={"per_week": 1}), "Unknown limit"),
                         (dict(sites="/no/such/file.txt"), "No file")):
            with self.assertRaises(ValueError, msg=str(kw)) as e:
                self.apply(**kw)
            self.assertIn(word, str(e.exception))

    def test_changing_offers_drops_their_triggers(self):
        p = self.apply(triggers={"web-design": ["WD-1"], "youtube-thumbnails": ["TH-1"]})
        p = su.apply_settings(p, OFFERS, RECIPES, offers=["web-design"])
        self.assertEqual(list(p["triggers"]), ["web-design"])

    def test_run_uses_picked_triggers(self):
        su.save_settings(triggers={"youtube-thumbnails": ["TH-1"]}, queries=["fitness coach"])
        try:
            res = run_find("youtube-thumbnails", dry_run=True, log=lambda m: None)
            self.assertEqual(res["triggers"], ["TH-1"])
            self.assertEqual(run_find("youtube-thumbnails", ["TH-3"], dry_run=True, log=lambda m: None)["triggers"],
                             ["TH-3"])
        finally:
            profile_file().unlink()


class KeyCheck(unittest.TestCase):
    def setUp(self):
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                ok = self.headers.get("X-Treg-Token") == "good-token-1234"
                self.send_response(404 if ok else 401)
                self.end_headers()
                self.wfile.write(b'{"detail":"x"}')

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.server.server_port}/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        os.environ.pop("TREG_TOKEN", None)
        self.server.shutdown()
        self.server.server_close()

    def test_treg_key_checked_for_free(self):
        os.environ["TREG_TOKEN"] = "good-token-1234"
        self.assertTrue(su.check_keys(["TREG_TOKEN"], treg_base=self.base)["TREG_TOKEN"]["ok"])
        os.environ["TREG_TOKEN"] = "bad-token-9999"
        res = su.check_keys(["TREG_TOKEN"], treg_base=self.base)["TREG_TOKEN"]
        self.assertFalse(res["ok"])
        self.assertNotIn("bad-token-9999", str(res))
        os.environ.pop("TREG_TOKEN")
        self.assertIsNone(su.check_keys(["TREG_TOKEN"], treg_base=self.base)["TREG_TOKEN"]["ok"])


class NewSheet(unittest.TestCase):
    def test_default_tab_kept_if_it_has_data(self):
        fs = FakeSheet()
        orig = fs.create

        def create(title):
            out = orig(title)
            fs.tabs_["Sheet1"][(1, 1)] = "my notes"
            return out

        fs.create = create
        res = sh.create_sheet(fs, "T", [OFFERS["web-design"]])
        self.assertIn("Sheet1", fs.tabs_)
        self.assertEqual(res["default_tabs"], ["Sheet1"])


if __name__ == "__main__":
    unittest.main()

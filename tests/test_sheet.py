"""Deliver (Stage 5): a fake in-memory Google Sheet and a fake Composio server. Nothing real is written."""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_paid  # noqa: E402,F401  (points the data folder at a temp dir)

from engine import composio  # noqa: E402
from engine import sheet as sh  # noqa: E402
from engine.deliver import after_enrich, deliver, setup_sheet, sheet_id_from  # noqa: E402
from engine.paths import profile_file, runs_dir  # noqa: E402
from engine.recipes import load_recipes  # noqa: E402
from engine.state import Seen  # noqa: E402

RECIPES = load_recipes()


def rkey(rid):
    return next(k for k, r in RECIPES.items() if r["id"] == rid)


def col_n(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


class FakeSheet:
    """Just enough of Google Sheets: tabs of cells, A1 ranges, RAW writes."""

    def __init__(self):
        self.tabs_: dict[str, dict[tuple[int, int], str]] = {}
        self.writes = 0
        self.fail_writes = False

    def _parse(self, rng: str):
        m = re.match(r"'((?:[^']|'')+)'!([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?$", rng)
        tab = m.group(1).replace("''", "'")
        c1, r1 = col_n(m.group(2)), int(m.group(3))
        c2, r2 = (col_n(m.group(4)), int(m.group(5))) if m.group(4) else (c1, r1)
        return tab, r1, c1, r2, c2

    def create(self, title):
        self.title = title
        self.tabs_ = {"Sheet1": {}}
        return "fake-sheet-id-123456789012345678901234", "https://docs.google.com/spreadsheets/d/fake/edit"

    def tabs(self, sid):
        return list(self.tabs_)

    def add_tab(self, sid, title):
        self.tabs_[title] = {}

    def delete_tab(self, sid, title):
        return self.tabs_.pop(title, None) is not None

    def read(self, sid, rng):
        tab, r1, c1, r2, c2 = self._parse(rng)
        cells = self.tabs_[tab]
        last = max([r for (r, c) in cells if c1 <= c <= c2 and r1 <= r <= r2 and cells[(r, c)] != ""], default=r1 - 1)
        out = []
        for r in range(r1, last + 1):
            row = [cells.get((r, c), "") for c in range(c1, c2 + 1)]
            while row and row[-1] == "":
                row.pop()
            out.append(row)
        return out

    def write(self, sid, rng, rows):
        if self.fail_writes:
            raise composio.ComposioError("write failed")
        self.writes += 1
        tab, r1, c1, _, _ = self._parse(rng)
        for i, row in enumerate(rows):
            for j, v in enumerate(row):
                self.tabs_[tab][(r1 + i, c1 + j)] = v

    def row(self, tab, r):
        return self.read("", sh.a1(tab, f"A{r}:{sh.LAST_COL}{r}"))[0]


def lead(n, rid="CE-1", heat="Hot", status="ready", entity=None, **kw):
    return {"n": n, "recipe": rkey(rid), "trigger_id": rid, "entity": entity or f"company:c{n}", "name": f"Co {n}",
            "summary": "Hiring an SDR", "why_now": f"Why now {n}", "proof_url": f"https://jobs/{n}",
            "when": "2026-12-06", "website": f"c{n}.io", "status": status, "heat": heat, "score": 5,
            "reach": {"how_to_reach": f"Email hello@c{n}.io (public)", "label": "Risky",
                      "public_emails": [f"hello@c{n}.io"], "ways": [f"Email hello@c{n}.io (public)", "Contact page u"]},
            **kw}


class Pure(unittest.TestCase):
    def test_a1_quotes(self):
        self.assertEqual(sh.a1("Cold email", "A1"), "'Cold email'!A1")
        self.assertEqual(sh.a1("Bob's", "A1:B2"), "'Bob''s'!A1:B2")

    def test_row(self):
        r = sh.lead_row(lead(1), "Job post for a first SDR", "run1", "2026-12-08")
        d = dict(zip(sh.LEAD_HEADER, r))
        self.assertEqual(len(r), len(sh.LEAD_HEADER))
        self.assertEqual(sh.LEAD_HEADER[0], "Heat")
        self.assertEqual((d["Heat"], d["Contact"], d["Email"]), ("Hot", "Risky", "hello@c1.io"))
        self.assertEqual(d["Other ways"], "Contact page u")
        self.assertEqual(d["Lead ID"], f"{rkey('CE-1')}|company:c1")
        self.assertIn("public company inbox", d["Notes"])  # the Email cell is not a person
        found = lead(2, reach={"email": "jane@c2.io", "email_status": "verified", "public_emails": ["hello@c2.io"]})
        self.assertNotIn("public company inbox", dict(zip(sh.LEAD_HEADER, sh.lead_row(found, "", "", "")))["Notes"])

    def test_order_and_filter(self):
        leads = [lead(1, heat="Warm"), lead(2, heat="Hot"), lead(3, status="to_judge"), lead(4, delivered={"on": "x"}),
                 lead(5, heat="Cold")]
        seen = {f"{rkey('CE-1')}|company:c5": "2026-12-01"}
        self.assertEqual([l["n"] for l in sh.to_deliver(leads, seen)], [2, 1])

    def test_next_row(self):
        self.assertEqual(sh.next_row([]), 2)
        self.assertEqual(sh.next_row([["Lead ID"], ["a"], [""], ["b"]]), 5)

    def test_csv_never_a_formula(self):
        p = Path(os.environ["TRIGGERLEADS_HOME"]) / "t.csv"
        sh.write_csv(p, ["a", "b", "c"], [["=HYPERLINK(\"x\")", "+1", ""], ["ok", "-", ""]])
        text = p.read_text()
        self.assertIn("'=HYPERLINK", text)
        self.assertIn("'+1", text)
        self.assertEqual(text.splitlines()[2], "ok,'-,")  # empty cells stay empty
        p.unlink()

    def test_sheet_id_from_url(self):
        self.assertEqual(sheet_id_from("https://docs.google.com/spreadsheets/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms/edit#gid=0"),
                         "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms")


class Delivery(unittest.TestCase):
    RUN = "20261208-010101-dlvr"

    def setUp(self):
        for p in (profile_file(), Seen().path):
            if p.exists():
                p.unlink()
        self.fs = FakeSheet()
        self.info = setup_sheet(title="TL test", offer_slugs=["cold-email-agency", "web-design"], writer=self.fs)
        self.run_path = runs_dir() / f"{self.RUN}.leads.json"
        self.leads = [lead(1, heat="Warm"), lead(2, heat="Hot"), lead(3, status="to_judge"),
                      lead(4, heat="Cold", entity="company:=cmd|' /C calc'!A0", name="=cmd|' /C calc'!A0")]
        self.run_path.write_text(json.dumps({"run_id": self.RUN, "offer": "cold-email-agency", "leads": self.leads,
                                             "estimate": {"usual_usd": 0, "most_usd": 0}}))
        (runs_dir() / f"{self.RUN}.json").write_text(json.dumps(
            {"run_id": self.RUN, "started": "2026-12-08T01:01:01", "spent_usd": 0.0, "leads": 4, "actionable_leads": 3,
             "by_provider": {}}))

    def tearDown(self):
        for p in (self.run_path, runs_dir() / f"{self.RUN}.json"):
            if p.exists():
                p.unlink()

    def test_setup_creates_tabs_with_headers(self):
        # the empty 'Sheet1' Google adds is removed
        self.assertEqual(set(self.fs.tabs_), {"Cold email", "Web design", "Seen", "Spend"})
        self.assertEqual(self.fs.row("Cold email", 1), sh.LEAD_HEADER)
        self.assertEqual(self.fs.row("Spend", 1), sh.SPEND_HEADER)

    def test_deliver_then_nothing_twice(self):
        res = deliver(self.RUN, writer=self.fs)
        self.assertEqual((res["rows"], res["hot"], res["first_row"]), (3, 1, 2))
        self.assertEqual(res["not_delivered"], {"to_judge": 1})
        self.assertEqual(self.fs.row("Cold email", 2)[sh.LEAD_HEADER.index("Heat")], "Hot")      # Hot first
        self.assertEqual(self.fs.row("Cold email", 4)[sh.LEAD_HEADER.index("Company / channel")], "=cmd|' /C calc'!A0")  # stored as text (RAW)
        self.assertEqual(len(self.fs.read("", sh.a1("Seen", "A1:F100"))), 4)
        self.assertEqual(len(self.fs.read("", sh.a1("Spend", "A1:L100"))), 2)
        self.assertEqual(len(Seen().data), 3)
        again = deliver(self.RUN, writer=self.fs)
        self.assertEqual(again["rows"], 0)
        self.assertEqual(len(self.fs.read("", sh.a1("Spend", "A1:L100"))), 2)  # spend logged once

    def test_rows_reviewed_later_update_the_spend_line(self):
        deliver(self.RUN, writer=self.fs)
        self.assertEqual(self.fs.row("Spend", 2)[8], "3")             # Actionable
        data = json.loads(self.run_path.read_text())
        data["leads"][2]["status"] = "ready"                           # Claude kept row 3 later
        self.run_path.write_text(json.dumps(data))
        deliver(self.RUN, writer=self.fs)
        self.assertEqual(len(self.fs.read("", sh.a1("Spend", "A1:L100"))), 2)  # same line, updated
        self.assertEqual(self.fs.row("Spend", 2)[8], "4")
        self.assertEqual(json.loads((runs_dir() / f"{self.RUN}.json").read_text())["actionable_leads"], 4)

    def test_next_run_appends_below(self):
        deliver(self.RUN, writer=self.fs)
        data = json.loads(self.run_path.read_text())
        data["leads"].append(lead(9, heat="Cold"))
        self.run_path.write_text(json.dumps(data))
        self.assertEqual(deliver(self.RUN, writer=self.fs)["first_row"], 5)

    def test_failed_write_marks_nothing(self):
        self.fs.fail_writes = True
        with self.assertRaises(composio.ComposioError):
            deliver(self.RUN, writer=self.fs)
        self.assertEqual(Seen().data, {})
        self.assertFalse(any(l.get("delivered") for l in json.loads(self.run_path.read_text())["leads"]))

    def test_dry_run_writes_nothing(self):
        before = self.fs.writes
        res = deliver(self.RUN, dry_run=True, writer=self.fs)
        self.assertEqual((res["rows"], self.fs.writes), (3, before))
        self.assertEqual(res["preview"][0]["Heat"], "Hot")

    def test_old_sheet_layout_is_refused(self):
        self.fs.write("", sh.a1("Cold email", "A1"), [["Pick"] + sh.LEAD_HEADER])
        with self.assertRaises(ValueError) as e:
            deliver(self.RUN, writer=self.fs)
        self.assertIn("/triggerleads:setup", str(e.exception))

    def test_enrich_updates_delivered_rows(self):
        deliver(self.RUN, writer=self.fs)
        data = json.loads(self.run_path.read_text())
        data["leads"][0]["reach"] = {"how_to_reach": "Email pat@c1.io (Pat Lee, CEO), verified", "label": "Verified",
                                     "email": "pat@c1.io", "person": "Pat Lee, CEO", "ways": []}
        self.run_path.write_text(json.dumps(data))
        res = after_enrich(self.RUN, [1], {"run_id": "enr1", "spent_usd": 0.003, "actionable_leads": 1, "leads": 1},
                           {"usual_usd": 0.003, "most_usd": 0.008}, writer=self.fs)
        self.assertEqual(res["updated"], 1)
        row = dict(zip(sh.LEAD_HEADER, self.fs.row("Cold email", 3)))
        self.assertEqual((row["Contact"], row["Email"], row["Person"]), ("Verified", "pat@c1.io", "Pat Lee, CEO"))
        self.assertEqual(self.fs.row("Spend", 3)[2], "enrich")

    def test_csv_mode(self):
        res = deliver(self.RUN, csv=True)
        self.assertEqual(res["rows"], 3)
        self.assertTrue(res["csv"][0].endswith("Cold email.csv"))
        for f in res["csv"]:
            Path(f).unlink()


class ComposioClient(unittest.TestCase):
    def setUp(self):
        self.requests = []
        test = self

        class H(BaseHTTPRequestHandler):
            def _serve(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                test.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
                if self.path.startswith("/connected_accounts"):
                    out = {"items": [{"id": "ca_old", "status": "EXPIRED", "toolkit": {"slug": "googlesheets"}},
                                     {"id": "ca_good", "status": "ACTIVE", "toolkit": {"slug": "googlesheets"}}]}
                    code = 200
                elif "BATCH_GET" in self.path:
                    out, code = {"successful": True, "data": {"valueRanges": [{"values": [["Pick"], ["x"]]}]}}, 200
                elif "FAIL" in self.path:
                    out, code = {"error": {"message": "bad key sk-secret-999", "suggested_fix": "check it"}}, 401
                else:
                    out, code = {"successful": True, "data": {"response_data": {"spreadsheetId": "abc"}}}, 200
                data = json.dumps(out).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _serve

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.server.server_port}/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        os.environ["COMPOSIO_API_KEY"] = "sk-secret-999"

    def tearDown(self):
        os.environ.pop("COMPOSIO_API_KEY", None)
        self.server.shutdown()
        self.server.server_close()

    def test_account_and_calls(self):
        self.assertEqual(composio.find_sheets_account(base=self.base)["id"], "ca_good")
        self.assertEqual({k.lower(): v for k, v in self.requests[0]["headers"].items()}["x-api-key"], "sk-secret-999")
        w = composio.ComposioSheets("ca_good", base=self.base)
        w.write("abc", "'Cold email'!A2:B2", [["=1+1", "x"]])
        req = self.requests[-1]
        self.assertEqual(req["path"], "/tools/execute/GOOGLESHEETS_VALUES_UPDATE")
        self.assertEqual(req["body"]["connected_account_id"], "ca_good")
        self.assertEqual(req["body"]["version"], "latest")
        self.assertEqual(req["body"]["arguments"]["value_input_option"], "RAW")
        self.assertEqual(w.read("abc", "'Cold email'!A1:A10"), [["Pick"], ["x"]])
        self.assertEqual(w.create("T")[0], "abc")

    def test_error_hides_key(self):
        w = composio.ComposioSheets("ca_good", base=self.base)
        with self.assertRaises(composio.ComposioError) as e:
            w.run("FAIL_TOOL", {})
        self.assertIn("401", str(e.exception))
        self.assertIn("check it", str(e.exception))
        self.assertNotIn("sk-secret-999", str(e.exception))


class ConnectKey(unittest.TestCase):
    """ck_ keys go to Composio Connect's MCP address, one meta tool call per sheet action."""

    def setUp(self):
        self.calls = []
        test = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n))
                test.calls.append({"headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                p = body["params"]
                if self.headers.get("x-consumer-api-key") != "ck_test_secret":
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(b'{"error":"Authorization required"}')
                    return
                if p["name"] == "COMPOSIO_MANAGE_CONNECTIONS":
                    inner = {"successful": True, "data": {"results": {"googlesheets": {"accounts": [
                        {"id": "googlesheets_a", "status": "active", "is_default": False,
                         "user_info": {"email": "me@gmail.com"}},
                        {"id": "googlesheets_b", "status": "active", "is_default": True,
                         "user_info": {"email": "work@firm.com"}},
                        {"id": "googlesheets_c", "status": "expired", "is_default": False,
                         "user_info": {"email": "old@firm.com"}}]}}}}
                else:
                    t = p["arguments"]["tools"][0]
                    if t["tool_slug"] == "GOOGLESHEETS_BATCH_GET":
                        r = {"response": {"successful": True,
                                          "data": {"valueRanges": [{"values": [["Lead ID"], ["a|b"]]}]}}}
                    elif t["tool_slug"] == "BROKEN":
                        r = {"error": "Multiple googlesheets accounts connected"}
                    else:
                        r = {"response": {"successful": True, "data": {"spreadsheetId": "sid9"}}}
                    inner = {"successful": "error" not in r, "data": {"results": [{**r, "index": 0}]}}
                msg = {"jsonrpc": "2.0", "id": body["id"],
                       "result": {"content": [{"type": "text", "text": json.dumps(inner)}]}}
                data = (": connected\n\nevent: message\ndata: " + json.dumps(msg) + "\n\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}/mcp"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        os.environ["COMPOSIO_API_KEY"] = "ck_test_secret"

    def tearDown(self):
        os.environ.pop("COMPOSIO_API_KEY", None)
        self.server.shutdown()
        self.server.server_close()

    def test_accounts_default_and_by_email(self):
        found = composio.find_sheets_account(url=self.url)
        self.assertEqual((found["id"], found["email"], found["choices"]), ("googlesheets_b", "work@firm.com", 2))
        self.assertEqual(composio.find_sheets_account(url=self.url, prefer="ME@gmail.com")["id"], "googlesheets_a")
        with self.assertRaises(composio.ComposioError) as e:
            composio.find_sheets_account(url=self.url, prefer="old@firm.com")  # expired: not offered
        self.assertIn("work@firm.com", str(e.exception))

    def test_calls_name_the_account_and_write_raw(self):
        w = composio.ComposioSheets("googlesheets_b", url=self.url)
        w.write("sid9", "'Thumbnails'!A2:B2", [["=1+1", "x"]])
        args = self.calls[-1]["body"]["params"]["arguments"]
        self.assertEqual(self.calls[-1]["body"]["params"]["name"], "COMPOSIO_MULTI_EXECUTE_TOOL")
        self.assertEqual(args["tools"][0]["account"], "googlesheets_b")
        self.assertEqual(args["tools"][0]["arguments"]["value_input_option"], "RAW")
        self.assertIs(args["sync_response_to_workbench"], False)
        self.assertEqual(w.read("sid9", "'Thumbnails'!P1:P9"), [["Lead ID"], ["a|b"]])
        self.assertEqual(w.create("T")[0], "sid9")

    def test_tool_error_and_bad_key(self):
        w = composio.ComposioSheets("googlesheets_b", url=self.url)
        with self.assertRaises(composio.ComposioError) as e:
            w.run("BROKEN", {})
        self.assertIn("Multiple googlesheets accounts", str(e.exception))
        os.environ["COMPOSIO_API_KEY"] = "ck_wrong_key_123"
        with self.assertRaises(composio.ComposioError) as e:
            w.run("GOOGLESHEETS_GET_SHEET_NAMES", {"spreadsheet_id": "x"})
        self.assertIn("not accepted", str(e.exception))
        self.assertNotIn("ck_wrong_key_123", str(e.exception))

    def test_pure(self):
        self.assertTrue(composio.is_connect_key("ck_abc"))
        self.assertFalse(composio.is_connect_key("ak_abc"))
        self.assertEqual(composio.parse_mcp('{"id": 1, "result": {}}', 1), {"id": 1, "result": {}})
        with self.assertRaises(composio.ComposioError):
            composio.pick_account([])


if __name__ == "__main__":
    unittest.main()

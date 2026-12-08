"""Step 5, Deliver: write ready leads into the user's Google Sheet. Free.

The sheet has one tab per offer, plus:
  Seen   every lead ever delivered (so the same trigger at the same place is never sent twice)
  Spend  one line per run and per enrich, with the real cost

Rules:
  - Only 'ready' leads that weren't delivered before go in. Hot rows first.
  - Values are written as plain text (RAW), never as formulas: scraped text that starts with '='
    must not run in the user's sheet.
  - Rows are written to an exact range after the last used row, not 'appended', so nothing lands
    in the wrong columns, and enrich can update a row in place later (found by its Lead ID).
  - The local Seen list is marked only after the sheet write succeeded.
  - Without a sheet connection, deliver writes CSV files instead (also handy for Apollo or Clay).
"""
from __future__ import annotations

import csv
from datetime import date
from pathlib import Path
from typing import Protocol

from .paths import data_dir

LEAD_HEADER = ["Heat", "Delivered", "Trigger", "Company / channel", "Why now", "Proof", "Trigger date",
               "Website", "How to reach", "Contact", "Person", "Email", "Other ways", "Notes", "Lead ID", "Run"]
COL = {name: chr(ord("A") + i) for i, name in enumerate(LEAD_HEADER)}
LAST_COL = COL["Run"]
REACH_COLS = ["How to reach", "Contact", "Person", "Email", "Other ways", "Notes"]  # what enrich updates
SEEN_TAB, SEEN_HEADER = "Seen", ["Lead ID", "Trigger", "Company / channel", "Offer", "Delivered", "Run"]
SPEND_TAB = "Spend"
SPEND_HEADER = ["Date", "Run", "Kind", "Offer", "Spent USD", "Estimate USD", "At most USD", "Leads",
                "Actionable", "Cost per lead USD", "By provider", "Stopped by limit"]
HEAT_ORDER = {"Hot": 0, "Warm": 1, "Cold": 2}
MAX_CELL = 45000  # Google's limit is 50,000 characters a cell


class Writer(Protocol):
    def create(self, title: str) -> tuple[str, str]: ...                      # -> (spreadsheet id, url)
    def tabs(self, sheet_id: str) -> list[str]: ...
    def add_tab(self, sheet_id: str, title: str) -> None: ...
    def read(self, sheet_id: str, a1: str) -> list[list[str]]: ...
    def write(self, sheet_id: str, a1: str, rows: list[list]) -> None: ...


# ---- pure ------------------------------------------------------------------------------------
def a1(tab: str, rng: str) -> str:
    """Pure: a tab-qualified A1 range; quotes always, apostrophes doubled."""
    return "'" + tab.replace("'", "''") + "'!" + rng


def cell(v) -> str:
    """Pure: plain text for one cell."""
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        v = "; ".join(str(x) for x in v if x)
    s = str(v).replace("\r", " ").strip()
    return s[:MAX_CELL]


def lead_id(lead: dict) -> str:
    return f"{lead['recipe']}|{lead['entity']}"


def lead_row(lead: dict, trigger_name: str, run_id: str, today: str) -> list[str]:
    """Pure: one sheet row for one lead, in LEAD_HEADER order."""
    r = lead.get("reach") or {}
    ways = [w for w in r.get("ways", []) if w != r.get("how_to_reach")]
    notes = []
    if lead.get("status_reason") and lead.get("status_reason") != "checked by Claude":
        notes.append(lead["status_reason"])
    if lead.get("website_source"):
        notes.append(f"website from {lead['website_source']}")
    if r.get("enrich_steps"):
        notes.append("enriched: " + ", ".join(r["enrich_steps"]))
    if not r.get("email") and r.get("public_emails"):
        notes.append("The email is a public company inbox, not the email of a person.")
    vals = {
        "Heat": lead.get("heat"), "Delivered": today, "Trigger": trigger_name,
        "Company / channel": lead.get("name"), "Why now": lead.get("why_now") or lead.get("summary"),
        "Proof": lead.get("proof_url"), "Trigger date": str(lead.get("when") or "")[:10],
        "Website": lead.get("website"), "How to reach": r.get("how_to_reach") or "No contact found",
        "Contact": r.get("label") or "Not found", "Person": r.get("person"),
        "Email": r.get("email") or (r.get("public_emails") or [None])[0], "Other ways": ways[:4],
        "Notes": notes, "Lead ID": lead_id(lead), "Run": run_id,
    }
    return [cell(vals[h]) for h in LEAD_HEADER]


def reach_cells(lead: dict) -> list[str]:
    """Pure: the 'How to reach' .. 'Other ways' cells, for updating a row after enrich."""
    row = lead_row(lead, "", "", "")
    return [row[LEAD_HEADER.index(h)] for h in REACH_COLS]


def to_deliver(leads: list[dict], seen: dict) -> list[dict]:
    """Pure: ready leads not delivered before, Hot first, then by score."""
    out = [l for l in leads if l.get("status") == "ready" and not l.get("delivered") and lead_id(l) not in seen]
    return sorted(out, key=lambda l: (HEAT_ORDER.get(l.get("heat"), 3), -(l.get("score") or 0)))


def spend_row(receipt: dict, kind: str, offer: str, estimate: dict | None) -> list[str]:
    spent = float(receipt.get("spent_usd") or 0)
    act = receipt.get("actionable_leads") or 0
    return [cell(x) for x in (
        str(receipt.get("started", ""))[:16].replace("T", " "), receipt.get("run_id"), kind, offer,
        f"{spent:.4f}", f"{(estimate or {}).get('usual_usd', 0):.4f}", f"{(estimate or {}).get('most_usd', 0):.4f}",
        receipt.get("leads", 0), act, f"{spent / act:.4f}" if act and spent else "",
        ", ".join(f"{k} ${v:.4f}" for k, v in (receipt.get("by_provider") or {}).items()),
        receipt.get("stopped_by_limit") or "")]


def next_row(column: list[list[str]]) -> int:
    """Pure: first empty row after the last used one (1-based), given column values from row 1."""
    last = 0
    for i, r in enumerate(column, 1):
        if r and str(r[0]).strip():
            last = i
    return max(last, 1) + 1


# ---- with a writer -----------------------------------------------------------------------------
def ensure_tab(w: Writer, sheet_id: str, tab: str, header: list[str], existing: list[str] | None = None) -> None:
    names = existing if existing is not None else w.tabs(sheet_id)
    if tab not in names:
        w.add_tab(sheet_id, tab)
        names.append(tab)
    first = w.read(sheet_id, a1(tab, "A1:" + chr(ord("A") + len(header) - 1) + "1"))
    if not first or not first[0] or not str(first[0][0]).strip():
        w.write(sheet_id, a1(tab, "A1"), [header])
    elif [str(c).strip() for c in first[0]][:len(header)] != header:
        raise ValueError(f"The '{tab}' tab has other columns than TriggerLeads uses now. "
                         "Make a new sheet with /triggerleads:setup.")


def append_rows(w: Writer, sheet_id: str, tab: str, rows: list[list[str]], width: int,
                key_col: str = "A") -> tuple[int, int]:
    """Write rows after the last used row, judged by a column that is never blank (for offer tabs
    that is Lead ID). Returns (first row, last row)."""
    col = w.read(sheet_id, a1(tab, f"{key_col}1:{key_col}100000"))
    start = next_row(col)
    end = start + len(rows) - 1
    w.write(sheet_id, a1(tab, f"A{start}:{chr(ord('A') + width - 1)}{end}"), rows)
    return start, end


def create_sheet(w: Writer, title: str, offers: list[dict]) -> dict:
    sheet_id, url = w.create(title)
    names = w.tabs(sheet_id)
    for o in offers:
        ensure_tab(w, sheet_id, o["sheet_tab"], LEAD_HEADER, names)
    ensure_tab(w, sheet_id, SEEN_TAB, SEEN_HEADER, names)
    ensure_tab(w, sheet_id, SPEND_TAB, SPEND_HEADER, names)
    ours = {o["sheet_tab"] for o in offers} | {SEEN_TAB, SPEND_TAB}
    left, removed = [], []
    for n in names:
        if n in ours:
            continue
        # the empty tab Google adds to every new sheet ('Sheet1'); only removed if it really is empty
        empty = not any(any(str(c).strip() for c in r) for r in w.read(sheet_id, a1(n, "A1:Z20")))
        if empty and hasattr(w, "delete_tab"):
            try:
                if w.delete_tab(sheet_id, n):
                    removed.append(n)
                    continue
            except Exception:  # noqa: BLE001 - a leftover empty tab is harmless
                pass
        left.append(n)
    return {"id": sheet_id, "url": url, "tabs": [o["sheet_tab"] for o in offers] + [SEEN_TAB, SPEND_TAB],
            "default_tabs": left, "removed_tabs": removed}


def find_rows(w: Writer, sheet_id: str, tab: str, ids: set[str]) -> dict[str, int]:
    """Lead ID -> sheet row, for rows in this tab."""
    c = COL["Lead ID"]
    col = w.read(sheet_id, a1(tab, f"{c}1:{c}100000"))
    return {r[0]: i for i, r in enumerate(col, 1) if r and r[0] in ids}


# ---- CSV (no sheet connected, or for other tools) -----------------------------------------------
def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        wr = csv.writer(f)
        if new:
            wr.writerow(header)
        # a leading ' keeps spreadsheet apps from reading scraped text as a formula
        wr.writerows([[("'" + c) if c and c[0] in "=+-@" else c for c in r] for r in rows])
    return path


def exports_dir() -> Path:
    return data_dir() / "exports"


def today_iso() -> str:
    return date.today().isoformat()


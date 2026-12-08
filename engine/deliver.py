"""Deliver runs to the user's Google Sheet (or CSV), read the rows they pick, update rows after enrich."""
from __future__ import annotations

import json
import re

from . import composio
from . import sheet as sh
from .paths import runs_dir
from .profile import load_profile, save_profile
from .recipes import load_offers, load_recipes
from .run import _save_run, load_run
from .state import Seen


def sheet_id_from(text: str) -> str:
    """Pure: the spreadsheet id from an id or a docs.google.com URL."""
    m = re.search(r"/spreadsheets/d/([a-zA-Z0-9_-]{20,})", text or "")
    return m.group(1) if m else (text or "").strip()


def get_writer(profile: dict, writer=None, account: str | None = None):
    """The user's sheet writer (Composio), finding and saving their Sheets connection the first time.
    account (an id or a Google email) picks one when several Google accounts are connected."""
    if writer is not None:
        return writer
    if not composio.available():
        raise ValueError("To write to Google Sheets, add a Composio key with /triggerleads:setup. Or use --csv.")
    acct = profile["sheet"].get("composio_account")
    if account or not acct:
        found = composio.find_sheets_account(prefer=account)
        acct = found["id"]
        profile["sheet"].update({"composio_account": acct, "google_account": found.get("email"),
                                 "accounts_connected": found.get("choices"),
                                 "account_picked_by": "you" if account else "default"})
        save_profile(profile)
    return composio.ComposioSheets(acct)


def setup_sheet(title: str | None = None, use: str | None = None, offer_slugs: list[str] | None = None,
                writer=None, account: str | None = None) -> dict:
    """Create the sheet (or adopt an existing one) with a tab per offer plus Seen and Spend."""
    profile = load_profile()
    offers = load_offers()
    slugs = offer_slugs or profile.get("offers") or list(offers)
    chosen = [offers[s] for s in slugs if s in offers]
    w = get_writer(profile, writer, account)
    if use:
        sid = sheet_id_from(use)
        names = w.tabs(sid)  # also proves we can open it
        for o in chosen:
            sh.ensure_tab(w, sid, o["sheet_tab"], sh.LEAD_HEADER, names)
        sh.ensure_tab(w, sid, sh.SEEN_TAB, sh.SEEN_HEADER, names)
        sh.ensure_tab(w, sid, sh.SPEND_TAB, sh.SPEND_HEADER, names)
        info = {"id": sid, "url": f"https://docs.google.com/spreadsheets/d/{sid}/edit",
                "tabs": [o["sheet_tab"] for o in chosen] + [sh.SEEN_TAB, sh.SPEND_TAB]}
    else:
        info = sh.create_sheet(w, title or "TriggerLeads", chosen)
    profile["sheet"].update({"id": info["id"], "url": info["url"]})
    save_profile(profile)
    return {**info, "offers": [o["slug"] for o in chosen],
            **{k: profile["sheet"].get(k) for k in ("google_account", "accounts_connected", "account_picked_by")}}


def _receipt(run_id: str) -> dict:
    p = runs_dir() / f"{run_id}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"run_id": run_id}


def _recount(receipt: dict, leads: list[dict]) -> dict:
    """The receipt's lead count after Claude's review: rows reviewed later become actionable too.
    Saved back, so /spend and the Spend tab show the cost per lead that was really delivered."""
    ready = sum(l.get("status") == "ready" for l in leads)
    if receipt.get("actionable_leads") == ready:
        return receipt
    spent = float(receipt.get("spent_usd") or 0)
    receipt = {**receipt, "actionable_leads": ready,
               "cost_per_actionable_lead": round(spent / ready, 6) if ready and spent else None}
    p = runs_dir() / f"{receipt['run_id']}.json"
    if p.exists():
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(receipt, indent=2, default=str), encoding="utf-8")
        tmp.replace(p)
    return receipt


def deliver(run_id: str = "last", dry_run: bool = False, csv: bool = False, writer=None) -> dict:
    path, data = load_run(run_id)
    recipes, offers = load_recipes(), load_offers()
    offer = offers[data["offer"]]
    tab = offer["sheet_tab"]
    seen = Seen()
    todo = sh.to_deliver(data["leads"], seen.data)
    today = sh.today_iso()
    rows = [sh.lead_row(l, recipes[l["recipe"]]["name"], data["run_id"], today) for l in todo]
    not_ready = {}
    for l in data["leads"]:
        if l.get("status") != "ready":
            not_ready[l.get("status")] = not_ready.get(l.get("status"), 0) + 1
    base = {"run_id": data["run_id"], "tab": tab, "rows": len(rows),
            "hot": sum(l.get("heat") == "Hot" for l in todo), "not_delivered": not_ready,
            "best_hot": [{"name": l.get("name"), "why_now": l.get("why_now") or l.get("summary"),
                          "proof": l.get("proof_url"),
                          "how_to_reach": (l.get("reach") or {}).get("how_to_reach") or "No contact found"}
                         for l in todo if l.get("heat") == "Hot"][:3]}
    if dry_run:
        return {**base, "dry_run": True, "preview": [dict(zip(sh.LEAD_HEADER, r)) for r in rows[:3]]}

    receipt = _recount(_receipt(data["run_id"]), data["leads"])
    spend_line = sh.spend_row(receipt, "find", data["offer"], data.get("estimate"))
    spend = None if data.get("spend_logged") else spend_line
    seen_rows = [[sh.lead_id(l), l["trigger_id"], l["name"], data["offer"], today, data["run_id"]] for l in todo]
    profile = load_profile()
    if csv or not profile["sheet"].get("id"):
        if not csv:
            raise ValueError("There is no Google Sheet yet. Create one with /triggerleads:setup, or deliver with --csv.")
        out = sh.exports_dir()
        files = [sh.write_csv(out / f"{tab}.csv", sh.LEAD_HEADER, rows)] if rows else []
        if spend:
            files.append(sh.write_csv(out / "Spend.csv", sh.SPEND_HEADER, [spend]))
        where = {"csv": [str(f) for f in files]}
        placed = [None] * len(todo)
    else:
        w = get_writer(profile, writer)
        sid = profile["sheet"]["id"]
        names = w.tabs(sid)
        for t, header in ((tab, sh.LEAD_HEADER), (sh.SEEN_TAB, sh.SEEN_HEADER), (sh.SPEND_TAB, sh.SPEND_HEADER)):
            sh.ensure_tab(w, sid, t, header, names)
        placed = [None] * len(todo)
        if rows:
            start, end = sh.append_rows(w, sid, tab, rows, len(sh.LEAD_HEADER), key_col=sh.COL["Lead ID"])
            placed = list(range(start, end + 1))
            sh.append_rows(w, sid, sh.SEEN_TAB, seen_rows, len(sh.SEEN_HEADER))
        last = chr(ord("A") + len(sh.SPEND_HEADER) - 1)
        if spend:
            data["spend_row"], _ = sh.append_rows(w, sid, sh.SPEND_TAB, [spend], len(sh.SPEND_HEADER))
        elif rows and data.get("spend_row"):  # more rows delivered after review: refresh this run's line
            r = data["spend_row"]
            here = w.read(sid, sh.a1(sh.SPEND_TAB, f"B{r}:B{r}"))
            if here and here[0] and here[0][0] == data["run_id"]:  # the user may have sorted the tab
                w.write(sid, sh.a1(sh.SPEND_TAB, f"A{r}:{last}{r}"), [spend_line])
        where = {"sheet": profile["sheet"]["url"], "first_row": placed[0] if placed else None}
    # only now, after the write worked
    for l, row in zip(todo, placed):
        seen.mark(l["recipe"], l["entity"], today)
        l["delivered"] = {"on": today, "tab": tab, "row": row}
    seen.save()
    if spend:
        data["spend_logged"] = True
    _save_run(path, data)
    return {**base, **where}


def after_enrich(run_id: str, done_rows: list[int], receipt: dict, estimate: dict, writer=None) -> dict:
    """Log the enrich spend. Rows already in the sheet (delivered before enrich) get their contacts."""
    profile = load_profile()
    sid = profile["sheet"].get("id")
    if not sid or (writer is None and not composio.available()):
        return {"updated": 0, "note": "no sheet is connected. The results are in the run file"}
    path, data = load_run(run_id)
    w = get_writer(profile, writer)
    by_n = {l["n"]: l for l in data["leads"]}
    tab = load_offers()[data["offer"]]["sheet_tab"]
    targets = [by_n[n] for n in done_rows if n in by_n]
    rows = sh.find_rows(w, sid, tab, {sh.lead_id(l) for l in targets})
    first, last = sh.COL[sh.REACH_COLS[0]], sh.COL[sh.REACH_COLS[-1]]
    updated = 0
    for l in targets:
        r = rows.get(sh.lead_id(l))
        if r:
            w.write(sid, sh.a1(tab, f"{first}{r}:{last}{r}"), [sh.reach_cells(l)])
            updated += 1
    names = w.tabs(sid)
    sh.ensure_tab(w, sid, sh.SPEND_TAB, sh.SPEND_HEADER, names)
    sh.append_rows(w, sid, sh.SPEND_TAB, [sh.spend_row(receipt, "enrich", data["offer"], estimate)], len(sh.SPEND_HEADER))
    return {"updated": updated}

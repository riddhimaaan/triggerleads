# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["pyyaml>=6", "yt-dlp", "python-jobspy", "pillow"]
# ///
"""TriggerLeads command line. The skills run it as:

    uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/tl.py" <command> [...]

Commands:
  status                        show the setup: offers, triggers, limits, keys, sheet
  set [--offers A,B] [--triggers OFFER=ID,ID] [--limit per_run=1] [--queries "a;b"] [--sites FILE]
      [--job-location PLACE]
                                save setup choices (the engine checks each value)
  key NAME                      save one key (hidden prompt, or from stdin), then check it
  keys [--test]                 show which keys are set (never their values); --test checks each key
  check                         check every recipe and offer file
  recipes [--offer SLUG]        list the triggers of each offer
  spend                         show spend today, this month, by provider, and the last runs
  where                         show the plugin folder and the data folder
  run --offer SLUG [--trigger ID]... [--dry-run]
                                find leads (progress goes to stderr); --dry-run shows the cost and calls nothing
  judge [--run ID] [--max N] [--keep 3,5] [--drop 4:reason] [--note 6:flag]
                                list rows for Claude to review, or save the decisions
  deliver [--run ID] [--dry-run] [--csv]
                                add the ready leads of a run to the sheet (or to CSV files)
  sheet [--create [--title T] [--account EMAIL] | --use URL]
                                show, create or connect the Google Sheet (through Composio)
  enrich [--run ID] [--dry-run] [--free]
                                contacts for every qualified row: free website and channel data, then a person
                                and an email from Treg for each row with a website; --free skips the paid part

Add --json to a command for output that a program can read.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.ledger import spend_summary  # noqa: E402
from engine.paths import ROOT, data_dir, ledger_file, runs_dir  # noqa: E402
from engine.profile import load_profile  # noqa: E402
from engine.recipes import load_offers, load_recipes, picker_recipes, validate  # noqa: E402
from engine.composio import ComposioError  # noqa: E402
from engine.deliver import after_enrich, deliver, setup_sheet  # noqa: E402
from engine.run import enrich, judge_apply, judge_rows, run_find  # noqa: E402
from engine.setup import check_keys, keys_status, recipe_needs, save_settings  # noqa: E402
from engine.setup import status as setup_status  # noqa: E402

STATUS_LABEL = {"works": "", "needs_cleanup": " (needs more review)"}


def out(data, as_json: bool, text: str) -> None:
    print(json.dumps(data, indent=2) if as_json else text)


def cmd_check(a) -> int:
    problems = validate()
    recipes, offers = load_recipes(), load_offers()
    text = f"{len(recipes)} recipes, {len(offers)} offers. " + (
        "All good." if not problems else f"{len(problems)} problem(s):\n" + "\n".join(f"  - {p}" for p in problems))
    out({"recipes": len(recipes), "offers": len(offers), "problems": problems}, a.json, text)
    return 1 if problems else 0


def cmd_recipes(a) -> int:
    recipes, offers = load_recipes(), load_offers()
    chosen = [offers[a.offer]] if a.offer else list(offers.values())
    if a.offer and a.offer not in offers:
        print(f"Unknown offer '{a.offer}'. Offers: {', '.join(offers)}", file=sys.stderr)
        return 2
    data, lines = {}, []
    for offer in chosen:
        shown = picker_recipes(offer, recipes)
        data[offer["slug"]] = [{"key": r["key"], "id": r["id"], "name": r["name"], "plain": r["plain"],
                                "status": r["status"], "cost_level": r["cost_level"], "needs": recipe_needs(r)}
                               for r in shown]
        lines.append(f"{offer['name']} ({offer['slug']}):")
        for r in shown:
            needs = recipe_needs(r)
            lines.append(f"  {r['id']:5} {r['cost_level']:4} {r['name']}{STATUS_LABEL[r['status']]}"
                         + (f"  [needs: {', '.join(needs)}]" if needs else ""))
    out(data, a.json, "\n".join(lines))
    return 0


def cmd_spend(a) -> int:
    s = spend_summary(ledger_file(), runs_dir())
    lim = load_profile()["limits"]
    s["limits"] = lim
    lines = [
        f"Today: ${s['today_usd']:.4f} of ${lim['per_day']:.2f}",
        f"This month: ${s['month_usd']:.4f} of ${lim['per_month']:.2f}",
    ]
    for p, v in s["month_by_provider"].items():
        lines.append(f"  {p}: ${v:.4f}")
    if s["estimated_usd_month"]:
        lines.append(f"  (${s['estimated_usd_month']:.4f} of this is the maximum cost, because the tool did not give the exact cost)")
    if s["last_runs"]:
        lines.append("Last runs:")
        for r in s["last_runs"]:
            cpl = f", ${r['cost_per_actionable_lead']:.4f}/lead" if r.get("cost_per_actionable_lead") else ""
            stop = f", stopped by {r['stopped_by_limit']} limit" if r.get("stopped_by_limit") else ""
            lines.append(f"  {r['started']}: ${r['spent_usd']:.4f}, {r['actionable_leads']} leads{cpl}{stop}")
    out(s, a.json, "\n".join(lines))
    return 0


def cmd_run(a) -> int:
    try:
        res = run_find(a.offer, a.trigger, dry_run=a.dry_run)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps({k: v for k, v in res.items() if k != "leads"}, indent=2, default=str))
        return 0
    est = res["estimate"]
    if res.get("dry_run"):
        lines = [f"Dry run ({res['offer']}): no tool was called and no money was spent."]
        for name, ids in res["would_run"].items():
            lines.append(f"  would run {name}: {', '.join(ids)}")
        for l in est["lines"]:
            lines.append(f"  {l['provider']:6} {l['endpoint']} x{l['units']:g}: ${l['usual_usd']:.4f} (at most ${l['most_usd']:.4f})")
        lines.append(f"Estimate: ${est['usual_usd']:.4f}, at most ${est['most_usd']:.4f}.")
        lines += [f"  note: {n}" for n in res["notes"]]
        print("\n".join(lines))
        return 0
    r = res["receipt"]
    lines = [f"Run {res['run_id']} ({res['offer']})"]
    if est["lines"]:
        lines.append(f"  Estimate before the run: ${est['usual_usd']:.4f}, at most ${est['most_usd']:.4f}")
    for tid, p in res["per_trigger"].items():
        extra = []
        for key, word in (("hot", "Hot"), ("to_judge", "for Claude to review"), ("no_website", "website not found"),
                          ("dropped", "dropped")):
            if p[key]:
                extra.append(f"{p[key]} {word}")
        if p["leads"] and p["new"] < p["leads"]:
            extra.append(f"{p['leads'] - p['new']} seen before")
        lines.append(f"  {tid:5} {p['name'][:50]:50} {p['ready']:4} ready of {p['leads']:4}"
                     + (f" ({', '.join(extra)})" if extra else ""))
    c = res["counts"]
    lines.append("  Heat: " + ", ".join(f"{c['heat'].get(h, 0)} {h}" for h in ("Hot", "Warm", "Cold")))
    for n in res["notes"]:
        lines.append(f"  note: {n}")
    calls = sum(r["calls"].values())
    lines.append(f"Cost: ${r['spent_usd']:.4f} ({calls} free calls). Leads file: {res['leads_file']}")
    print("\n".join(lines))
    return 0


def _rows(text: str | None) -> list[int]:
    return [int(x) for x in (text or "").replace(" ", "").split(",") if x]


def _short(v, n=80) -> str:
    if isinstance(v, list):
        v = ", ".join(str(x) for x in v[:5]) + (f" +{len(v) - 5}" if len(v) > 5 else "")
    s = str(v).replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def _judge_text(res: dict, total: int) -> str:
    """Compact review list: each trigger's rules once, then one line per row with its useful facts."""
    rows = sorted(res["to_judge"], key=lambda r: (r["trigger"], r["n"]))
    if not rows:
        return f"Nothing to review in run {res['run_id']}."
    head = f"{total} rows to review in run {res['run_id']}" + (f" (showing {len(rows)})" if len(rows) < total else "")
    lines, last = [head + ". Keep a row only if it meets every rule. Drop a row with a short reason."], None
    for r in rows:
        if r["trigger"] != last:
            last = r["trigger"]
            lines.append(f"\n{r['trigger']} {r['trigger_name']}. Rules:")
            lines += [f"  - {x}" for x in r["judge_rules"]]
            if (r.get("note") and r["note"] != "Claude reviews it first"
                    and not any(x in r["note"] for x in r["judge_rules"])):
                lines.append(f"  - {r['note']}")
        facts = {k: v for k, v in (r.get("facts") or {}).items() if v not in (None, "", [], False)
                 and k not in ("thumbnails", "channel_url", "subscribers_source")}
        lines.append(f"#{r['n']} {r['name']} | {_short(r['summary'], 110)} | site: {r.get('website') or '-'} | "
                     f"{r['proof_url']}" + (" | " + "; ".join(f"{k}={_short(v, 60)}" for k, v in facts.items())
                                            if facts else ""))
    return "\n".join(lines)


def cmd_judge(a) -> int:
    try:
        if not a.keep and not a.drop and not a.note:
            res = judge_rows(a.run)
            total = len(res["to_judge"])
            if a.max:
                res["to_judge"] = res["to_judge"][: a.max]
            text = _judge_text(res, total)
        else:
            drop, notes = {}, {}
            for target, items in ((drop, a.drop), (notes, a.note)):
                for d in items or []:
                    n, _, why = d.partition(":")
                    try:
                        target[int(n)] = why.strip()
                    except ValueError:
                        raise ValueError(f"Use ROW:reason, e.g. 4:\"staffing agency\" (got '{d}')") from None
            res = judge_apply(a.run, _rows(a.keep), drop, notes)
            text = (f"Kept {res['kept']}, dropped {res['dropped']}"
                    + (f", skipped {res['skipped']}" if res["skipped"] else "")
                    + f". {res['left_to_judge']} left to review.")
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    out(res, a.json, text)
    return 0


def cmd_enrich(a) -> int:
    try:
        res = enrich(a.run, dry_run=a.dry_run, free_only=a.free)
        if res.get("done"):
            res["sheet"] = after_enrich(res["run_id"], res["done"], res["receipt"], res["estimate"])
    except (ValueError, ComposioError) as e:
        print(e, file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(res, indent=2, default=str))
        return 0
    est = res["estimate"]
    if not (res["rows"] or res["paid_rows"]):
        lines = ["Nothing to enrich: every qualified row of this run has its contacts."]
    elif res.get("dry_run"):
        lines = [f"Would enrich {res['rows']} rows: free contact data for each, and a paid search for a person "
                 f"and an email for {res['paid_rows']} rows with a website. About ${est['usual_usd']:.4f}, "
                 f"at most ${est['most_usd']:.4f}. Nothing was spent."]
    else:
        r = res["receipt"]
        lines = [f"Enriched {len(res['done'])} rows: " + ", ".join(f"{v} {k}" for k, v in res["labels"].items())
                 + f". Cost ${r['spent_usd']:.4f} (estimate ${est['usual_usd']:.4f}, at most ${est['most_usd']:.4f})."]
    lines += [f"  note: {n}" for n in res["notes"]]
    if (res.get("sheet") or {}).get("updated"):
        lines.append(f"  Updated {res['sheet']['updated']} rows in your sheet.")
    print("\n".join(lines))
    return 0


def cmd_sheet(a) -> int:
    try:
        if a.create or a.use:
            res = setup_sheet(title=a.title, use=a.use, account=a.account)
            text = f"Sheet ready: {res['url']}\n  Tabs: " + ", ".join(res.get("tabs") or res["offers"])
            if res.get("google_account"):
                text += f"\n  Google account: {res['google_account']}"
            if (res.get("accounts_connected") or 0) > 1 and res.get("account_picked_by") == "default":
                text += (f" ({res['accounts_connected']} Google accounts are connected in Composio."
                         " To use a different one, add --account EMAIL.)")
        else:
            p = load_profile()["sheet"]
            res = {"id": p.get("id"), "url": p.get("url"), "google_account": p.get("google_account")}
            text = f"Sheet: {p['url']}" if p.get("url") else "There is no sheet yet. Create one with: tl.py sheet --create"
            if p.get("url") and p.get("google_account"):
                text += f"\n  Google account: {p['google_account']}"
    except (ValueError, ComposioError) as e:
        print(e, file=sys.stderr)
        return 2
    out(res, a.json, text)
    return 0


def cmd_deliver(a) -> int:
    try:
        res = deliver(a.run, dry_run=a.dry_run, csv=a.csv)
    except (ValueError, ComposioError) as e:
        print(e, file=sys.stderr)
        return 2
    skipped = ", ".join(f"{v} {k}" for k, v in res["not_delivered"].items())
    if res.get("dry_run"):
        text = f"Would add {res['rows']} rows ({res['hot']} Hot) to the '{res['tab']}' tab. Nothing was written."
    elif "csv" in res:
        text = f"Added {res['rows']} rows to CSV" + (": " + ", ".join(res["csv"]) if res["csv"] else " (nothing new)")
    elif not res["rows"]:
        text = f"Nothing new to add: every ready lead of this run is already in your sheet. {res['sheet']}"
    else:
        text = f"Added {res['rows']} rows ({res['hot']} Hot) to the '{res['tab']}' tab: {res['sheet']}"
    if skipped:
        text += f"\n  Not delivered: {skipped}."
    if res.get("best_hot") and not res.get("dry_run"):
        text += "\nBest Hot rows:" + "".join(f"\n  {b['name']} | {b['why_now']} | {b['proof']} | {b['how_to_reach']}"
                                         for b in res["best_hot"])
    out(res, a.json, text)
    return 0


def cmd_status(a) -> int:
    s = setup_status()
    if not s["ready"]:
        text = "Not set up. No offers are chosen. Run /triggerleads:setup."
    else:
        lines = ["Offers:"]
        for o in s["offers"]:
            t = ", ".join(o["triggers"]) if isinstance(o["triggers"], list) else "all its triggers"
            lines.append(f"  {o['name']} ({o['slug']}): {t}")
        lim = s["limits"]
        lines.append(f"Spend limits: ${lim['per_run']:.2f} a run, ${lim['per_day']:.2f} a day, "
                     f"${lim['per_month']:.2f} a month. Spent today ${s['spend']['today_usd']:.4f}, "
                     f"this month ${s['spend']['month_usd']:.4f}.")
        q = s["inputs"]["queries"]
        lines.append("YouTube niche keywords: " + ("; ".join(q) if q else "none"))
        lines.append("Website list: " + (s["inputs"]["sites"] or "none"))
        lines.append("Keys: " + ", ".join(f"{k} {'set' if v else 'not set'}" for k, v in s["keys"].items()))
        sheet = s["sheet"]
        lines.append("Sheet: " + (f"{sheet['url']} ({sheet.get('google_account') or 'account not known'})"
                                  if sheet.get("url") else "none yet (leads can go to CSV files)"))
        if s["missing"]:
            lines.append("Still needed for your triggers: " + ", ".join(s["missing"]))
        text = "\n".join(lines)
    out(s, a.json, text)
    return 0


def _pairs(items: list[str] | None, what: str) -> dict:
    out_ = {}
    for it in items or []:
        k, sep, v = it.partition("=")
        if not sep:
            raise ValueError(f"Use NAME=VALUE for {what}, e.g. {'per_run=1' if what == 'limits' else 'web-design=WD-1,WD-3'}")
        out_[k.strip()] = v.strip()
    return out_


def cmd_set(a) -> int:
    try:
        changes = {}
        if a.offers is not None:
            changes["offers"] = [x.strip() for x in a.offers.split(",") if x.strip()]
        if a.triggers:
            changes["triggers"] = {k: v.split(",") for k, v in _pairs(a.triggers, "triggers").items()}
        if a.limit:
            try:
                changes["limits"] = {k: float(v.lstrip("$")) for k, v in _pairs(a.limit, "limits").items()}
            except ValueError:
                raise ValueError("Limits are dollar amounts, e.g. --limit per_run=1.50") from None
        if a.queries is not None:
            changes["queries"] = a.queries.split(";")
        if a.sites is not None:
            changes["sites"] = a.sites
        if a.job_location:
            changes["job_location"] = a.job_location
        if not changes:
            print("There is nothing to change. See: tl.py set --help", file=sys.stderr)
            return 2
        save_settings(**changes)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    return cmd_status(a)


def cmd_key(a) -> int:
    from engine.keys import KNOWN, set_key
    if a.name not in KNOWN:
        # never echo the value: users sometimes type the key itself here
        print(f"Type a key name after key, not the key. Names: {', '.join(KNOWN)}. "
              f"Example: tl.py key TREG_TOKEN. Then paste the key when it asks.", file=sys.stderr)
        return 2
    if sys.stdin.isatty():
        import getpass
        value = getpass.getpass(f"Paste your {a.name}, then push Enter. The key does not show on the screen: ")
    else:
        value = sys.stdin.read()
    value = value.strip()
    if not value or "\n" in value or " " in value:
        print("This is not a valid key (it is empty or it has spaces). Nothing is saved.", file=sys.stderr)
        return 2
    from engine.paths import keys_file
    path = keys_file()
    before = path.read_text(encoding="utf-8") if path.exists() else None
    set_key(a.name, value)
    res = check_keys([a.name])[a.name]
    if res["ok"] is False:  # a key the tool refused is not kept; any earlier key stays
        if before is None:
            path.unlink()
        else:
            path.write_text(before, encoding="utf-8")
        out({"saved": None, **res}, a.json, f"{a.name} was not saved: {res['note']}. Check it and try again.")
        return 1
    mark = {True: "works", None: "not checked"}[res["ok"]]
    out({"saved": a.name, **res}, a.json, f"Saved {a.name}: {mark} ({res['note']}).")
    return 0 if res["ok"] is not False else 1


def cmd_keys(a) -> int:
    st = keys_status()
    res = check_keys([k for k, v in st.items() if v["set"]]) if a.test else {}
    lines = []
    for k, v in st.items():
        line = f"  {k:17} {'set (' + v['where'] + ')' if v['set'] else 'not set'}"
        if k in res:
            line += " - " + {True: "works", False: "NOT accepted", None: "not checked"}[res[k]["ok"]] + f": {res[k]['note']}"
        lines.append(line + f"\n      {v['about']}")
    out({"keys": st, "test": res}, a.json, "Keys (values are never shown):\n" + "\n".join(lines))
    return 1 if any(r["ok"] is False for r in res.values()) else 0


def cmd_where(a) -> int:
    d = {"plugin": str(ROOT), "data": str(data_dir())}
    out(d, a.json, f"Plugin: {d['plugin']}\nData:   {d['data']}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="tl", description="TriggerLeads engine")
    p.add_argument("--json", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    r = sub.add_parser("recipes")
    r.add_argument("--offer")
    sub.add_parser("spend")
    sub.add_parser("where")
    rn = sub.add_parser("run")
    rn.add_argument("--offer", required=True)
    rn.add_argument("--trigger", action="append", help="trigger id or key; repeat; default = all for the offer")
    rn.add_argument("--dry-run", action="store_true", help="show what would run and the cost; call nothing")
    j = sub.add_parser("judge", help="list rows for Claude to review, or record its verdicts")
    j.add_argument("--run", default="last")
    j.add_argument("--note", action="append", help="ROW:note - keep the row with a flag for the user (shown in Notes)")
    j.add_argument("--max", type=int, help="show at most this many rows (review in batches)")
    j.add_argument("--keep", help="row numbers to keep, e.g. 3,5,8")
    j.add_argument("--drop", action="append", help='row:reason, repeat, e.g. 4:"a designer, not a creator"')
    en = sub.add_parser("enrich", help="contacts for every qualified row (free data, then paid search)")
    en.add_argument("--run", default="last")
    en.add_argument("--dry-run", action="store_true", help="show the rows and the cost; call nothing")
    en.add_argument("--free", action="store_true", help="free contact data only; no paid search")
    sh = sub.add_parser("sheet", help="show, create or connect the Google Sheet")
    sh.add_argument("--create", action="store_true")
    sh.add_argument("--title", default="TriggerLeads")
    sh.add_argument("--use", help="an existing sheet's URL or id")
    sh.add_argument("--account", help="which connected Google account to use (its email or Composio id)")
    dl = sub.add_parser("deliver", help="add a run's ready leads to the sheet")
    dl.add_argument("--run", default="last")
    dl.add_argument("--dry-run", action="store_true")
    dl.add_argument("--csv", action="store_true", help="write CSV files instead of the sheet")
    sub.add_parser("status", help="what is set up: offers, triggers, limits, keys, sheet")
    st = sub.add_parser("set", help="save setup choices")
    st.add_argument("--offers", help="offer slugs, comma separated (replaces the list)")
    st.add_argument("--triggers", action="append", help="OFFER=ID,ID; repeat, e.g. web-design=WD-1,WD-3")
    st.add_argument("--limit", action="append", help="per_run|per_day|per_month=DOLLARS; repeat")
    st.add_argument("--queries", help='YouTube niche keywords, separated by ";" (empty string clears)')
    st.add_argument("--sites", help="file with business websites, one per line (empty string clears)")
    st.add_argument("--job-location", help="where to search job posts, e.g. United States")
    k = sub.add_parser("key", help="save one key (reads it hidden, or from stdin); then checks it")
    k.add_argument("name")
    ks = sub.add_parser("keys", help="which keys are set (never their values)")
    ks.add_argument("--test", action="store_true", help="check each key with a free call")
    a = p.parse_args(argv)
    return {"check": cmd_check, "recipes": cmd_recipes, "spend": cmd_spend,
            "where": cmd_where, "run": cmd_run, "judge": cmd_judge, "enrich": cmd_enrich, "sheet": cmd_sheet,
            "deliver": cmd_deliver, "status": cmd_status, "set": cmd_set, "key": cmd_key,
            "keys": cmd_keys}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())

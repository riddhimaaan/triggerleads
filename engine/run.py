"""A find run: pick the triggers for an offer, send each to its finder, collect leads with proof.

Output: runs/<run_id>.leads.json (all leads + stats + notes) and runs/<run_id>.json (the cost receipt).
"""
from __future__ import annotations

import importlib
import json
import sys
import threading
from collections import defaultdict
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Callable

from . import treg
from .check import NO_WEBSITE, apply_verdicts, check
from .ledger import LimitReached, Meter, estimate
from .reach import enrich_one, free_reach, searchable
from .reach import plan as reach_plan
from .score import score
from .lead import Lead
from .paths import ledger_file, runs_dir
from .profile import limits_from, load_profile
from .recipes import load_offers, load_prices, load_recipes
from .state import Dropped, Seen, SubscriberHistory

# The finder for each trigger.
FINDER = {
    "VE-1": "youtube", "VE-2": "youtube", "VE-3": "youtube", "VE-6": "youtube",
    "TH-1": "youtube", "TH-2": "youtube", "TH-3": "youtube",
    "VE-5": "jobs", "CE-1": "jobs",
    "CE-3": "domains", "WD-5": "domains",
    "WD-3": "news", "WD-4": "news",
    "CE-4": "launches",
    "WD-1": "websites", "WD-2": "websites",
    "VE-4": "linkedin", "TH-4": "chatter", "CE-5": "chatter", "CE-2": "people",
}
LEAD_FIELDS = {f.name for f in fields(Lead)}
PAID = {"linkedin", "chatter", "people"}  # these need the user's Treg key
STATUS_ORDER = {"ready": 0, "to_judge": 1, "seen": 2, "dropped": 3}
ORDER = ["launches", "news", "people", "chatter", "jobs", "domains", "websites", "linkedin", "youtube"]  # quick ones first


@dataclass
class Ctx:
    meter: Meter
    seen: Seen
    history: SubscriberHistory
    inputs: dict
    log: Callable[[str], None]
    files: Path = Path(".")     # this run's own folder for images and other files
    stats: dict = field(default_factory=lambda: defaultdict(int))
    notes: list = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def stats_add(self, key: str, n: int = 1) -> None:
        with self._lock:
            self.stats[key] += n

    def note(self, text: str) -> None:
        self.notes.append(text)
        self.log(text)


def _stderr(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def choose(offer_slug: str, trigger_keys: list[str] | None, recipes: dict, offers: dict) -> list[dict]:
    if offer_slug not in offers:
        raise ValueError(f"Unknown offer '{offer_slug}'. Offers: {', '.join(offers)}")
    keys = trigger_keys or offers[offer_slug]["triggers"]
    out = []
    for k in keys:
        r = recipes.get(k) or next((x for x in recipes.values() if x["id"] == k), None)
        if not r:
            raise ValueError(f"Unknown trigger '{k}'")
        out.append(r)
    return out


def _finder(name: str):
    return importlib.import_module(f".finders.{name}", __package__)


def run_find(offer_slug: str, trigger_keys: list[str] | None = None, inputs: dict | None = None,
             log: Callable[[str], None] = _stderr, meter: Meter | None = None, dry_run: bool = False) -> dict:
    recipes, offers, prices = load_recipes(), load_offers(), load_prices()
    profile = load_profile()
    inputs = {**(profile.get("inputs") or {}), **{k: v for k, v in (inputs or {}).items() if v not in (None, [], "")}}
    meter = meter or Meter(prices, limits_from(profile), ledger_file(), runs_dir())
    ctx = Ctx(meter=meter, seen=Seen(), history=SubscriberHistory(), inputs=inputs, log=log,
              files=runs_dir() / meter.run_id)

    # no triggers named: the ones the user picked in /setup for this offer, else all of the offer's triggers
    chosen = choose(offer_slug, trigger_keys or (profile.get("triggers") or {}).get(offer_slug), recipes, offers)
    groups: dict[str, list[dict]] = defaultdict(list)
    has_treg = treg.available()
    for r in chosen:
        f = FINDER.get(r["id"])
        if f in PAID and not has_treg:
            ctx.note(f"{r['id']} {r['name']}: skipped. It needs a Treg key. Add one with /triggerleads:setup.")
        else:
            groups[f].append(r)

    # cost before the run: every paid finder says what it plans to call
    plan_items: list[dict] = []
    for name in groups:
        mod = _finder(name)
        if hasattr(mod, "plan"):
            plan_items += [it for it in mod.plan(ctx, groups[name]) if it.get("units")]
    est = estimate(prices, plan_items) if plan_items else {"usual_usd": 0.0, "most_usd": 0.0, "lines": [], "unpriced": []}
    if plan_items:
        log(f"Paid tools: about ${est['usual_usd']:.4f}, at most ${est['most_usd']:.4f} "
            f"(run limit ${meter.limits.per_run:.2f}).")
        if est["most_usd"] > meter.limits.per_run:
            ctx.note(f"The most this run can cost (${est['most_usd']:.4f}) is more than the per-run limit "
                     f"(${meter.limits.per_run:.2f}). The run stops at the limit.")
    if dry_run:
        return {"run_id": None, "dry_run": True, "offer": offer_slug, "triggers": [r["id"] for r in chosen],
                "would_run": {n: [r["id"] for r in rs] for n, rs in groups.items()}, "estimate": est,
                "notes": ctx.notes}

    leads: list[Lead] = []
    for name in ORDER:
        if name not in groups:
            continue
        log(f"== {name}: {', '.join(r['id'] for r in groups[name])}")
        try:
            leads += _finder(name).run(ctx, groups[name])
        except LimitReached as e:
            ctx.note(str(e))
            break
        except treg.TregError as e:
            if e.status == 402:
                ctx.note(f"{name}: the Treg balance is too low. Add money at treg.to, then run again.")
            else:
                ctx.note(f"{name} failed: {e}"[:300])
        except Exception as e:  # one broken source must not lose the others' leads
            ctx.note(f"{name} failed: {type(e).__name__}: {str(e)[:200]}")

    # one lead per trigger per company/channel; flag ones found in earlier runs
    unique: dict[tuple, Lead] = {}
    for l in leads:
        unique.setdefault((l.recipe, l.entity), l)
    leads = list(unique.values())
    for l in leads:
        l.new = f"{l.recipe}|{l.entity}" not in ctx.seen.data
    ctx.history.save()

    # Check (website or drop) -> Score. Contacts come later, in enrich, after Claude's review.
    counts = {"status": check(leads, recipes, dropped=Dropped().active())}
    counts["heat"] = score(leads, recipes, ctx.seen.data)
    leads.sort(key=lambda l: (STATUS_ORDER.get(l.status, 9), -l.score))
    for i, l in enumerate(leads, 1):
        l.n = i

    per_trigger: dict[str, dict] = {}
    for r in chosen:
        mine = [l for l in leads if l.trigger_id == r["id"]]
        no_site = sum(l.status == "dropped" and l.status_reason == NO_WEBSITE for l in mine)
        per_trigger[r["id"]] = {"name": r["name"], "leads": len(mine), "new": sum(l.new for l in mine),
                                "ready": sum(l.status == "ready" for l in mine),
                                "hot": sum(l.heat == "Hot" and l.status in ("ready", "to_judge") for l in mine),
                                "to_judge": sum(l.status == "to_judge" for l in mine),
                                "no_website": no_site,
                                "dropped": sum(l.status == "dropped" for l in mine) - no_site}
    ready = [l for l in leads if l.status == "ready"]
    out_path = runs_dir() / f"{meter.run_id}.leads.json"
    result = {
        "run_id": meter.run_id, "offer": offer_slug, "triggers": [r["id"] for r in chosen],
        "inputs": {k: v for k, v in inputs.items() if "key" not in k.lower()},
        "per_trigger": per_trigger, "counts": counts, "estimate": est,
        "stats": dict(ctx.stats), "notes": ctx.notes,
        "leads": [l.to_dict() for l in leads],
    }
    out_path.write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    receipt = meter.finish(leads=len(leads), actionable=len(ready),
                           extra={"offer": offer_slug, "leads_file": str(out_path), "per_trigger": per_trigger})
    result["receipt"] = receipt
    result["leads_file"] = str(out_path)
    return result


# ---- after a run: Claude's review and paid reach --------------------------------------------
def load_run(run_id: str) -> tuple[Path, dict]:
    """A saved run by id, any unique part of it, or 'last'."""
    files = sorted(runs_dir().glob("*.leads.json"))
    if run_id != "last":
        files = [f for f in files if run_id in f.name]
    if not files:
        raise ValueError(f"No run matches '{run_id}'.")
    if run_id != "last" and len(files) > 1:
        raise ValueError(f"'{run_id}' matches {len(files)} runs. Give more of the run ID.")
    path = files[-1]
    return path, json.loads(path.read_text(encoding="utf-8"))


def _save_run(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
    tmp.replace(path)


def judge_rows(run_id: str) -> dict:
    path, data = load_run(run_id)
    recipes = load_recipes()
    rows = [{"n": l["n"], "trigger": l["trigger_id"], "name": l["name"], "summary": l["summary"],
             "proof_url": l["proof_url"], "website": l.get("website"), "facts": l.get("facts"),
             "judge_rules": recipes[l["recipe"]].get("judge_rules", []),
             "trigger_name": recipes[l["recipe"]]["name"], "note": l.get("status_reason")}
            for l in data["leads"] if l.get("status") == "to_judge"]
    return {"run_id": data["run_id"], "to_judge": rows}


def judge_apply(run_id: str, keep: list[int], drop: dict[int, str], notes: dict[int, str] | None = None) -> dict:
    path, data = load_run(run_id)
    done = apply_verdicts(data["leads"], keep, drop, notes)
    remember = Dropped()  # later runs drop these again by themselves, without asking Claude
    for l in data["leads"]:
        if l["n"] in drop and l.get("status") == "dropped":
            remember.mark(f"{l['recipe']}|{l['entity']}", l.get("status_reason") or "not a fit")
    remember.save()
    _save_run(path, data)
    return {"run_id": data["run_id"], **done,
            "left_to_judge": sum(l.get("status") == "to_judge" for l in data["leads"])}


def _as_lead(row: dict) -> Lead:
    return Lead(**{k: row[k] for k in LEAD_FIELDS if k in row})


def enrich(run_id: str, dry_run: bool = False, free_only: bool = False,
           log: Callable[[str], None] = _stderr) -> dict:
    """Contacts for every qualified row of a run. Free first: the website's pages, or the creator's
    channel and links. Then paid (Treg: a person and a checked email) for each row that had a website
    or a named person before the free step, once per company. Rows done before are not done again."""
    path, data = load_run(run_id)
    prices = load_prices()
    ready = [l for l in data["leads"] if l.get("status") == "ready"]
    free_todo = [l for l in ready if not l.get("enriched")]
    pay = not free_only and treg.available()
    groups: dict[str, list[dict]] = {}  # one paid search per company; its other rows get the same result
    for l in ready:  # decided before the free step, so the estimate holds
        if pay and searchable(l) and (l.get("reach") or {}).get("enrich_steps") is None:
            groups.setdefault(l.get("website") or l["entity"], []).append(l)
    paid_todo = [g[0] for g in groups.values()]
    est = estimate(prices, reach_plan(paid_todo)) if paid_todo else {"usual_usd": 0.0, "most_usd": 0.0, "lines": [], "unpriced": []}
    notes = [] if free_only or treg.available() else ["There is no Treg key, so only free contact data. Add a key with /triggerleads:setup."]
    base = {"run_id": data["run_id"], "rows": len(free_todo), "paid_rows": len(paid_todo), "estimate": est}
    if dry_run or not (free_todo or paid_todo):
        return {**base, "dry_run": dry_run, "notes": notes}
    meter = Meter(prices, limits_from(load_profile()), ledger_file(), runs_dir())
    ctx = Ctx(meter=meter, seen=Seen(), history=SubscriberHistory(), inputs={}, log=log)
    log(f"Enriching: free contact data for {len(free_todo)} rows, paid search for {len(paid_todo)} rows "
        f"(about ${est['usual_usd']:.4f}, at most ${est['most_usd']:.4f}).")
    leads = [_as_lead(l) for l in free_todo]
    free_reach(ctx, leads)
    for row, lead in zip(free_todo, leads):
        row["website"], row["website_source"], row["reach"], row["enriched"] = (
            lead.website, lead.website_source, lead.reach, True)
    for g in groups.values():
        l = g[0]
        try:
            enrich_one(ctx, l)
        except LimitReached as e:
            notes.append(str(e))
            break
        except treg.TregError as e:
            if e.status == 402:
                notes.append("The Treg balance is too low. Add money at treg.to, then run enrich again.")
                break
            notes.append(f"row {l['n']}: {e}"[:200])
        except Exception as e:
            notes.append(f"row {l['n']}: {type(e).__name__}: {str(e)[:150]}")
        if (l.get("reach") or {}).get("enrich_steps") is not None:
            for other in g[1:]:
                other["reach"] = json.loads(json.dumps(l["reach"]))
    _save_run(path, data)
    done = [l for l in ready if l.get("enriched")]
    labels: dict[str, int] = {}
    for l in done:
        lab = (l.get("reach") or {}).get("label", "Not found")
        labels[lab] = labels.get(lab, 0) + 1
    receipt = meter.finish(leads=len(done), actionable=labels.get("Verified", 0) + labels.get("Risky", 0),
                           extra={"kind": "enrich", "of_run": data["run_id"]})
    return {**base, "done": [l["n"] for l in done], "labels": labels, "notes": notes, "receipt": receipt}

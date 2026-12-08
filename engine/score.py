"""Step 3, Score: Hot, Warm or Cold, plus a one-line "why now". Free.

Points:
  trigger strength  3 = they asked or are hiring for it, 2 = a fresh event, 1 = a state that's true now
  freshness         +2 in the first quarter of the trigger's window, +1 in the first half;
                    +1 for state triggers with no window (checked today)
  stacking          +2 for each other trigger at the same company or channel (this run or the last 90 days)
Hot >= 5, Warm >= 3, else Cold. One fresh ask or job post is Hot; a state trigger needs company.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from .check import age_days, parse_day
from .lead import Lead
from .web import base_domain

STRENGTH = {
    # asked for it or hiring for it
    "TH-4": 3, "CE-5": 3, "VE-5": 3, "CE-1": 3,
    # fresh events
    "CE-2": 2, "CE-3": 2, "CE-4": 2, "WD-3": 2, "WD-4": 2, "WD-5": 2, "VE-1": 2, "VE-4": 2, "VE-6": 2,
    # states that are true today
    "VE-2": 1, "VE-3": 1, "TH-1": 1, "TH-2": 1, "TH-3": 1, "WD-1": 1, "WD-2": 1,
}
HOT, WARM = 5, 3
STACK_DAYS = 90


def group_key(lead: Lead) -> str:
    """Pure: the same company seen through different triggers shares its website."""
    return f"site:{base_domain(lead.website)}" if lead.website else lead.entity


def points(lead: Lead, recipe: dict, others: int, today: date) -> int:
    """Pure."""
    p = STRENGTH.get(lead.trigger_id, 1)
    fresh, age = recipe.get("fresh_within_days"), age_days(lead.when, today)
    if fresh and age is not None:
        p += 2 if age <= fresh / 4 else 1 if age <= fresh / 2 else 0
    elif not fresh:
        p += 1
    return p + 2 * others


def heat_of(score: int) -> str:
    return "Hot" if score >= HOT else "Warm" if score >= WARM else "Cold"


def _ago(age: int | None) -> str:
    if age is None:
        return ""
    return " (today)" if age <= 0 else " (yesterday)" if age == 1 else f" ({age} days ago)"


def why_now(lead: Lead, recipe: dict, other_names: list[str], today: date) -> str:
    """Pure: what happened, when, what else is going on there, and how to open."""
    age = age_days(lead.when, today) if recipe.get("fresh_within_days") else None
    line = lead.summary.rstrip(".") + _ago(age) + "."
    if other_names:
        line += " Also: " + "; ".join(other_names) + "."
    if recipe.get("why_now_hint"):
        line += " Tip: " + recipe["why_now_hint"]
    return line


def score(leads: list[Lead], recipes: dict, seen: dict | None = None, today: date | None = None) -> dict[str, int]:
    """Scores every lead that isn't dropped. seen = Seen.data ('recipe|entity' -> first date)."""
    today = today or date.today()
    # other triggers at the same place: this run, plus earlier runs in the last 90 days
    names: dict[str, set[str]] = defaultdict(set)
    ent_key = {}
    for l in leads:
        if l.status == "dropped":
            continue
        k = group_key(l)
        ent_key[l.entity] = k
        names[k].add(recipes[l.recipe]["name"])
    for key, first in (seen or {}).items():
        rkey, _, entity = key.partition("|")
        d = parse_day(first)
        if entity in ent_key and rkey in recipes and d and today - d <= timedelta(days=STACK_DAYS):
            names[ent_key[entity]].add(recipes[rkey]["name"])
    counts: dict[str, int] = {}
    for l in leads:
        if l.status == "dropped":
            continue
        r = recipes[l.recipe]
        others = sorted(names[group_key(l)] - {r["name"]})
        l.score = points(l, r, len(others), today)
        l.heat = heat_of(l.score)
        l.why_now = why_now(l, r, others, today)
        counts[l.heat] = counts.get(l.heat, 0) + 1
    return counts

"""Step 2, Check: is the lead real, recent and provable? Free.

Every lead ends with one status:
  dropped   no proof link, no date, or older than the trigger's freshness window (never delivered)
  seen      an earlier run already found this trigger here (not delivered again)
  to_judge  Claude must review it against the recipe's judge rules first
  ready     goes to the sheet

A company lead needs its website from the trigger source; without one it is dropped as
'Website not found' (the website is never guessed). Creator triggers need no website: the
channel, the post or the profile is the contact.
"""
from __future__ import annotations

from datetime import date, datetime
from email.utils import parsedate_to_datetime

from .lead import Lead

NO_WEBSITE = "Website not found"
CREATORS = {"VE-1", "VE-2", "VE-3", "VE-4", "VE-6", "TH-1", "TH-2", "TH-3", "TH-4"}


def parse_day(when) -> date | None:
    """Pure: a date from '2026-12-01', '2026-12-01T10:00:00Z' or an RSS date like 'Mon, 01 Dec 2026 10:00:00 GMT'."""
    if not when:
        return None
    s = str(when).strip()
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        pass
    try:
        return parsedate_to_datetime(s).date()
    except (TypeError, ValueError, IndexError):
        pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def age_days(when, today: date) -> int | None:
    d = parse_day(when)
    return (today - d).days if d else None


def check_one(lead: Lead, recipe: dict, today: date, dropped_why: str | None = None) -> tuple[str, str | None]:
    """Pure: (status, reason) for one lead. dropped_why: Claude dropped this lead in an earlier run."""
    if not lead.proof_url:
        return "dropped", "no proof link"
    age = age_days(lead.when, today)
    if age is None:
        return "dropped", "no date"
    fresh = recipe.get("fresh_within_days")
    if fresh and age > fresh:
        return "dropped", f"too old ({age} days, this trigger allows {fresh})"
    if not lead.new:
        return "seen", "found in an earlier run"
    if dropped_why is not None:
        reason = dropped_why if dropped_why.startswith("Claude") else f"Claude: {dropped_why}"
        return "dropped", f"{reason} (an earlier run)"
    if lead.unproven:
        return "dropped", lead.unproven
    if not lead.website and lead.trigger_id not in CREATORS:
        return "dropped", NO_WEBSITE
    if lead.needs_judge:
        return "to_judge", lead.judge_note or "Claude reviews it first"
    return "ready", None


def check(leads: list[Lead], recipes: dict, today: date | None = None,
          dropped: dict[str, str] | None = None) -> dict[str, int]:
    today = today or date.today()
    dropped = dropped or {}
    counts: dict[str, int] = {}
    for i, l in enumerate(leads, 1):
        l.n = i
        l.status, l.status_reason = check_one(l, recipes[l.recipe], today, dropped.get(f"{l.recipe}|{l.entity}"))
        counts[l.status] = counts.get(l.status, 0) + 1
    return counts


def apply_verdicts(leads: list[dict], keep: list[int], drop: dict[int, str],
                   notes: dict[int, str] | None = None) -> dict[str, int]:
    """Claude's review of 'to_judge' rows (by row number). Works on the saved dicts.
    notes: rows kept with a flag for the user, shown in the sheet's Notes column."""
    by_n = {l["n"]: l for l in leads}
    done = {"kept": 0, "dropped": 0, "skipped": 0}
    notes = notes or {}
    for n in dict.fromkeys(list(keep) + list(notes)):
        l = by_n.get(n)
        if not l or l["status"] != "to_judge":
            done["skipped"] += 1
            continue
        l["status"], l["status_reason"] = "ready", (f"Claude: {notes[n]}" if notes.get(n) else "checked by Claude")
        done["kept"] += 1
    for n, why in drop.items():
        l = by_n.get(n)
        if not l or l["status"] not in ("to_judge", "ready"):
            done["skipped"] += 1
            continue
        l["status"], l["status_reason"] = "dropped", f"Claude: {why}" if why else "Claude: not a fit"
        done["dropped"] += 1
    return done

"""CE-2: someone started as VP Sales / Head of Sales / Head of Growth in the last 90 days (Treg, paid).

One Crustdata people search ($0.009 a person returned). The 'limit' is the price dial, so the
search asks for exactly max_people records. Each record is then checked again here: the matching
role must be current, recent, at an 11-200 person company, and not a title we drop.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from .. import treg
from ..lead import Lead
from ..web import company_site

SEARCH = "crustdata.people.search"
TITLE_FIELD = "experience.employment_details.current.title"
FIELDS = ["basic_profile.name", "basic_profile.headline", "basic_profile.location.country",
          "experience.employment_details.current", "social_handles"]
BANDS = {(1, 10): "1-10", (11, 50): "11-50", (51, 200): "51-200", (201, 500): "201-500",
         (501, 1000): "501-1000", (1001, 5000): "1001-5000", (5001, 10000): "5001-10000"}


def _max_people(ctx) -> int:
    return max(1, int(ctx.inputs.get("max_people", 15)))


def plan(ctx, recipes: list[dict]) -> list[dict]:
    return [{"tool": "treg", "endpoint": SEARCH, "units": _max_people(ctx)}]


def bands_for(lo: int, hi: int) -> list[str]:
    """Pure: Crustdata headcount ranges that sit inside lo..hi."""
    return [label for (a, b), label in BANDS.items() if a >= lo and b <= hi]


def build_body(rules: dict, today: date, limit: int, country: str | None) -> dict:
    """Pure: the search body (same shape as the 8 Dec test call that worked)."""
    lo, hi = rules.get("company_staff_between", [11, 200])
    since = today - timedelta(days=rules.get("started_within_days", 90))
    conds = [
        {"op": "or", "conditions": [{"field": TITLE_FIELD, "type": "(.)", "value": t} for t in rules["titles"]]},
        {"field": "experience.employment_details.current.start_date", "type": ">", "value": since.isoformat()},
        {"field": "experience.employment_details.current.company_headcount_range", "type": "in",
         "value": bands_for(lo, hi)},
    ]
    if country:
        conds.append({"field": "basic_profile.location.country", "type": "=", "value": country})
    return {"filters": {"op": "and", "conditions": conds}, "fields": FIELDS, "limit": limit}


def _title_re(titles: list[str]) -> re.Pattern:
    # "VP Sales" also matches "VP, Sales" / "Vice President of Sales"
    alts = []
    for t in titles:
        words = [w for w in re.split(r"\W+", t.lower()) if w and w != "of"]
        words = ["(vp|vice president)" if w == "vp" else re.escape(w) for w in words]
        alts.append(r"\b" + r"\W+(of\W+)?".join(words) + r"\b")
    return re.compile("|".join(alts), re.I)


def matching_role(person: dict, rules: dict, today: date) -> tuple[dict | None, str]:
    """Pure: the current role that makes this a hit, or (None, why not)."""
    want, drop = _title_re(rules["titles"]), re.compile("|".join(map(re.escape, rules.get("drop_titles", []))) or r"$^", re.I)
    since = today - timedelta(days=rules.get("started_within_days", 90))
    lo, hi = rules.get("company_staff_between", [11, 200])
    ok_bands = set(bands_for(lo, hi))
    roles = ((person.get("experience") or {}).get("employment_details") or {}).get("current") or []
    if isinstance(roles, dict):
        roles = [roles]
    why = "no current sales-leader role"
    for r in roles:
        title = r.get("title") or ""
        if not want.search(title):
            continue
        if drop.search(title):
            why = f"title dropped ({title})"
            continue
        try:
            started = date.fromisoformat(str(r.get("start_date") or "")[:10])
        except ValueError:
            why = "no start date"
            continue
        if started < since or started > today:
            why = "started too long ago"
            continue
        band = r.get("company_headcount_range")
        if band and band not in ok_bands:
            why = f"company size {band}"
            continue
        return r, ""
    return None, why


def _profile_url(person: dict) -> str | None:
    sh = person.get("social_handles") or {}
    pn = sh.get("professional_network_identifier") or {}
    return pn.get("profile_url") or sh.get("linkedin_profile_url") or person.get("linkedin_profile_url")


def run(ctx, recipes: list[dict]) -> list[Lead]:
    recipe = recipes[0]
    rules = recipe.get("hit_when", {})
    today = date.today()
    country = ctx.inputs.get("people_country", "United States")
    body = build_body(rules, today, _max_people(ctx), country)
    res = treg.call(ctx, SEARCH, body, method="POST", units=_max_people(ctx), trigger="CE-2")
    people = treg.find_list(res, ("profiles",))
    ctx.stats_add("CE-2 people returned", len(people))
    if res.get("total_count"):
        ctx.stats_add("CE-2 total matches at Crustdata", int(res["total_count"]))

    leads: list[Lead] = []
    for p in people:
        role, why = matching_role(p, rules, today)
        if not role:
            ctx.stats_add(f"CE-2 dropped: {why}")
            continue
        bp = p.get("basic_profile") or {}
        name = bp.get("name") or "Unknown"
        company = role.get("name") or role.get("company_name") or "their company"
        site = company_site(role.get("company_website"))
        profile = _profile_url(p)
        leads.append(Lead(
            recipe=recipe["key"], trigger_id="CE-2",
            entity=f"company:{site or company.lower()}", name=company,
            summary=f"{name} started as {role.get('title')} on {str(role.get('start_date'))[:10]}",
            proof_url=profile or "", when=str(role.get("start_date"))[:10],
            website=site, website_source="the person's current role (Crustdata)" if site else None,
            facts={"person": name, "title": role.get("title"), "headline": bp.get("headline"),
                   "company_size_listed": role.get("company_headcount_range"), "linkedin": profile,
                   "country": (bp.get("location") or {}).get("country") if isinstance(bp.get("location"), dict) else None},
            needs_judge=True, judge_note="; ".join(recipe.get("judge_rules", [])),
        ))
    return leads

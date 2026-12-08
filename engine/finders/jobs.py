"""Job-post triggers with JobSpy (free, Indeed): VE-5 video editor job, CE-1 first SDR/BDR job.

Rules that a word list can do are done here (staffing firms, wrong titles, too big).
Everything else is left for Claude to judge, so each lead is marked needs_judge.
"""
from __future__ import annotations

import json
import re
from datetime import date

from ..lead import Lead
from ..web import host, is_social

STAFFING = (r"staffing|recruit|talent|randstad|adecco|insight global|teksystems|robert half|kforce|aerotek|"
            r"apex systems|aquent|creative circle|outsourc")
RULES = {
    "VE-5": {
        "title_ok": re.compile(r"video|youtube|editor|post[- ]?production|videographer|reels|shorts|motion graphics", re.I),
        "not_buyer": re.compile(STAFFING + r"|agency|studios?\b|productions?\b|media group|creative group", re.I),
        "max_staff": None,
    },
    "CE-1": {
        "title_ok": re.compile(r"\bSDR\b|\bBDR\b|sales development|business development rep|founding (sales|sdr|bdr|ae)|"
                               r"first (sales|sdr|bdr)", re.I),
        "not_buyer": re.compile(STAFFING + r"|lead gen|appointment setting", re.I),
        "max_staff": 200,
    },
}
FIRST_HIRE = re.compile(r"first (sales|sdr|bdr|hire)|founding (sales|sdr|bdr|ae|account)|build(ing)? (our|the) "
                        r"(sales|outbound) (team|function|motion)|employee #?\d\b", re.I)


def size_band(s) -> tuple[int, int] | None:
    """JobSpy gives company size as text like '11 to 50' or '10,000+'."""
    nums = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", str(s or ""))]
    if not nums:
        return None
    return (nums[0], nums[-1] if len(nums) > 1 else 10**9)


def search(ctx, term: str, days: int, wanted: int = 60) -> list[dict]:
    from jobspy import scrape_jobs  # imported here: it is slow to load and only needed for job triggers

    ctx.meter.count_free("jobspy", "indeed")
    df = scrape_jobs(site_name=["indeed"], search_term=term, location=ctx.inputs.get("job_location", "United States"),
                     country_indeed=ctx.inputs.get("job_country", "USA"), results_wanted=wanted,
                     hours_old=days * 24, description_format="markdown")
    return json.loads(df.to_json(orient="records", date_format="iso")) if len(df) else []


def filter_posts(rid: str, posts: list[dict]) -> tuple[list[dict], dict[str, int]]:
    """Pure: drop wrong titles, staffing firms and big companies. Returns (kept, drop counts)."""
    rule = RULES[rid]
    kept, dropped, seen = [], {}, set()
    for p in posts:
        company, title = (p.get("company") or "").strip(), (p.get("title") or "").strip()
        key = (company.lower(), title.lower())
        if key in seen:
            continue
        seen.add(key)
        band = size_band(p.get("company_num_employees"))
        if not company or not rule["title_ok"].search(title):
            why = "wrong title"
        elif rule["not_buyer"].search(company):
            why = "staffing firm or competitor"
        elif rule["max_staff"] and band and band[0] > rule["max_staff"]:
            why = "company too big"
        else:
            kept.append(p)
            continue
        dropped[why] = dropped.get(why, 0) + 1
    return kept, dropped


def _company_site(p: dict) -> str | None:
    """Only the company's own site as given in the job post (never Indeed's company page)."""
    url = p.get("company_url_direct")
    if not url:
        return None
    h = host(url)
    return None if not h or is_social(h) or "indeed." in h else h


def run(ctx, recipes: list[dict]) -> list[Lead]:
    leads: list[Lead] = []
    for recipe in recipes:
        rid, rules = recipe["id"], recipe.get("hit_when", {})
        days = rules.get("posted_within_days", 14)
        posts: list[dict] = []
        for term in rules.get("search_terms", []):
            try:
                posts += search(ctx, term, days)
            except Exception as e:
                ctx.log(f"  job search '{term}' failed: {str(e)[:150]}")
        kept, dropped = filter_posts(rid, posts)
        ctx.stats_add(f"{rid} job posts found", len(posts))
        for why, n in dropped.items():
            ctx.stats_add(f"{rid} dropped: {why}", n)

        by_company: dict[str, list[dict]] = {}
        for p in kept:
            by_company.setdefault(p["company"].strip().lower(), []).append(p)
        for posts_ in by_company.values():
            posts_.sort(key=lambda p: p.get("date_posted") or "", reverse=True)
            p = posts_[0]
            first = any(FIRST_HIRE.search(f"{x.get('title', '')} {x.get('description', '')}") for x in posts_)
            site = _company_site(p)
            summary = f"Hiring: {p['title']}" + (f" (+{len(posts_) - 1} more)" if len(posts_) > 1 else "")
            if rid == "CE-1" and first:
                summary += " — says first or founding sales hire"
            leads.append(Lead(
                recipe=recipe["key"], trigger_id=rid, entity=f"company:{p['company'].strip().lower()}",
                name=p["company"].strip(), summary=summary, proof_url=p.get("job_url") or "",
                when=(p.get("date_posted") or date.today().isoformat())[:10],
                website=site, website_source="job post" if site else None,
                facts={"title": p["title"], "location": p.get("location"), "posts": len(posts_),
                       "company_size": p.get("company_num_employees"), "industry": p.get("company_industry"),
                       "first_hire_words": first},
                needs_judge=True,
                judge_note="; ".join(recipe.get("judge_rules", [])),
            ))
    return leads

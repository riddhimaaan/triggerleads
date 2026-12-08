"""VE-4: founders posting talking-head videos on LinkedIn with no active YouTube channel (Treg, paid).

Order keeps cost down:
  1. LinkedIn video-post search by niche (paid, $0.004 a page of up to 50 posts)
  2. free filters: founder-type headline, not a video/content seller
  3. free YouTube check by name (yt-dlp); an active channel ends it
  4. paid confirm of 2+ videos in 30 days ($0.004 a person), skipped if step 1 already showed 2
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone

from .. import treg
from ..lead import Lead
from ..web import company_site
from . import youtube as yt

SEARCH = "harvestapi.linkedin.post.search"
FOUNDER = re.compile(r"\b(co-?founder|founder|ceo|owner|managing director|principal)\b", re.I)
COMPETITOR = re.compile(r"video edit|videograph|video production|content (agency|studio|creator for)|youtube (agency|growth|"
                        r"automation)|post-?production|editor\b|thumbnail|ghostwrit|personal brand(ing)? (agency|for)", re.I)
DAY = 86400


def plan(ctx, recipes: list[dict]) -> list[dict]:
    queries = ctx.inputs.get("queries") or []
    pages = int(ctx.inputs.get("linkedin_pages", 1))
    people = int(ctx.inputs.get("max_people", 15))
    return [{"tool": "treg", "endpoint": SEARCH, "units": len(queries) * pages},
            {"tool": "treg", "endpoint": SEARCH, "units": people}]


def _ts(post: dict) -> float | None:
    pa = post.get("postedAt") or {}
    if pa.get("timestamp"):
        return pa["timestamp"] / 1000
    if pa.get("date"):
        try:
            return datetime.fromisoformat(pa["date"].replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def group_by_author(posts: list[dict], now: float, days: int = 30) -> dict[str, dict]:
    """Pure: people (not company pages) with their video posts from the last `days`."""
    out: dict[str, dict] = {}
    for p in posts:
        a = p.get("author") or {}
        if a.get("type") not in (None, "profile"):
            continue
        key = a.get("publicIdentifier") or a.get("id")
        ts = _ts(p)
        if not key or not ts or now - ts > days * DAY:
            continue
        rec = out.setdefault(key, {"author": a, "posts": {}})
        rec["posts"][p.get("id") or p.get("linkedinUrl")] = {"url": p.get("linkedinUrl"), "ts": ts,
                                                             "text": (p.get("content") or "")[:200]}
    return out


def is_candidate(author: dict) -> tuple[bool, str]:
    """Pure: founder-type headline and not someone who sells video/content work."""
    headline = f"{author.get('info') or ''} {author.get('name') or ''}"
    if COMPETITOR.search(headline):
        return False, "sells video or content work"
    if not FOUNDER.search(headline):
        return False, "not a founder or owner"
    return True, ""


def _norm(s: str) -> list[str]:
    return [t for t in re.sub(r"[^a-z ]", " ", (s or "").lower()).split() if len(t) > 1]


def name_matches_channel(person: str, channel: str) -> bool:
    """Pure: every word of the person's first and last name appears in the channel name."""
    p = _norm(person)
    if len(p) < 2:
        return False
    c = set(_norm(channel)) | {"".join(_norm(channel))}
    first, last = p[0], p[-1]
    joined = "".join(_norm(channel))
    return (first in c and last in c) or (first + last) in joined


def youtube_status(ctx, name: str, now: float) -> tuple[str, str | None]:
    """'none', 'inactive' or 'active' (+ channel url). Free."""
    found = yt.search_channels(ctx, name, n=5, prefixes=("ytsearch",))
    match = next((cid for cid, ch in found.items() if name_matches_channel(name, ch)), None)
    if not match:
        return "none", None
    ch = yt.channel_videos(ctx, match, now)
    url = yt.CHANNEL.format(match)
    dated = [v for v in (ch or {}).get("videos", []) if v["age_days"] is not None]
    if dated and dated[0]["age_days"] <= 90:
        return "active", url
    return "inactive", url


def run(ctx, recipes: list[dict]) -> list[Lead]:
    recipe = recipes[0]
    rules = recipe.get("hit_when", {})
    need = rules.get("native_videos_in_30_days_at_least", 2)
    queries = ctx.inputs.get("queries") or []
    if not queries:
        ctx.note("VE-4 skipped: there are no niche keywords for the LinkedIn search. Add them with /triggerleads:setup.")
        return []
    now = time.time()
    pages = int(ctx.inputs.get("linkedin_pages", 1))
    max_people = int(ctx.inputs.get("max_people", 15))

    posts: list[dict] = []
    for q in queries:
        for page in range(1, pages + 1):
            res = treg.call(ctx, SEARCH, {"search": q, "contentType": "videos", "postedLimit": "month",
                                          "sortBy": "date", "authorKeywords": "founder", "page": page},
                            trigger="VE-4")
            rows = treg.find_list(res, ("elements",))
            posts += rows
            if len(rows) < 50:
                break
    people = group_by_author(posts, now)
    ctx.stats_add("VE-4 video posts found", len(posts))
    ctx.stats_add("VE-4 people posting videos", len(people))

    leads: list[Lead] = []
    confirms = 0
    for key, rec in people.items():
        a = rec["author"]
        ok, why = is_candidate(a)
        if not ok:
            ctx.stats_add(f"VE-4 dropped: {why}")
            continue
        status, channel = youtube_status(ctx, a.get("name") or "", now)
        if status == "active":
            ctx.stats_add("VE-4 dropped: already has an active YouTube channel")
            continue
        videos = sorted(rec["posts"].values(), key=lambda v: -v["ts"])
        if len(videos) < need:  # confirm with a search limited to this person
            if confirms >= max_people:
                ctx.stats_add("VE-4 not confirmed: per-run people cap reached")
                continue
            confirms += 1
            res = treg.call(ctx, SEARCH, {"profileId": a.get("id"), "contentType": "videos", "postedLimit": "month",
                                          "sortBy": "date"}, step="confirm", trigger="VE-4")
            mine = group_by_author(treg.find_list(res, ("elements",)), now).get(key)
            if mine:
                rec["posts"].update(mine["posts"])
            videos = sorted(rec["posts"].values(), key=lambda v: -v["ts"])
            if len(videos) < need:
                ctx.stats_add("VE-4 dropped: fewer than 2 videos in 30 days")
                continue
        site = company_site(a.get("website"))
        yt_note = "no YouTube channel found" if status == "none" else "YouTube channel inactive 90+ days"
        leads.append(Lead(
            recipe=recipe["key"], trigger_id="VE-4", entity=f"linkedin:{key}", name=a.get("name") or key,
            summary=f"Posted {len(videos)} videos on LinkedIn in 30 days; {yt_note}",
            proof_url=videos[0]["url"] or a.get("linkedinUrl") or "",
            when=datetime.fromtimestamp(videos[0]["ts"], timezone.utc).date().isoformat(),
            website=site, website_source="their LinkedIn profile" if site else None,
            facts={"headline": a.get("info"), "linkedin": a.get("linkedinUrl"), "videos_30d": len(videos),
                   "video_posts": [v["url"] for v in videos[:3]], "youtube": status, "youtube_channel": channel},
            needs_judge=True, judge_note="; ".join(recipe.get("judge_rules", [])),
        ))
    return leads

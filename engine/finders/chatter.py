"""Public asks on X and Reddit (Treg, paid): TH-4 thumbnail feedback, CE-5 first customers.

Word rules drop the obvious noise (designers and agencies selling the same thing, off-topic posts).
Everything left is marked for Claude to judge.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from .. import treg
from ..lead import Lead
from ..web import LINK_HUB, is_social, site_of

X = "anyapi.x.search.posts"
REDDIT = "scrapecreators.reddit.search.posts"

RULES = {
    "TH-4": {
        "about": re.compile(r"thumbnail", re.I),
        "seller": re.compile(r"designer|thumbnail artist|\bdm me\b|dm for|commission|my clients?\b|portfolio|hire me|"
                             r"i design|i make thumbnails|order now|fiverr|for hire|open for work|slots? open", re.I),
    },
    "CE-5": {
        "about": re.compile(r"first\s+(\d+\s+)?(paying\s+)?(customers?|clients?|users?|sales?|leads?)", re.I),
        "seller": re.compile(r"\bi help\b|\bwe help\b|dm me|our agency|book a call|lead gen(eration)? (agency|service)|"
                             r"appointment setting|i will get you|guaranteed (leads|meetings)|outreach service", re.I),
    },
}
YOUTUBE_LINK = re.compile(r"https?://(?:www\.)?(?:youtube\.com/(?:@[\w.-]+|channel/[\w-]+|c/[\w.-]+)|youtu\.be/[\w-]+)")
URL = re.compile(r"https?://[^\s)\]>\"']+")


def to_ts(v) -> float | None:
    """Pure: epoch seconds from seconds, milliseconds or an ISO / Twitter-style date string."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)) or (isinstance(v, str) and v.replace(".", "", 1).isdigit()):
        f = float(v)
        return f / 1000 if f > 1e11 else f
    for parse in (lambda s: datetime.fromisoformat(s.replace("Z", "+00:00")),
                  lambda s: datetime.strptime(s, "%a %b %d %H:%M:%S %z %Y")):
        try:
            d = parse(str(v))
            return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
        except ValueError:
            continue
    return None


def plan(ctx, recipes: list[dict]) -> list[dict]:
    items = []
    for r in recipes:
        n = len(r.get("hit_when", {}).get("searches", []))
        items += [{"tool": "treg", "endpoint": X, "units": n}, {"tool": "treg", "endpoint": REDDIT, "units": n}]
    return items


def search_x(ctx, query: str, since: date, rid: str) -> list[dict]:
    res = treg.call(ctx, X, {"query": f"{query} since:{since.isoformat()} -filter:retweets", "queryType": "Latest",
                             "limit": 20}, method="POST", trigger=rid)
    out = []
    for t in treg.find_list(res, ("items", "tweets")):
        if t.get("isReply"):
            continue  # the ask itself, not replies to it
        out.append({"platform": "x", "id": str(t.get("id")), "author": t.get("authorUsername") or "",
                    "author_name": t.get("authorName") or "", "text": t.get("text") or "",
                    "url": t.get("url") or f"https://x.com/i/web/status/{t.get('id')}",
                    "ts": to_ts(t.get("createdUtc") or t.get("createdAt")), "where": "X", "links": []})
    return out


def search_reddit(ctx, query: str, days: int, rid: str) -> list[dict]:
    res = treg.call(ctx, REDDIT, {"query": query.strip('"'), "sort": "relevance",
                                  "timeframe": "week" if days <= 7 else "month", "trim": True}, trigger=rid)
    out = []
    for p in treg.find_list(res, ("posts",)):
        url = p.get("url") or ""
        permalink = "https://www.reddit.com" + p["permalink"] if p.get("permalink") else url
        links = [url] if url and "reddit.com" not in url else []
        out.append({"platform": "reddit", "id": str(p.get("id")), "author": p.get("author") or "",
                    "author_name": f"u/{p.get('author')}", "text": f"{p.get('title') or ''}\n{p.get('selftext') or ''}",
                    "url": permalink, "ts": to_ts(p.get("created_utc")), "where": f"r/{p.get('subreddit')}", "links": links})
    return out


def keep(rid: str, post: dict, since_ts: float) -> tuple[bool, str]:
    """Pure: on-topic, recent, and not someone selling the same service."""
    r = RULES[rid]
    if not post.get("ts") or post["ts"] < since_ts:
        return False, "too old"
    if not r["about"].search(post["text"]):
        return False, "off topic"
    if r["seller"].search(f"{post['author']} {post['author_name']} {post['text']}"):
        return False, "selling the same service"
    if post["author"] in ("", "[deleted]", "AutoModerator"):
        return False, "no author"
    return True, ""


def website_in(post: dict) -> str | None:
    """Pure: the one non-social website the post itself links to, if exactly one."""
    urls = [u.rstrip(".,;:!?") for u in URL.findall(post["text"])] + post.get("links", [])
    sites = {site_of(u) for u in urls}
    sites = {s for s in sites if s and not is_social(s) and "reddit" not in s and "x.com" not in s
             and "imgur" not in s and "redd.it" not in s and not LINK_HUB.search(s)}  # link pages, stores
    return sites.pop() if len(sites) == 1 else None


def run(ctx, recipes: list[dict]) -> list[Lead]:
    leads: list[Lead] = []
    for recipe in recipes:
        rid, rules = recipe["id"], recipe.get("hit_when", {})
        days = rules.get("posted_within_days", 14)
        since = date.today() - timedelta(days=days)
        since_ts = datetime.combine(since, datetime.min.time(), timezone.utc).timestamp()
        posts: list[dict] = []
        for q in rules.get("searches", []):
            for fn, arg in ((search_x, since), (search_reddit, days)):
                try:
                    posts += fn(ctx, q, arg, rid)
                except treg.TregError as e:
                    ctx.log(f"  {rid} search failed: {e}")
                    if e.status == 402:
                        ctx.note("The Treg balance is too low. The X and Reddit searches stopped.")
                        return leads
        ctx.stats_add(f"{rid} posts found", len(posts))
        seen = set()
        for p in sorted(posts, key=lambda p: -(p["ts"] or 0)):
            ok, why = keep(rid, p, since_ts)
            if not ok:
                ctx.stats_add(f"{rid} dropped: {why}")
                continue
            ent = f"{p['platform']}:{p['author'].lower()}"
            if ent in seen:
                continue
            seen.add(ent)
            facts = {"platform": p["where"], "text": p["text"][:400], "author": p["author"]}
            site = None
            if rid == "TH-4":
                ch = YOUTUBE_LINK.search(p["text"])
                facts["channel_url"] = ch.group(0).rstrip(".") if ch else None
            else:
                site = website_in(p)
            leads.append(Lead(
                recipe=recipe["key"], trigger_id=rid, entity=ent, name=p["author_name"] or p["author"],
                summary=f"Asked on {p['where']}: “{re.sub(r'\s+', ' ', p['text'])[:140]}”",
                proof_url=p["url"], when=datetime.fromtimestamp(p["ts"], timezone.utc).date().isoformat(),
                website=site, website_source="linked in their post" if site else None, facts=facts,
                needs_judge=True, judge_note="; ".join(recipe.get("judge_rules", [])),
            ))
    return leads

"""CE-4 Product Hunt launches (free RSS feeds).

The website comes from Product Hunt itself: each launch has a 'Link' (/r/p/<post id>) that
redirects to the product's site. If that fails, the launch has no website and is dropped.
"""
from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from ..lead import Lead
from ..web import LINK_HUB, fetch, host, is_social, redirect_target, site_of

FEED = "https://www.producthunt.com/feed?category={}"
ATOM = "{http://www.w3.org/2005/Atom}"
BIG = re.compile(r"\b(google|microsoft|jetbrains|qwen|alibaba|openai|anthropic|meta|amazon|apple|adobe|notion|"
                 r"canva|figma|github|atlassian|salesforce|hubspot|shopify|stripe|vercel|cloudflare)\b", re.I)


def parse_feed(xml_text: str) -> list[dict]:
    """Pure: entries from one Product Hunt Atom feed."""
    root = ET.fromstring(xml_text)
    out = []
    for e in root.iter(f"{ATOM}entry"):
        link = next((l.get("href") for l in e.iter(f"{ATOM}link") if l.get("rel") == "alternate"), None)
        content = html.unescape(e.findtext(f"{ATOM}content") or "")
        tagline = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", content.split("Discussion")[0])).strip(" |")
        post = re.search(r"Post/(\d+)", e.findtext(f"{ATOM}id") or "")
        out.append({"name": (e.findtext(f"{ATOM}title") or "").strip(), "url": link, "tagline": tagline,
                    "post_id": post.group(1) if post else None,
                    "published": (e.findtext(f"{ATOM}published") or "")[:10],
                    "maker": (e.findtext(f"{ATOM}author/{ATOM}name") or "").strip()})
    return out


def run(ctx, recipes: list[dict]) -> list[Lead]:
    recipe = recipes[0]
    rules = recipe["hit_when"]
    cutoff = (date.today() - timedelta(days=rules.get("launched_within_days", 30))).isoformat()
    launches: dict[str, dict] = {}
    for cat in rules["feeds"]:
        ctx.meter.count_free("producthunt-rss", cat)
        try:
            page = fetch(FEED.format(cat), timeout=20)
        except Exception as e:
            ctx.log(f"  Product Hunt feed '{cat}' failed: {str(e)[:100]}")
            continue
        if f"category={cat}" not in page.text[:2000]:
            ctx.log(f"  Product Hunt feed '{cat}' returned a different category; skipped")
            continue
        for item in parse_feed(page.text):
            if item["url"] and item["published"] >= cutoff:
                launches.setdefault(item["url"], {**item, "feeds": []})["feeds"].append(cat)
    ctx.stats_add("CE-4 launches in window", len(launches))
    items = []
    for it in launches.values():
        if BIG.search(it["name"]) or BIG.search(it["tagline"]):
            ctx.stats_add("CE-4 dropped: big company")
        else:
            items.append(it)
    with ThreadPoolExecutor(4) as pool:
        sites = list(pool.map(lambda it: _website(ctx, it), items))
    leads = []
    for it, site in zip(items, sites):
        leads.append(Lead(
            recipe=recipe["key"], trigger_id="CE-4",
            entity=f"domain:{site}" if site else f"producthunt:{it['url'].rsplit('/', 1)[-1]}",
            name=it["name"], summary=f"Launched on Product Hunt: {it['tagline'][:120]}",
            proof_url=it["url"], when=it["published"],
            website=site, website_source="Product Hunt launch link" if site else None,
            facts={"tagline": it["tagline"], "maker": it["maker"], "feeds": it["feeds"]},
            needs_judge=True, judge_note="; ".join(recipe.get("judge_rules", [])),
        ))
    ctx.stats_add("CE-4 website from launch link", sum(1 for s in sites if s))
    return leads


def _website(ctx, it: dict) -> str | None:
    """Follow Product Hunt's own 'Link' for the launch to the product's site."""
    if not it.get("post_id"):
        return None
    ctx.meter.count_free("producthunt-rss", "launch-link")
    target = redirect_target(f"https://www.producthunt.com/r/p/{it['post_id']}")
    if not target:
        return None
    h = host(target)
    if not h or "producthunt.com" in h or is_social(h) or LINK_HUB.search(h):
        return None  # app stores, GitHub, X, link-in-bio pages, Notion etc. are not a company website
    return site_of(h)

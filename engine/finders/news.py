"""News triggers (free, Google News RSS): WD-3 funded but on Wix/Squarespace, WD-4 rebrand.

Accuracy rule: the company's website is taken only from the news article itself (a link in it,
or the article being on the company's own site). It is never guessed from the name. A lead
whose article names no website is dropped ('Website not found').
"""
from __future__ import annotations

import email.utils
import html
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import timezone

from ..lead import Lead
from ..web import base_domain, fetch, host, is_social, links_in, name_matches_domain
from .websites import check_sites

GN_HEADERS = {"Cookie": "CONSENT=YES+cb; SOCS=CAI"}
QUERIES = {
    "WD-3": ['"raises" "Series A" when:{d}d', '"Series A" funding startup when:{d}d', '"raises" "Series B" when:{d}d'],
    "WD-4": ['"rebrands as" when:{d}d', '"unveils new name" when:{d}d', '"new brand identity" when:{d}d',
             '"new logo" company when:{d}d'],
}
NAME_FUNDED = re.compile(r"^([A-Z0-9][\w&.'-]*(?:\s+[A-Z0-9][\w&.'-]*){0,3})\s+(?i:raises|secures|lands|closes|nabs|bags)\b")
NAME_REBRAND = re.compile(r"^([A-Z0-9][\w&.'-]*(?:\s+[A-Z0-9][\w&.'-]*){0,4})\s+(?i:rebrands|unveils|announces|launches|"
                          r"reveals|introduces)\b")
NOISE = re.compile(r"\b(nasdaq|nyse|bank|university|city of|county|government|ministry|council|team|club|fc|league)\b", re.I)


def search(ctx, query: str) -> list[dict]:
    ctx.meter.count_free("google-news-rss", "search")
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"})
    root = ET.fromstring(fetch(url, timeout=20).text)
    out = []
    for it in root.iter("item"):
        title = html.unescape(it.findtext("title") or "")
        src = it.findtext("source") or ""
        pub = it.findtext("pubDate")
        dt = email.utils.parsedate_to_datetime(pub) if pub else None
        headline = re.sub(r"\s+-\s+" + re.escape(src) + r"$", "", title) if src else title
        out.append({"headline": headline, "source": src, "link": it.findtext("link") or "",
                    "date": dt.astimezone(timezone.utc).date().isoformat() if dt else None})
    return out


def article_url(ctx, gn_link: str) -> str | None:
    """Google News hides the article behind its own link; ask Google for the real URL."""
    m = re.search(r"/articles/([^?]+)", gn_link)
    if not m:
        return None
    aid = m.group(1)
    ctx.meter.count_free("google-news-rss", "decode")
    try:
        page = fetch(f"https://news.google.com/articles/{aid}", headers=GN_HEADERS, timeout=20).text
        sg = re.search(r'data-n-a-sg="([^"]+)"', page).group(1)
        ts = re.search(r'data-n-a-ts="([^"]+)"', page).group(1)
        inner = ('["garturlreq",[["X","X",["X","X"],null,null,1,1,"US:en",null,1,null,null,null,null,null,0,1],'
                 '"X","X",1,[1,1,1],1,1,null,0,0,null,0],"%s",%s,"%s"]' % (aid, ts, sg))
        body = urllib.parse.urlencode({"f.req": json.dumps([[["Fbv4je", inner, None, "generic"]]])}).encode()
        resp = fetch("https://news.google.com/_/DotsSplashUi/data/batchexecute", data=body, timeout=20,
                     headers={**GN_HEADERS, "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"}).text
        payload = json.loads(resp.split("\n\n", 1)[1])
        return json.loads(payload[0][2])[1]
    except Exception:
        return None


def website_from_article(company: str, url: str, page_html: str) -> str | None:
    """Pure: the company's site as named by the article, or None."""
    own = base_domain(host(url))
    if name_matches_domain(company, own):
        return own  # the article is on the company's own site (press release)
    found = []
    for link in links_in(page_html):
        h = base_domain(host(link))
        if h and h != own and not is_social(h) and name_matches_domain(company, h) and h not in found:
            found.append(h)
    return found[0] if len(found) == 1 else None  # two different matches = ambiguous, don't pick


def _collect(ctx, rid: str, days: int) -> list[dict]:
    items, seen = [], set()
    for q in QUERIES[rid]:
        try:
            rows = search(ctx, q.format(d=days))
        except Exception as e:
            ctx.log(f"  news search failed: {str(e)[:120]}")
            continue
        for r in rows:
            k = r["headline"].lower()[:80]
            if k not in seen:
                seen.add(k)
                items.append(r)
    return items


def _resolve(ctx, item: dict) -> dict:
    url = article_url(ctx, item["link"])
    item["article_url"] = url
    item["website"] = None
    if url:
        try:
            page = fetch(url, timeout=15)
            item["article_url"] = page.url
            item["website"] = website_from_article(item["company"], page.url, page.text)
        except Exception:
            pass
    return item


def run(ctx, recipes: list[dict]) -> list[Lead]:
    leads: list[Lead] = []
    for recipe in recipes:
        rid = recipe["id"]
        days = recipe.get("fresh_within_days") or (30 if rid == "WD-3" else 60)
        rx = NAME_FUNDED if rid == "WD-3" else NAME_REBRAND
        items = []
        for it in _collect(ctx, rid, days):
            m = rx.match(it["headline"])
            if m and not NOISE.search(it["headline"]):
                items.append({**it, "company": m.group(1).strip()})
        # one row per company: keep its newest headline
        by_company: dict[str, dict] = {}
        for it in sorted(items, key=lambda x: x["date"] or "", reverse=True):
            by_company.setdefault(it["company"].lower(), it)
        items = list(by_company.values())[: int(ctx.inputs.get("max_news", 120))]
        ctx.log(f"{rid}: {len(items)} companies in the news; finding their websites in the articles")
        with ThreadPoolExecutor(6) as pool:
            items = list(pool.map(lambda it: _resolve(ctx, it), items))
        ctx.stats_add(f"{rid} companies in the news", len(items))
        ctx.stats_add(f"{rid} website named in the article", sum(1 for it in items if it["website"]))

        if rid == "WD-3":
            with_site = [it for it in items if it["website"]]
            facts = {f["domain"]: f for f in check_sites(ctx, [it["website"] for it in with_site])}
            for it in with_site:
                f = facts.get(it["website"], {})
                builders = [t for t in f.get("tech", []) if t in recipe["hit_when"]["site_built_on"]]
                if builders:
                    leads.append(_lead(recipe, it, f"Raised money but the site runs on {builders[0].title()}",
                                       {"site_builder": builders[0], "tech": f["tech"]}))
            ctx.stats_add("WD-3 on Wix or Squarespace", sum(1 for l in leads if l.trigger_id == "WD-3"))
            # Funded companies without a confirmed site can't be checked; they are counted, not delivered.
            ctx.stats_add("WD-3 not checked: website not named in article", len(items) - len(with_site))
        else:  # WD-4
            for it in items:
                leads.append(_lead(recipe, it, "Announced a new name or new look", {}))
    return leads


def _lead(recipe: dict, it: dict, summary: str, facts: dict) -> Lead:
    return Lead(
        recipe=recipe["key"], trigger_id=recipe["id"],
        entity=f"domain:{it['website']}" if it["website"] else f"company:{it['company'].lower()}",
        name=it["company"], summary=f"{summary}: “{it['headline'][:140]}”",
        proof_url=it.get("article_url") or it["link"], when=it["date"],
        website=it["website"], website_source="named in the news article" if it["website"] else None,
        facts={"headline": it["headline"], "news_source": it["source"], **facts},
        needs_judge=True, judge_note="; ".join(recipe.get("judge_rules", [])),
    )

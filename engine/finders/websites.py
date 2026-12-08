"""Website checks (free): read a homepage once for WD-1 old footer, WD-2 no viewport, WD-3 site builder,
WD-5 coming-soon; plus Google PageSpeed (free key) for WD-2's speed score.
"""
from __future__ import annotations

import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from ..lead import Lead
from ..keys import get_key
from ..web import fetch_site, get_json, host, visible_text

COPYRIGHT = re.compile(r"(?:©|&copy;|&#169;|&#xa9;|copyright)\s*(?:\(c\)\s*)?(?:(?:19|20)\d{2}\s*(?:-|–|—|&ndash;|to)\s*)?"
                       r"((?:19|20)\d{2})", re.I)
JS_YEAR = re.compile(r"getFullYear\s*\(\s*\)", re.I)
VIEWPORT = re.compile(r"<meta[^>]+name=[\"']?viewport", re.I)
TECH = {
    "wix": re.compile(r"static\.wixstatic\.com|wix\.com website builder|x-wix-", re.I),
    "squarespace": re.compile(r"static1\.squarespace\.com|squarespace-cdn|<!-- this is squarespace", re.I),
    "wordpress": re.compile(r"/wp-content/|/wp-includes/", re.I),
    "shopify": re.compile(r"cdn\.shopify\.com", re.I),
    "webflow": re.compile(r"webflow\.(?:com|io)|data-wf-page", re.I),
    "framer": re.compile(r"framerusercontent\.com|framer\.(?:com|app)/", re.I),
    "godaddy": re.compile(r"img1\.wsimg\.com|godaddy website builder", re.I),
    "weebly": re.compile(r"weebly\.com", re.I),
}
PLACEHOLDER = re.compile(r"parking-page|domain-parking|parkingcrew|sedoparking|bodis\.com|img1\.wsimg\.com/parking|"
                         r"afternic|this domain is registered at", re.I)
PARKED = re.compile(r"domain (?:is )?for sale|buy this domain|parked free|this domain may be for sale|sedo|hugedomains|"
                    r"dan\.com", re.I)


def site_facts(domain: str, page_html: str, headers: str, final_url: str, soon_words: list[str] | None = None,
               this_year: int | None = None) -> dict:
    """Pure: everything the website triggers need from one homepage."""
    this_year = this_year or date.today().year
    text = visible_text(page_html)
    years = [int(y) for y in COPYRIGHT.findall(page_html) if 1995 <= int(y) <= this_year + 1]
    soon_rx = re.compile("|".join(re.escape(w) for w in (soon_words or [])), re.I) if soon_words else None
    return {
        "domain": domain, "final_url": final_url, "words": len(text.split()),
        "copyright_year": max(years) if years else None,
        "js_year": bool(JS_YEAR.search(page_html)),
        "viewport": bool(VIEWPORT.search(page_html)),
        "tech": [t for t, rx in TECH.items() if rx.search(page_html) or rx.search(headers)],
        "parked": bool(PARKED.search(text[:3000])),
        "placeholder": bool(PLACEHOLDER.search(page_html)),
        "soon_words": sorted({m.lower() for m in soon_rx.findall(text)}) if soon_rx else [],
        "moved_to": host(final_url) if host(final_url) != host(domain) else None,
    }


def check_site(ctx, domain: str, soon_words: list[str] | None = None, timeout: float = 12) -> dict:
    ctx.meter.count_free("site-check", "homepage")
    try:
        page = fetch_site(domain, timeout=timeout)
    except Exception as e:
        return {"domain": domain, "error": str(e)[:120]}
    return site_facts(domain, page.text, page.headers, page.url, soon_words)


def check_sites(ctx, domains: list[str], soon_words: list[str] | None = None, workers: int = 16,
                timeout: float = 12) -> list[dict]:
    out = []
    with ThreadPoolExecutor(workers) as pool:
        for i, f in enumerate(pool.map(lambda d: check_site(ctx, d, soon_words, timeout), domains), 1):
            out.append(f)
            if len(domains) >= 500 and i % 250 == 0:
                ctx.log(f"  {i}/{len(domains)} sites checked")
    return out


# ---- PageSpeed ----------------------------------------------------------------------
def pagespeed_key() -> str | None:
    """The user's own free Google key: env PAGESPEED_KEY, else keys.env in the data folder. Never printed."""
    return get_key("PAGESPEED_KEY")


def pagespeed(ctx, url: str, key: str) -> dict:
    ctx.meter.count_free("pagespeed", "runPagespeed")
    api = ("https://www.googleapis.com/pagespeedonline/v5/runPagespeed?strategy=mobile&category=performance&url="
           + urllib.parse.quote(url, safe="") + f"&key={key}")
    t0 = time.time()
    try:
        d = get_json(api, timeout=90)
        score = d["lighthouseResult"]["categories"]["performance"]["score"]
        return {"url": url, "score": round(score * 100) if score is not None else None, "seconds": round(time.time() - t0)}
    except Exception as e:
        msg = str(e).replace(key, "***")[:150]  # never leak the key into logs
        return {"url": url, "error": msg, "seconds": round(time.time() - t0)}


def report_url(url: str) -> str:
    return "https://pagespeed.web.dev/analysis?form_factor=mobile&url=" + urllib.parse.quote(url, safe="")


# ---- run (WD-1, WD-2 on the user's list of business websites) ------------------------
def read_site_list(path: str) -> list[str]:
    out = []
    for line in Path(path).expanduser().read_text(encoding="utf-8").splitlines():
        line = line.strip().split(",")[0].strip()
        if line and not line.startswith("#"):
            h = host(line)
            if "." in h:
                out.append(h)
    return sorted(set(out))


def run(ctx, recipes: list[dict]) -> list[Lead]:
    by_id = {r["id"]: r for r in recipes}
    sites_path = ctx.inputs.get("sites")
    if not sites_path:
        ctx.note("Website checks skipped: they need a list of business websites. Add one with /triggerleads:setup.")
        return []
    domains = read_site_list(sites_path)[: int(ctx.inputs.get("max_sites", 500))]
    ctx.log(f"Websites: checking {len(domains)} homepages")
    facts = check_sites(ctx, domains)
    live = [f for f in facts if "error" not in f and not f["parked"]]
    ctx.stats_add("websites checked", len(facts))
    ctx.stats_add("websites unreachable", len(facts) - len([f for f in facts if "error" not in f]))
    leads: list[Lead] = []
    today = date.today().isoformat()

    if "WD-1" in by_id:
        r = by_id["WD-1"]
        oldest_ok = date.today().year - 2
        for f in live:
            y = f["copyright_year"]
            if y and y <= oldest_ok and not f["js_year"]:
                leads.append(Lead(recipe=r["key"], trigger_id="WD-1", entity=f"domain:{host(f['final_url'])}",
                                  name=host(f["final_url"]), summary=f"Footer still says © {y}",
                                  proof_url=f["final_url"], when=today, website=host(f["final_url"]),
                                  website_source="your list", facts={"copyright_year": y, "tech": f["tech"]}))
        ctx.stats_add("WD-1 sites showing a year", sum(1 for f in live if f["copyright_year"]))

    if "WD-2" in by_id:
        r = by_id["WD-2"]
        threshold = r["hit_when"]["mobile_pagespeed_below"]
        no_vp = {f["domain"] for f in live if not f["viewport"] and f["words"] > 30}
        for f in live:
            if f["domain"] in no_vp:
                leads.append(Lead(recipe=r["key"], trigger_id="WD-2", entity=f"domain:{host(f['final_url'])}",
                                  name=host(f["final_url"]), summary="Not set up for phones (no mobile viewport)",
                                  proof_url=f["final_url"], when=today, website=host(f["final_url"]),
                                  website_source="your list", facts={"viewport": False, "tech": f["tech"]}))
        key = pagespeed_key()
        if not key:
            ctx.note("PageSpeed scores skipped: add your free Google PageSpeed key with /triggerleads:setup. The phone layout check ran.")
        else:
            targets = [f for f in live if f["domain"] not in no_vp and f["words"] > 30]
            ctx.log(f"PageSpeed: testing {len(targets)} sites (10-50 s each, 4 at a time)")
            with ThreadPoolExecutor(4) as pool:
                scores = list(pool.map(lambda f: pagespeed(ctx, f["final_url"], key), targets))
            scored = [s for s in scores if s.get("score") is not None]
            ctx.stats_add("WD-2 PageSpeed scored", len(scored))
            ctx.stats_add("WD-2 PageSpeed failed", len(scores) - len(scored))
            for f, s in zip(targets, scores):
                if s.get("score") is not None and s["score"] < threshold:
                    leads.append(Lead(recipe=r["key"], trigger_id="WD-2", entity=f"domain:{host(f['final_url'])}",
                                      name=host(f["final_url"]),
                                      summary=f"Scores {s['score']}/100 on Google's phone speed test",
                                      proof_url=report_url(f["final_url"]), when=today, website=host(f["final_url"]),
                                      website_source="your list", facts={"pagespeed_mobile": s["score"], "tech": f["tech"]}))
    return leads

"""New-domain triggers (free): CE-3 lookalike sending domains, WD-5 coming-soon pages.

Source: whoisds.com's free daily list of newly registered domains (cached per day).
Mail records come from Cloudflare's free DNS-over-HTTPS, so no 'dig' is needed.
"""
from __future__ import annotations

import base64
import io
import random
import re
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from ..lead import Lead
from ..paths import data_dir
from ..web import UA, get_json, site_of
from .websites import check_sites

NRD_URL = "https://www.whoisds.com//whois-database/newly-registered-domains/{}/nrd"
BIG_MAIL = re.compile(r"google|googlemail|outlook|protection\.outlook|zoho|mailgun|sendgrid|amazonses|mimecast", re.I)
SKIP_BRAND = re.compile(r"^(the|my|your|best|top|free|cheap|online|shop|store|buy|bet|casino|crypto|porn|sex)", re.I)


# ---- sources -------------------------------------------------------------------------
def new_domains(ctx, day: date) -> list[str]:
    """Domains registered on `day` (cached in the data folder)."""
    cache = data_dir() / "cache" / "nrd" / f"{day.isoformat()}.txt"
    if cache.exists():
        return cache.read_text(encoding="utf-8").split()
    ctx.meter.count_free("whoisds", "new-domains-daily")
    name = base64.b64encode(f"{day.isoformat()}.zip".encode()).decode()
    req = urllib.request.Request(NRD_URL.format(name), headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        blob = r.read()
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        text = z.read(z.namelist()[0]).decode("utf-8", "ignore")
    domains = sorted({l.strip().lower() for l in text.splitlines() if l.strip()})
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text("\n".join(domains), encoding="utf-8")
    return domains


def dns(ctx, name: str, rtype: str) -> list[str]:
    ctx.meter.count_free("dns", rtype)
    try:
        d = get_json(f"https://cloudflare-dns.com/dns-query?name={name}&type={rtype}", timeout=8,
                     headers={"Accept": "application/dns-json"})
    except Exception:
        return []
    want = {"MX": 15, "TXT": 16}[rtype]
    return [a["data"].strip('"') for a in d.get("Answer", []) if a.get("type") == want]


# ---- CE-3 -------------------------------------------------------------------------------
def lookalike_candidates(domains: list[str], prefixes: list[str], suffixes: list[str]) -> list[dict]:
    """Pure: get{brand}.com, {brand}hq.io ... -> candidates with the brand they imitate."""
    pre = re.compile(rf"^({'|'.join(map(re.escape, prefixes))})([a-z0-9-]{{4,}})\.(com|io|co)$")
    suf = re.compile(rf"^([a-z0-9-]{{4,}})({'|'.join(map(re.escape, suffixes))})\.(com|io|co)$")
    out = []
    for d in domains:
        if m := pre.match(d):
            out.append({"domain": d, "brand": m.group(2), "pattern": m.group(1) + "{brand}"})
        elif m := suf.match(d):
            out.append({"domain": d, "brand": m.group(1), "pattern": "{brand}" + m.group(2)})
    return [c for c in out if not SKIP_BRAND.match(c["brand"]) and "--" not in c["brand"]
            and not c["brand"].startswith("-") and not c["brand"].endswith("-")]


def check_lookalike(ctx, c: dict) -> dict:
    new_mx = dns(ctx, c["domain"], "MX")
    c["new_mx"] = new_mx[:2]
    if not new_mx:
        c["result"] = "no mail on new domain"
        return c
    c["brand_domain"] = f"{c['brand']}.com"
    brand_mx = dns(ctx, c["brand_domain"], "MX")
    c["brand_mx"] = brand_mx[:2]
    if not brand_mx:
        c["result"] = "brand domain has no mail"
        return c
    c["new_spf"] = any("v=spf1" in t for t in dns(ctx, c["domain"], "TXT"))
    big_new, big_brand = bool(BIG_MAIL.search(" ".join(new_mx))), bool(BIG_MAIL.search(" ".join(brand_mx)))
    c["result"] = "hit" if big_new and big_brand else "odd mail setup"
    return c


def run_lookalikes(ctx, recipe: dict, days: dict[date, list[str]]) -> list[Lead]:
    rules = recipe["hit_when"]
    cands = []
    for day, domains in days.items():
        for c in lookalike_candidates(domains, rules["prefixes"], rules["suffixes"]):
            c["registered"] = day.isoformat()
            cands.append(c)
    ctx.log(f"CE-3: {len(cands)} lookalike candidates; checking mail records")
    with ThreadPoolExecutor(24) as pool:
        checked = list(pool.map(lambda c: check_lookalike(ctx, c), cands))
    for c in checked:
        ctx.stats_add(f"CE-3 {c['result']}")
    hits = [c for c in checked if c["result"] == "hit"]

    # Does each new domain belong to the brand? A sending domain usually redirects to the main site
    # (proof of the same owner) or shows nothing. One with its own real website is a different business.
    pages = {f["domain"]: f for f in check_sites(ctx, [c["domain"] for c in hits], workers=24, timeout=8)}
    for c in hits:
        c["owner"] = sending_domain_owner(c["brand_domain"], pages.get(c["domain"], {}))
        ctx.stats_add(f"CE-3 new domain: {c['owner']}")
    hits = [c for c in hits if c["owner"] in ("redirects to brand", "no site")]

    by_brand: dict[str, list[dict]] = {}
    for c in hits:
        by_brand.setdefault(c["brand_domain"], []).append(c)
    # The brand's own site must be live and not parked, otherwise the brand guess is probably wrong.
    sites = {f["domain"]: f for f in check_sites(ctx, list(by_brand))}
    leads = []
    strong_at = rules.get("strong_if_lookalikes_at_least", 2)
    for brand, group in by_brand.items():
        f = sites.get(brand, {})
        if "error" in f or f.get("parked") or f.get("words", 0) < 30:
            ctx.stats_add("CE-3 dropped: brand site not live")
            continue
        names = sorted(c["domain"] for c in group)
        proven = [c["domain"] for c in group if c["owner"] == "redirects to brand"]
        strong = len(names) >= strong_at
        lead = Lead(
            recipe=recipe["key"], trigger_id="CE-3", entity=f"domain:{brand}", name=brand,
            summary=f"Registered {len(names)} new sending domain{'s' if len(names) > 1 else ''} with mail set up: "
                    + ", ".join(names[:4]) + (" (redirects to their site)" if proven else ""),
            proof_url=f"https://{proven[0] if proven else names[0]}", when=min(c["registered"] for c in group),
            website=brand, website_source="brand of the new domains (mail and site checked)",
            facts={"lookalikes": names, "count": len(names), "strong": strong, "same_owner_proven": proven,
                   "spf": any(c.get("new_spf") for c in group), "new_mx": group[0]["new_mx"]},
            needs_judge=True, judge_note="; ".join(recipe.get("judge_rules", [])),
        )
        if not proven and not strong:
            lead.unproven = "owner not proven (1 domain, no redirect)"
        leads.append(lead)
    return leads


def sending_domain_owner(brand: str, page: dict) -> str:
    """Pure: what a new lookalike domain's homepage says about who owns it."""
    if not page or "error" in page:
        return "no site"
    moved = page.get("moved_to")
    if moved:
        return "redirects to brand" if site_of(moved) == site_of(brand) else "redirects elsewhere"
    if page.get("parked") or page.get("placeholder") or page.get("words", 0) < 30:
        return "no site"
    return "own website"


# ---- WD-5 -------------------------------------------------------------------------------
PLAUSIBLE = re.compile(r"^[a-z][a-z0-9-]{2,19}\.(com|io|co|ai|app)$")


def sample_for_pages(domains: list[str], n: int, seed: str) -> list[str]:
    """Pure: brand-like names only (short, few digits/hyphens), a stable random sample."""
    ok = [d for d in domains if PLAUSIBLE.match(d) and d.count("-") <= 1 and sum(ch.isdigit() for ch in d) <= 2]
    random.Random(seed).shuffle(ok)
    return ok[:n]


def run_coming_soon(ctx, recipe: dict, days: dict[date, list[str]]) -> list[Lead]:
    rules = recipe["hit_when"]
    n = int(ctx.inputs.get("max_new_sites", 1000))
    picked: list[tuple[str, str]] = []
    for day, domains in days.items():
        picked += [(d, day.isoformat()) for d in sample_for_pages(domains, n // len(days), day.isoformat())]
    ctx.log(f"WD-5: checking {len(picked)} new domains for coming-soon pages")
    facts = check_sites(ctx, [d for d, _ in picked], soon_words=rules["soon_words"], workers=32, timeout=8)
    reg = dict(picked)
    leads, placeholders = [], 0
    for f in facts:
        if "error" in f or f["parked"] or not f["soon_words"] or f["words"] >= rules["homepage_words_under"]:
            continue
        if f["placeholder"]:
            placeholders += 1  # domain bought, nothing built: too weak to deliver
            continue
        leads.append(Lead(
            recipe=recipe["key"], trigger_id="WD-5", entity=f"domain:{f['domain']}", name=f["domain"],
            summary=f"New site shows only a '{f['soon_words'][0]}' page ({f['words']} words)",
            proof_url=f["final_url"], when=reg.get(f["domain"]), website=f["domain"],
            website_source="the page itself", facts={"soon_words": f["soon_words"], "words": f["words"], "tech": f["tech"]},
            needs_judge=True, judge_note="; ".join(recipe.get("judge_rules", [])),
        ))
    ctx.stats_add("WD-5 pages checked", len(facts))
    ctx.stats_add("WD-5 registrar placeholders skipped", placeholders)
    return leads


def run(ctx, recipes: list[dict]) -> list[Lead]:
    n_days = int(ctx.inputs.get("domain_days", 1))
    days: dict[date, list[str]] = {}
    for i in range(1, n_days + 1):  # yesterday back; today's list isn't published yet
        day = date.today() - timedelta(days=i)
        try:
            days[day] = new_domains(ctx, day)
        except Exception as e:
            ctx.log(f"  new-domain list for {day} not available: {str(e)[:100]}")
    if not days:
        ctx.note("New-domain triggers skipped: the download of the daily list failed.")
        return []
    ctx.stats_add("new domains scanned", sum(len(v) for v in days.values()))
    leads = []
    for r in recipes:
        if r["id"] == "CE-3":
            leads += run_lookalikes(ctx, r, days)
        elif r["id"] == "WD-5":
            leads += run_coming_soon(ctx, r, days)
    return leads

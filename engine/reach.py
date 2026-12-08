"""Enrich: how to contact each qualified lead (after Claude's review, before the sheet).

Free, for every qualified row:
  - the website named by the trigger: homepage, /contact, /contact-us, /about -> public emails,
    contact page, LinkedIn / X links
  - YouTube channels: the channel and latest video descriptions -> emails and the channel's website
  - people found on LinkedIn, X or Reddit: their profile, for a DM

Paid, for every qualified row with a website (or a person the trigger names), each step only if
the one before didn't settle it:
  1. decision maker at the company's website (Treg getleadsio, 3 records at most, $0.000855 each)
  2. their work email (Treg routed finder, capped at $0.005, must be on the company's domain)
  3. verify it (Treg filtrat, $0.00018; catch-all answers are free)

Labels: Verified (a mailbox check passed), Risky (an email we couldn't fully check), Not found.
An email on another company's domain is never used; a personal mailbox is used only when the
lead published it themselves (their own site or channel).
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from . import treg
from .lead import Lead
from .web import LINK_HUB, base_domain, fetch, fetch_site, host, is_social, links_in, name_matches_domain, site_of

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
BAD_EMAIL = re.compile(r"\.(png|jpe?g|gif|webp|svg|css|js)$|sentry|wixpress|example\.|domain\.com|yourdomain|@2x|"
                       r"u003e|email\.com$|@sentry|cloudflare", re.I)
PERSONAL = {"gmail.com", "googlemail.com", "yahoo.com", "hotmail.com", "outlook.com", "live.com", "icloud.com",
            "me.com", "aol.com", "proton.me", "protonmail.com", "gmx.com", "gmx.de", "yandex.com", "mail.com",
            "zoho.com", "msn.com", "hotmail.co.uk", "yahoo.co.uk"}
GENERIC = re.compile(r"^(info|hello|hi|hey|contact|sales|team|office|admin|enquiries|inquiries|mail|"
                     r"general|business|partnerships?|collab|marketing|booking|bookings|founders?|growth)$", re.I)
# inboxes that answer customers or reporters, not a sales message: used only when nothing better exists
SUPPORT = re.compile(r"^(support|help|helpdesk|service|customerservice|customer-?care|care|press|media|pr|"
                     r"feedback|bugs?|success|onboarding|implementation\w*)$", re.I)
RANK = {"person": 0, "generic": 1, "personal": 2, "support": 3}
NEVER = re.compile(r"^(no-?reply|donotreply|privacy|legal|dpo|gdpr|abuse|postmaster|webmaster|careers|jobs|hr|"
                   r"billing|invoices?|accounts|unsubscribe|security)$", re.I)
CONTACT_PATHS = ("/contact", "/contact-us", "/about")
ABOUT_LINK = re.compile(r'"channelExternalLinkViewModel":\{"title":\{"content":"([^"]*)"\},"link":\{"content":"([^"]*)"')
SITE_LABEL = re.compile(r"\b(website|web site|site|blog|home ?page|official)\b", re.I)
INSTAGRAM = re.compile(r"https?://(?:www\.)?instagram\.com/(?!p/|reel/|explore/)[A-Za-z0-9_.]{1,30}")
LINKEDIN = re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/(?:company|in)/[\w%.-]+", re.I)
XLINK = re.compile(r"https?://(?:www\.)?(?:x|twitter)\.com/(?!intent|share|home|search|i/)[A-Za-z0-9_]{1,15}\b")

DECISION = "getleadsio.people.decision_makers"
FIND = "treg.people.email.find"
VERIFY = "filtrat.people.email.verify"
PEOPLE_PER_COMPANY = 3

# who to ask for, per offer (first match wins)
ROLE_ORDER = [
    re.compile(r"\b(co-?founder|founder|owner|ceo|chief executive|president|managing director|principal)\b", re.I),
    re.compile(r"\b(head|vp|vice president|director|chief)\b.*\b(growth|marketing|sales|revenue|brand|content|digital)\b", re.I),
    re.compile(r"\b(coo|cmo|cro|chief)\b", re.I),
]


# ---- pure helpers --------------------------------------------------------------------------
def emails_in(text: str) -> list[str]:
    out = []
    for e in EMAIL.findall((text or "").replace("mailto:", " ")):
        e = e.lower().rstrip(".")
        if not BAD_EMAIL.search(e) and e not in out:
            out.append(e)
    return out


def classify(email: str, domain: str | None, published_by_lead: bool) -> str | None:
    """Pure: 'person' / 'generic' / 'support' / 'personal' / None (don't use). Domain = the lead's website."""
    local, _, dom = email.partition("@")
    if NEVER.match(local):
        return None
    if dom in PERSONAL:
        return "personal" if published_by_lead else None
    if domain and base_domain(dom) != base_domain(domain):
        return None  # another company's address: never guess that it's theirs
    return "generic" if GENERIC.match(local) else "support" if SUPPORT.match(local) else "person"


def pick_person(contacts: list[dict], domain: str) -> dict | None:
    """Pure: the best decision maker whose details all point at this company."""
    ok = []
    for c in contacts:
        name = c.get("full_name") or " ".join(x for x in (c.get("first_name"), c.get("last_name")) if x)
        if not name:
            continue
        comp = c.get("company_domain") or c.get("domain") or c.get("company_website")
        if comp and base_domain(host(comp)) != base_domain(domain):
            continue  # works somewhere else now
        email = (c.get("email") or c.get("work_email") or "").lower() or None
        if email and classify(email, domain, False) != "person":
            email = None  # personal or off-domain: drop the email, keep the person
        title = c.get("title") or c.get("job_title") or ""
        rank = next((i for i, rx in enumerate(ROLE_ORDER) if rx.search(title)), len(ROLE_ORDER))
        ok.append((rank, {"name": name, "title": title or None, "email": email,
                          "linkedin": c.get("linkedin_url") or c.get("linkedin")}))
    ok.sort(key=lambda x: x[0])
    return ok[0][1] if ok else None


def how_to_reach(lead: Lead, reach: dict) -> tuple[str, str, list[str]]:
    """Pure: (best way, label, all ways in order). Order: verified email > business email >
    contact page > LinkedIn > X DM; people who asked in public: reply to the post first."""
    opts: list[tuple[int, str]] = []
    status = reach.get("email_status")
    if reach.get("email"):
        who = f" ({reach['person']})" if reach.get("person") else ""
        if status == "verified":
            opts.append((0, f"Email {reach['email']}{who}, verified"))
        else:
            opts.append((1, f"Email {reach['email']}{who}" + (f", {status}" if status else ", not checked")))
    for e in reach.get("public_emails", []):
        if e != reach.get("email"):
            opts.append((2, f"Email {e} (public)"))
    if reach.get("contact_page"):
        opts.append((3, f"Contact page {reach['contact_page']}"))
    if reach.get("linkedin"):
        opts.append((4, f"LinkedIn {reach['linkedin']}"))
    if reach.get("x"):
        opts.append((5, f"X DM {reach['x']}"))
    if reach.get("instagram"):
        opts.append((6, f"Instagram DM {reach['instagram']}"))
    if reach.get("reddit"):
        opts.append((5, f"Reddit DM {reach['reddit']}"))
    if lead.trigger_id in ("TH-4", "CE-5"):
        opts.append((-1, f"Reply to their post {lead.proof_url}"))
    opts.sort(key=lambda x: x[0])
    ways = [o for _, o in opts]
    has_email = bool(reach.get("email") or reach.get("public_emails"))
    label = "Verified" if status == "verified" else "Risky" if has_email else "Not found"
    return (ways[0] if ways else "No contact found"), label, ways


# ---- free reach ----------------------------------------------------------------------------
def _site_reach(domain: str) -> dict:
    out: dict = {"public_emails": [], "pages_read": 0}
    found: list[str] = []
    for path in ("",) + CONTACT_PATHS:
        try:
            page = fetch_site(domain, timeout=10) if not path else fetch(f"https://{domain}{path}", timeout=10)
        except Exception:
            if not path:
                out["site_down"] = True
                return out
            continue
        out["pages_read"] += 1
        if path in ("/contact", "/contact-us") and "contact_page" not in out and host(page.url) == host(domain) \
                and page.url.rstrip("/").endswith(path):
            out["contact_page"] = page.url
        for e in emails_in(page.text):
            if e not in found:
                found.append(e)
        for u in links_in(page.text):
            if "linkedin" not in out and LINKEDIN.match(u):
                out["linkedin"] = LINKEDIN.match(u).group(0)
            if "x" not in out and XLINK.match(u):
                out["x"] = XLINK.match(u).group(0)
    kinds = {e: classify(e, domain, True) for e in found}
    out["public_emails"] = sorted((e for e, k in kinds.items() if k),
                                  key=lambda e: RANK[kinds[e]])[:3]
    return out


def _channel_reach(ctx, cid: str) -> dict:
    from .finders import youtube as yt  # yt-dlp lives there
    d = yt._ytdlp(["--flat-playlist", "-J", "--playlist-items", "1", yt.CHANNEL.format(cid) + "/videos"], timeout=90) or {}
    ctx.meter.count_free("yt-dlp", "channel-about")
    text = d.get("description") or ""
    vid = ((d.get("entries") or [{}])[0] or {}).get("id")
    if vid:  # the channel's Links box isn't returned; the latest video description usually repeats it
        v = yt._ytdlp(["--skip-download", "-J", yt.WATCH.format(vid)], timeout=90) or {}
        ctx.meter.count_free("yt-dlp", "video-page")
        text += "\n" + (v.get("description") or "")
    out: dict = {"public_emails": [e for e in emails_in(text) if classify(e, None, True)][:3]}
    # the channel's Links box: only on the /about page
    box: list[tuple[str, str]] = []
    try:
        about = fetch(yt.CHANNEL.format(cid) + "/about", timeout=15, headers={"Cookie": "CONSENT=YES+cb; SOCS=CAI"})
        ctx.meter.count_free("site-check", "youtube-about")
        box = about_links(about.text)
    except Exception:
        pass
    out.update(sort_links([u for _, u in box] + re.findall(r"https?://[^\s\"'<>)]+", text)))
    labelled = [site_of(u) for t, u in box if SITE_LABEL.search(t) and not is_social(host(u)) and not LINK_HUB.search(host(u))]
    if labelled:
        out["labelled_site"] = labelled[0]
    return out


def about_links(html: str) -> list[tuple[str, str]]:
    """Pure: (title, url) pairs from the Links box in a channel's /about page."""
    out = []
    for title, link in ABOUT_LINK.findall(html):
        link = link.encode().decode("unicode_escape", "ignore") if "\\u" in link else link
        out.append((title, link if link.startswith("http") else "https://" + link))
    return out


def sort_links(urls: list[str]) -> dict:
    """Pure: profile links for DMs, and other links that might be the creator's own site."""
    out: dict = {}
    sites: list[str] = []
    for u in urls:
        u = u.rstrip(".,;:!?")
        if LINKEDIN.match(u):
            out.setdefault("linkedin", LINKEDIN.match(u).group(0))
        elif XLINK.match(u):
            out.setdefault("x", XLINK.match(u).group(0))
        elif INSTAGRAM.match(u):
            out.setdefault("instagram", INSTAGRAM.match(u).group(0))
        elif not is_social(host(u)) and not LINK_HUB.search(host(u)) and site_of(u) not in sites:
            sites.append(site_of(u))
    if sites:
        out["channel_sites"] = sites[:5]
    return out


def own_site(name: str, sites: list[str], labelled: str | None = None) -> str | None:
    """Pure: the creator's own website, or None. Either they labelled it as their website in the
    channel's Links box, or the domain clearly matches the channel name. A wrong website is worse than none."""
    if labelled and not LINK_HUB.search(labelled):
        return labelled
    full = re.sub(r"[^a-z0-9]", "", (name or "").lower())
    for s in sites:
        if LINK_HUB.search(s):
            continue
        label = re.sub(r"[^a-z0-9]", "", base_domain(s).split(".")[0])
        if name_matches_domain(name, s) or (len(full) >= 8 and label.startswith(full)):
            return s
    return None


def free_reach_one(ctx, lead: Lead) -> None:
    reach: dict = {}
    f = lead.facts or {}
    if lead.entity.startswith("yt:"):
        reach.update(_channel_reach(ctx, lead.entity[3:]))
        site = own_site(lead.name, reach.get("channel_sites", []), reach.get("labelled_site"))
        if not lead.website and site:
            lead.website = site
            lead.website_source = ("their channel's Links box" if site == reach.get("labelled_site")
                                   else "their channel links (domain matches the channel name)")
    if lead.entity.startswith("linkedin:") and f.get("linkedin"):
        reach["linkedin"] = f["linkedin"]
    if f.get("linkedin") and "linkedin" not in reach:
        reach["linkedin"] = f["linkedin"]
    if lead.entity.startswith("x:"):
        reach["x"] = f"https://x.com/{lead.entity[2:]}"
    if lead.entity.startswith("reddit:"):
        reach["reddit"] = f"https://www.reddit.com/user/{lead.entity[7:]}"
    if lead.website:
        site = _site_reach(lead.website)
        ctx.meter.count_free("site-check", "contact-pages", max(site.get("pages_read", 0), 1))
        emails = reach.get("public_emails", []) + [e for e in site.pop("public_emails") if e not in reach.get("public_emails", [])]
        for k, v in site.items():
            reach.setdefault(k, v)
        reach["public_emails"] = emails[:3]
    reach["how_to_reach"], reach["label"], reach["ways"] = how_to_reach(lead, reach)
    lead.reach = reach


def free_reach(ctx, leads: list[Lead], workers: int = 12) -> None:
    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(lambda l: _safe(ctx, l), leads))


def _safe(ctx, lead: Lead) -> None:
    try:
        free_reach_one(ctx, lead)
    except Exception as e:  # one bad site must not stop the rest
        lead.reach = {"how_to_reach": "No contact found", "label": "Not found", "ways": [],
                      "error": f"{type(e).__name__}: {str(e)[:120]}"}


# ---- paid reach (enrich) -------------------------------------------------------------------
def searchable(row: dict) -> bool:
    """Pure: paid reach needs the company website, or a person the trigger names with a LinkedIn profile."""
    p = known_person(row)
    return bool(row.get("website") or (p and p.get("linkedin")))


def plan(rows: list[dict]) -> list[dict]:
    """Worst case for enriching these rows: every step runs for every row it can run on."""
    rows = [r for r in rows if searchable(r)]
    n_company = sum(1 for r in rows if r.get("website") and not known_person(r))
    n = len(rows)
    return [it for it in (
        {"tool": "treg", "endpoint": DECISION, "units": n_company * PEOPLE_PER_COMPANY},
        {"tool": "treg", "endpoint": FIND, "units": n},
        {"tool": "treg", "endpoint": VERIFY, "units": n},
    ) if it["units"]]


def known_person(row: dict) -> dict | None:
    """Pure: a person the trigger itself names (new sales leader, founder posting videos)."""
    f = row.get("facts") or {}
    if row.get("trigger_id") == "CE-2" and f.get("person"):
        return {"name": f["person"], "title": f.get("title"), "linkedin": f.get("linkedin")}
    if row.get("trigger_id") == "VE-4":
        return {"name": row.get("name"), "title": f.get("headline"), "linkedin": f.get("linkedin")}
    return None


def enrich_one(ctx, row: dict) -> dict:
    """Paid reach for one saved lead row (a dict). Returns what changed; updates row['reach']."""
    reach = dict(row.get("reach") or {})
    domain = row.get("website")
    tid = row.get("trigger_id")
    steps = []
    person = known_person(row)
    if not person and domain:
        res = treg.call(ctx, DECISION, {"domain": domain, "limit": PEOPLE_PER_COMPANY, "offset": 0}, method="POST",
                        units=PEOPLE_PER_COMPANY, step="reach", trigger=tid)
        person = pick_person(treg.find_list(res, ("contacts",)), domain)
        steps.append("decision maker: " + (person["name"] if person else "none at this company"))
    if not person and not domain:
        reach["enrich_note"] = "no data found"
        row["reach"] = reach
        return reach
    email = (person or {}).get("email")
    if person and not email:
        body = {k: v for k, v in {"domain": domain, "full_name": person["name"],
                                  "linkedin_url": person.get("linkedin")}.items() if v}
        if not domain:
            body = {"linkedin_url": person["linkedin"]} if person.get("linkedin") else {}
        if body:
            res = treg.call(ctx, FIND, body, method="POST", step="reach", trigger=tid,
                            headers={"X-Treg-Route-Domain-Match": "strict"} if domain else None)
            found = ((res.get("output") or {}).get("email") or "").lower() or None
            kind = classify(found, domain, False) if found else None
            if found and (kind == "person" or (not domain and kind is not None)):
                email = found
            steps.append("email finder: " + (email or ("off-domain answer dropped" if found else "no email")))
    if not email and not person and reach.get("public_emails"):
        email = reach["public_emails"][0]  # verify the best public one instead
    status = None
    if email:
        res = treg.call(ctx, VERIFY, {"email": email, "resolve_catchall": False}, method="POST", step="reach",
                        trigger=tid)
        status = {"verified": "verified", "invalid": "invalid", "catchall": "catch-all"}.get(res.get("status"), "risky")
        steps.append(f"verify: {status}")
        if status == "invalid":
            reach["public_emails"] = [e for e in reach.get("public_emails", []) if e != email]
            email = None
    if person:
        reach["person"] = f"{person['name']}, {person['title']}" if person.get("title") else person["name"]
        if person.get("linkedin"):
            reach["linkedin"] = person["linkedin"]
    reach["email"], reach["email_status"] = email, status if email else None
    reach["enrich_steps"] = steps
    lead_like = Lead(recipe=row["recipe"], trigger_id=tid, entity=row["entity"], name=row["name"],
                     summary=row["summary"], proof_url=row["proof_url"], when=row["when"])
    reach["how_to_reach"], reach["label"], reach["ways"] = how_to_reach(lead_like, reach)
    row["reach"] = reach
    return reach

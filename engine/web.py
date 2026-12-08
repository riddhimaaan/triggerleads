"""Plain web fetching (standard library only) and small helpers shared by the free checks."""
from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

SOCIAL_HOSTS = {
    "facebook.com", "instagram.com", "linkedin.com", "lnkd.in", "x.com", "twitter.com", "youtube.com", "youtu.be",
    "tiktok.com", "threads.net", "bsky.app", "reddit.com", "medium.com", "github.com", "whatsapp.com", "t.me",
    "pinterest.com", "google.com", "googletagmanager.com", "google-analytics.com", "gmpg.org", "wordpress.org",
    "apple.com", "play.google.com", "crunchbase.com", "getpocket.com", "substack.com", "beehiiv.com", "wikipedia.org",
}

# links creators post that are never their own website: stores, link pages, podcasts, affiliates, shorteners
LINK_HUB = re.compile(
    r"(^|\.)(spotify|apple|amazon|amzn|audible|bit|geni|tiny|tinyurl|rebrand|cutt|t|lnk|ow|buff|linktr|beacons|hoo|"
    r"stan|gumroad|patreon|ko-fi|buymeacoffee|kit|teespring|spring|fourthwall|shopify|etsy|discord|calendly|"
    r"skool|kajabi|teachable|thinkific|podia|substack|medium|google|goo|forms|docs|drive|dropbox|notion|"
    r"sjv|impact|shareasale|awin1|clickbank|hop|partnerstack|refersion|rstyle|ltk|liketoknow|anchor|podbean|"
    r"buzzsprout|libsyn|captivate|riverside|zoom|eventbrite|whatsapp|wa|telegram|snapchat|pinterest|reddit|"
    r"twitch|kick|onlyfans|cash|paypal|venmo|wise|stripe|gofundme|bitly|epidemicsound|artlist|nordvpn|"
    r"skillshare|squarespace|wix|bluehost|hostinger|canva|adobe|tubebuddy|vidiq|pexels|pixabay|freepik|vecteezy|"
    r"unsplash|uppbeat|envato|storyblocks|motionarray|bensound|youtube|youtu|tiktok|instagram|facebook|threads|"
    r"pxf|typeform|jotform|tally|surveymonkey|calendar|cal|tidycal|acuityscheduling)"
    r"\.[a-z.]+$", re.I)


@dataclass
class Page:
    url: str
    status: int
    headers: str
    text: str


def fetch(url: str, timeout: float = 12, max_bytes: int = 1_500_000, data: bytes | None = None,
          headers: dict | None = None) -> Page:
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, "Accept-Language": "en", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        hdrs = " ".join(f"{k}: {v}" for k, v in r.headers.items())
        return Page(r.geturl(), r.status, hdrs, r.read(max_bytes).decode("utf-8", "ignore"))


def fetch_site(domain: str, timeout: float = 12) -> Page:
    """Homepage of a domain: https first, then http."""
    try:
        return fetch(f"https://{domain}", timeout=timeout)
    except Exception:
        return fetch(f"http://{domain}", timeout=timeout)


def get_json(url: str, timeout: float = 20, headers: dict | None = None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def visible_text(page: str) -> str:
    page = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", page)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"(?s)<[^>]+>", " ", page))).strip()


def host(url_or_domain: str) -> str:
    """'https://www.Example.com/x' -> 'example.com'."""
    s = url_or_domain.strip()
    h = urllib.parse.urlparse(s if "//" in s else "//" + s).hostname or ""
    h = h.lower().rstrip(".")
    return h[4:] if h.startswith("www.") else h


def base_domain(h: str) -> str:
    """Rough registrable domain: 'app.foo.co.uk' -> 'foo.co.uk', 'jobs.foo.com' -> 'foo.com'."""
    parts = host(h).split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in {"co", "com", "org", "net", "ac", "gov"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


HOSTED = {
    "vercel.app", "netlify.app", "framer.website", "framer.ai", "framer.app", "notion.site", "webflow.io", "github.io",
    "carrd.co", "wixsite.com", "squarespace.com", "bubbleapps.io", "replit.app", "lovable.app", "pages.dev",
    "herokuapp.com", "onrender.com", "fly.dev", "super.site", "typedream.app", "web.app", "firebaseapp.com",
    "myshopify.com", "wordpress.com", "blogspot.com", "substack.com", "gitbook.io", "softr.app", "glide.page",
}


def site_of(url_or_host: str) -> str:
    """The site a link belongs to: 'app.acme.com' -> 'acme.com', but 'acme.vercel.app' stays whole."""
    h = host(url_or_host)
    b = base_domain(h)
    return h if b in HOSTED and h != b else b


def is_social(h: str) -> bool:
    b = base_domain(h)
    return b in SOCIAL_HOSTS or any(b.endswith("." + s) for s in SOCIAL_HOSTS)


def company_site(url: str | None) -> str | None:
    """site_of(url), or None when the link is a social site, a link page or a shortener."""
    if not url or not host(url):
        return None
    s = site_of(url)
    return None if is_social(s) or LINK_HUB.search(s) else s


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def name_matches_domain(name: str, domain: str) -> bool:
    """True when a domain clearly belongs to a company name, e.g. 'QIZ Security' -> qizsecurity.com,
    'Pangram' -> pangram.com, 'JusToken' -> justoken.com, 'Acme' -> getacme.com / acmehq.com.
    Deliberately strict: a wrong website is worse than none."""
    s = slug(name)
    label = slug(base_domain(domain).split(".")[0])
    if len(s) < 3 or len(label) < 3:
        return False
    if label == s:
        return True
    first = slug((name or "").split()[0]) if name and name.split() else ""
    for core in {s, first} - {""}:
        if len(core) < 4:
            continue
        if label in {f"{core}hq", f"{core}app", f"{core}ai", f"{core}inc", f"{core}io", f"{core}labs",
                     f"get{core}", f"try{core}", f"use{core}", f"join{core}", f"with{core}", f"hey{core}", f"go{core}"}:
            return True
        if core == first and label == first and len(first) >= 5:
            return True
    return False


BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
    "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none",
    "Upgrade-Insecure-Requests": "1",
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def redirect_target(url: str, timeout: float = 15) -> str | None:
    """Where a link redirects to (one hop), without following it. None if it doesn't redirect.
    HEAD, not GET: since 8 Dec Product Hunt answers GET with a Cloudflare challenge (403), HEAD with the 301."""
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        opener.open(urllib.request.Request(url, headers=BROWSER_HEADERS, method="HEAD"), timeout=timeout)
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:
            return e.headers.get("Location")
    except Exception:
        pass
    return None


def links_in(page_html: str) -> list[str]:
    return re.findall(r'href=["\'](https?://[^"\'#\s>]+)', page_html)

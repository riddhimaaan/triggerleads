"""What /setup needs: save the user's choices, show what each trigger needs, check the keys.

Keys are never printed. A key check says only "works", "not accepted" or "could not check".
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

from . import composio
from .keys import KNOWN, get_key, redact
from .ledger import spend_summary
from .paths import keys_file, ledger_file, runs_dir
from .profile import load_profile, save_profile
from .recipes import load_offers, load_recipes, picker_recipes
from .run import FINDER, PAID

NEEDS_LIST = {"niche-channels": "YouTube niche keywords", "business-websites": "a list of business websites"}
LIMIT_NAMES = {"per_run", "per_day", "per_month"}


# ---- pure ----------------------------------------------------------------------------------------
def recipe_needs(r: dict) -> list[str]:
    """Pure: what a trigger needs before it can run, in plain words."""
    out = []
    finder = FINDER.get(r["id"])
    if finder in PAID:
        out.append("Treg key (paid)")
    if r.get("needs_list") in NEEDS_LIST:
        out.append(NEEDS_LIST[r["needs_list"]])
    if finder in ("linkedin", "youtube"):  # both search by the user's niche keywords
        out.append(NEEDS_LIST["niche-channels"])
    if r["id"] == "WD-2":
        out.append("free Google PageSpeed key")
    return list(dict.fromkeys(out))


def resolve_triggers(offer: dict, wanted: list[str], recipes: dict) -> list[str]:
    """Pure: trigger ids or keys -> recipe keys, checked against the offer's picker list."""
    allowed = {r["key"]: r for r in picker_recipes(offer, recipes)}
    by_id = {r["id"].upper(): k for k, r in allowed.items()}
    keys, bad = [], []
    for w in wanted:
        w = w.strip()
        if not w:
            continue
        k = w if w in allowed else by_id.get(w.upper())
        if k:
            if k not in keys:
                keys.append(k)
        else:
            bad.append(w)
    if bad:
        raise ValueError(f"Not a trigger for {offer['name']}: {', '.join(bad)}. "
                         f"Choose from: {', '.join(r['id'] for r in allowed.values())}")
    return keys


def apply_settings(profile: dict, offers_all: dict, recipes: dict, *, offers: list[str] | None = None,
                   triggers: dict[str, list[str]] | None = None, limits: dict[str, float] | None = None,
                   queries: list[str] | None = None, sites: str | None = None,
                   job_location: str | None = None) -> dict:
    """Pure: the profile with these changes, every value checked. Raises ValueError on a bad one."""
    p = json.loads(json.dumps(profile))
    if offers is not None:
        bad = [o for o in offers if o not in offers_all]
        if bad:
            raise ValueError(f"Unknown offer: {', '.join(bad)}. Offers: {', '.join(offers_all)}")
        p["offers"] = list(dict.fromkeys(offers))
        p["triggers"] = {k: v for k, v in (p.get("triggers") or {}).items() if k in p["offers"]}
    for slug, wanted in (triggers or {}).items():
        if slug not in offers_all:
            raise ValueError(f"Unknown offer: {slug}. Offers: {', '.join(offers_all)}")
        if slug not in p["offers"]:
            p["offers"].append(slug)
        p.setdefault("triggers", {})[slug] = resolve_triggers(offers_all[slug], wanted, recipes)
    for name, value in (limits or {}).items():
        if name not in LIMIT_NAMES:
            raise ValueError(f"Unknown limit '{name}'. Limits: {', '.join(sorted(LIMIT_NAMES))}")
        if value < 0:
            raise ValueError("A spend limit cannot be less than 0.")
        p["limits"][name] = float(value)
    lim = p["limits"]
    if lim["per_run"] > lim["per_day"] or lim["per_day"] > lim["per_month"]:
        raise ValueError(f"Limits must go per run <= per day <= per month (now ${lim['per_run']:.2f}, "
                         f"${lim['per_day']:.2f}, ${lim['per_month']:.2f}).")
    if queries is not None:
        p["inputs"]["queries"] = [q.strip() for q in queries if q.strip()]
    if sites is not None:
        if sites and not os.path.isfile(os.path.expanduser(sites)):
            raise ValueError(f"No file at {sites}")
        p["inputs"]["sites"] = os.path.abspath(os.path.expanduser(sites)) if sites else None
    if job_location:
        p["inputs"]["job_location"] = job_location
    return p


def missing_inputs(profile: dict, recipes: dict, offers: dict | None = None) -> list[str]:
    """Pure: what the picked triggers still need (keys are checked elsewhere). An offer with no
    triggers picked runs all of its own, so those count."""
    need = set()
    picked = dict(profile.get("triggers") or {})
    for slug in profile.get("offers") or []:
        if not picked.get(slug) and offers and slug in offers:
            picked[slug] = [r["key"] for r in picker_recipes(offers[slug], recipes)]
    for slug, keys in picked.items():
        for k in keys:
            if k in recipes:
                need.update(recipe_needs(recipes[k]))
    have = {"YouTube niche keywords": bool(profile["inputs"].get("queries")),
            "a list of business websites": bool(profile["inputs"].get("sites"))}
    return sorted(n for n in need if have.get(n) is False)


# ---- with the outside world ----------------------------------------------------------------------
def save_settings(**changes) -> dict:
    p = apply_settings(load_profile(), load_offers(), load_recipes(), **changes)
    save_profile(p)
    return p


def keys_status() -> dict:
    out = {}
    for name, about in KNOWN.items():
        where = "environment" if os.environ.get(name) else ("keys file" if get_key(name) else None)
        out[name] = {"set": bool(where), "where": where, "about": about}
    return out


def _http(url: str, headers: dict | None = None, timeout: float = 60) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={"User-Agent": "triggerleads/0.1", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(2000).decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        return e.code, e.read(2000).decode("utf-8", "ignore")


def check_keys(names: list[str] | None = None, treg_base: str = "https://treg.to/call/") -> dict:
    """Check each saved key with a free call. Never returns the key."""
    res = {}
    for name in names or list(KNOWN):
        key = get_key(name)
        if not key:
            res[name] = {"ok": None, "note": "not set"}
            continue
        try:
            if name == "TREG_TOKEN":
                # a tool that doesn't exist: Treg checks the key first and charges nothing
                code, _ = _http(treg_base + "triggerleads.keycheck", {"X-Treg-Token": key}, 30)
                res[name] = ({"ok": False, "note": "Treg did not accept this key"} if code in (401, 403)
                             else {"ok": True, "note": "accepted by Treg"})
            elif name == "COMPOSIO_API_KEY":
                accts = composio.sheets_accounts()
                emails = [a.get("email") or a["id"] for a in accts]
                res[name] = ({"ok": True, "note": "Google Sheets connected: " + ", ".join(dict.fromkeys(emails))}
                             if accts else {"ok": False, "note": "key works, but no Google Sheets connection in "
                                                                 "Composio yet"})
            elif name == "PAGESPEED_KEY":
                code, body = _http("https://www.googleapis.com/pagespeedonline/v5/runPagespeed?strategy=mobile"
                                   "&category=performance&url=" + urllib.parse.quote("https://example.com", safe="")
                                   + "&key=" + urllib.parse.quote(key), timeout=90)
                if code == 200:
                    res[name] = {"ok": True, "note": "Google PageSpeed answered"}
                elif code == 429:
                    res[name] = {"ok": True, "note": "the key works, but the free quota for today is empty"}
                else:
                    res[name] = {"ok": False, "note": f"Google said {code}: " + redact(body)[:160].replace("\n", " ")}
        except (composio.ComposioError, urllib.error.URLError, OSError) as e:
            res[name] = {"ok": None, "note": f"could not check: {redact(str(e))[:200]}"}
    return res


def status() -> dict:
    p = load_profile()
    offers, recipes = load_offers(), load_recipes()
    s = spend_summary(ledger_file(), runs_dir())
    picked = {slug: [recipes[k]["id"] for k in keys if k in recipes] for slug, keys in (p.get("triggers") or {}).items()}
    return {
        "offers": [{"slug": o, "name": offers[o]["name"], "triggers": picked.get(o) or "all"}
                   for o in p.get("offers") or [] if o in offers],
        "limits": {k: p["limits"][k] for k in ("per_run", "per_day", "per_month")},
        "inputs": {"queries": p["inputs"].get("queries") or [], "sites": p["inputs"].get("sites")},
        "missing": missing_inputs(p, recipes, offers),
        "keys": {k: v["set"] for k, v in keys_status().items()},
        "keys_file": str(keys_file()),
        "sheet": {k: p["sheet"].get(k) for k in ("url", "google_account")},
        "spend": {"today_usd": s["today_usd"], "month_usd": s["month_usd"]},
        "ready": bool(p.get("offers")),
    }

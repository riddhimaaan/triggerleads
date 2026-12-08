"""Load and check recipes (one per trigger), offers and prices."""
from __future__ import annotations

from pathlib import Path

import yaml

from .paths import ROOT

RECIPE_FIELDS = ["id", "slug", "name", "plain", "offers", "status", "cost_level", "why_now_hint"]
STATUSES = {"works", "needs_cleanup"}


def _read(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a mapping at the top level")
    return data


def load_recipes(root: Path = ROOT) -> dict[str, dict]:
    """Recipes keyed by 'family/slug', e.g. 'content/stopped-posting'."""
    out: dict[str, dict] = {}
    for path in sorted((root / "recipes").rglob("*.yaml")):
        recipe = _read(path)
        key = f"{path.parent.name}/{path.stem}"
        recipe["key"] = key
        recipe["_file"] = str(path.relative_to(root))
        out[key] = recipe
    return out


def load_offers(root: Path = ROOT) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for path in sorted((root / "offers").glob("*.yaml")):
        offer = _read(path)
        offer["_file"] = str(path.relative_to(root))
        out[offer["slug"]] = offer
    return out


def load_prices(root: Path = ROOT) -> dict[str, dict]:
    """Price files keyed by provider (only treg)."""
    out: dict[str, dict] = {}
    for path in sorted((root / "prices").glob("*.yaml")):
        data = _read(path)
        out[data["provider"]] = data
    return out


def price_of(prices: dict, tool: str, endpoint: str | None = None) -> dict | None:
    """The price entry for a paid call, or None if there is no entry (then the call is not made)."""
    return prices.get(tool, {}).get("items", {}).get(endpoint)


def picker_recipes(offer: dict, recipes: dict[str, dict]) -> list[dict]:
    """The triggers of an offer, in the order the offer lists them."""
    return [recipes[k] for k in offer.get("triggers", []) if k in recipes]


def validate(root: Path = ROOT) -> list[str]:
    """Every problem in the recipe and offer files. An empty list means all good."""
    problems: list[str] = []
    recipes = load_recipes(root)
    offers = load_offers(root)

    seen_ids: dict[str, str] = {}
    for key, r in recipes.items():
        where = r["_file"]
        for field in RECIPE_FIELDS:
            if field not in r:
                problems.append(f"{where}: missing '{field}'")
        if r.get("slug") != Path(where).stem:
            problems.append(f"{where}: slug '{r.get('slug')}' does not match the file name")
        if r.get("status") not in STATUSES:
            problems.append(f"{where}: status must be one of {sorted(STATUSES)}")
        rid = r.get("id")
        if rid in seen_ids:
            problems.append(f"{where}: id {rid} also used by {seen_ids[rid]}")
        seen_ids[rid] = where
        for offer_slug in r.get("offers", []):
            if offer_slug not in offers:
                problems.append(f"{where}: unknown offer '{offer_slug}'")
            elif key not in offers[offer_slug].get("triggers", []):
                problems.append(f"{where}: offer '{offer_slug}' does not list this trigger")
        if r.get("judge") and not r.get("judge_rules"):
            problems.append(f"{where}: judge is on but there are no judge_rules")

    for slug, offer in offers.items():
        for key in offer.get("triggers", []):
            if key not in recipes:
                problems.append(f"{offer['_file']}: trigger '{key}' has no recipe file")
            elif slug not in recipes[key].get("offers", []):
                problems.append(f"{offer['_file']}: recipe '{key}' does not list this offer")

    return problems

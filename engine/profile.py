"""The user's settings (my-profile.yaml in the data folder), with safe defaults."""
from __future__ import annotations

import copy
from pathlib import Path

import yaml

from .ledger import Limits
from .paths import profile_file

DEFAULTS: dict = {
    "offers": [],              # offer slugs the user sells
    "triggers": {},            # offer slug -> list of recipe keys they picked
    "limits": {                # USD. Hard stops, checked before every paid call.
        "per_run": 1.00,
        "per_day": 2.00,
        "per_month": 40.00,
    },
    "sheet": {"id": None, "url": None, "composio_account": None, "google_account": None},
    "inputs": {                # what the free finders search
        "queries": [],         # YouTube niche keywords, e.g. ["real estate investing", "fitness coach"]
        "sites": None,         # path to a list of business websites (web design checks)
        "job_location": "United States",
        "job_country": "USA",
    },
}


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_profile(path: Path | None = None) -> dict:
    path = path or profile_file()
    data = {}
    if path.exists():
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    return _merge(DEFAULTS, data)


def save_profile(profile: dict, path: Path | None = None) -> Path:
    path = path or profile_file()
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(profile, f, sort_keys=False)
    return path


def limits_from(profile: dict) -> Limits:
    lim = profile.get("limits", {})
    return Limits(
        per_run=lim.get("per_run"),
        per_day=lim.get("per_day"),
        per_month=lim.get("per_month"),
    )

"""Where things live.

ROOT is the plugin folder (recipes, offers, prices). It is replaced on every plugin update,
so nothing the user creates is stored there.

The data folder holds the user's profile, keys, spend ledger and run receipts. It is
$TRIGGERLEADS_HOME if set, else ~/.triggerleads. We do not use Claude's plugin data folder
because uninstalling the plugin deletes it, and the spend history must survive that.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    raw = os.environ.get("TRIGGERLEADS_HOME")
    path = Path(raw).expanduser() if raw else Path.home() / ".triggerleads"
    (path / "runs").mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass
    return path


def ledger_file() -> Path:
    return data_dir() / "ledger.jsonl"


def runs_dir() -> Path:
    return data_dir() / "runs"


def profile_file() -> Path:
    return data_dir() / "my-profile.yaml"


def keys_file() -> Path:
    return data_dir() / "keys.env"

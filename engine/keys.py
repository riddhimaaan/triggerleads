"""The user's own keys. Read from the environment first, then keys.env in the data folder.

keys.env lines look like NAME=value. /setup writes it with owner-only permissions.
Keys are never printed, logged or written into run files.
"""
from __future__ import annotations

import os

from .paths import keys_file

KNOWN = {
    "TREG_TOKEN": "Treg API key (treg.to dashboard): paid triggers and email finding",
    "PAGESPEED_KEY": "Google PageSpeed key (free): website speed scores",
    "COMPOSIO_API_KEY": "Composio key (a Composio Connect key ck_..., or a project API key): writes leads into your Google Sheet",
}


def get_key(name: str) -> str | None:
    if os.environ.get(name):
        return os.environ[name].strip()
    try:
        for line in keys_file().read_text(encoding="utf-8").splitlines():
            if line.strip().startswith(f"{name}="):
                return line.split("=", 1)[1].strip().strip('"').strip("'") or None
    except OSError:
        pass
    return None


def set_key(name: str, value: str) -> None:
    """Save or replace one key in keys.env (owner-only file)."""
    path = keys_file()
    lines = []
    if path.exists():
        lines = [l for l in path.read_text(encoding="utf-8").splitlines() if not l.startswith(f"{name}=")]
    lines.append(f"{name}={value.strip()}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    path.chmod(0o600)


def redact(text: str) -> str:
    """Remove any known key value from a message before it is shown or saved."""
    for name in KNOWN:
        v = get_key(name)
        if v and len(v) > 6:
            text = text.replace(v, "***")
    return text

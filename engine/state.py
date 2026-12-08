"""Small JSON stores in the data folder: leads already seen, and subscriber counts over time."""
from __future__ import annotations

import json
import os
import threading
from datetime import date
from pathlib import Path

from .paths import data_dir


class JsonStore:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        try:
            self.data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self.data = {}

    def save(self) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=0, sort_keys=True), encoding="utf-8")
            os.replace(tmp, self.path)  # never leave a half-written file


class Seen(JsonStore):
    """'recipe|entity' -> first date seen. A trigger at the same place is reported once."""

    def __init__(self, path: Path | None = None):
        super().__init__(path or data_dir() / "state" / "seen.json")

    def mark(self, recipe: str, entity: str, today: str | None = None) -> bool:
        """Record it; return True if this is the first time."""
        key = f"{recipe}|{entity}"
        with self.lock:
            if key in self.data:
                return False
            self.data[key] = today or date.today().isoformat()
            return True


class Dropped(JsonStore):
    """'recipe|entity' -> {on, why}: leads Claude dropped, so later runs don't ask again.
    Remembered for DAYS days; after that the lead may be judged again (things change)."""

    DAYS = 90

    def __init__(self, path: Path | None = None):
        super().__init__(path or data_dir() / "state" / "dropped.json")

    def mark(self, key: str, why: str, today: str | None = None) -> None:
        with self.lock:
            self.data[key] = {"on": today or date.today().isoformat(), "why": why}

    def active(self, today: date | None = None) -> dict[str, str]:
        """key -> reason, for drops still remembered."""
        today = today or date.today()
        out = {}
        for k, v in self.data.items():
            try:
                if (today - date.fromisoformat(v["on"])).days <= self.DAYS:
                    out[k] = v.get("why") or "not a fit"
            except (KeyError, TypeError, ValueError):
                continue
        return out


class SubscriberHistory(JsonStore):
    """channel id -> [[date, subscribers], ...] (latest last). Used by the milestone trigger."""

    def __init__(self, path: Path | None = None):
        super().__init__(path or data_dir() / "state" / "subscribers.json")

    def last(self, channel_id: str) -> tuple[str, int] | None:
        rows = self.data.get(channel_id)
        return tuple(rows[-1]) if rows else None

    def add(self, channel_id: str, subs: int, today: str | None = None) -> None:
        today = today or date.today().isoformat()
        with self.lock:
            rows = self.data.setdefault(channel_id, [])
            if rows and rows[-1][0] == today:
                rows[-1][1] = subs
            else:
                rows.append([today, subs])
            del rows[:-12]  # keep the last 12 readings

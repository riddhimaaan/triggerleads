"""Cost meter: estimates, hard spend limits, the spend ledger and run receipts.

Rules:
- Every paid call goes through Meter.charge(). It checks the limits BEFORE the call,
  using the most the call could cost (its hold), and records the real cost after.
- A tool with no known price is never called (UnpricedTool).
- If the real cost is unknown, we record the most it could have cost and mark it
  estimated, so the user never sees less than they spent.
- Free calls are counted in the run receipt but not written to the ledger.

Files (in the data folder):
  ledger.jsonl        one line per paid call, kept forever (feeds /spend)
  runs/<run_id>.json  one receipt per run
"""
from __future__ import annotations

import json
import secrets
import threading
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator

from .recipes import price_of

EPS = 1e-9


class LimitReached(Exception):
    def __init__(self, scope: str, limit: float, spent: float, wanted: float):
        self.scope, self.limit, self.spent, self.wanted = scope, limit, spent, wanted
        super().__init__(
            f"Stopped before a paid call. The {scope} limit is ${limit:.2f}. "
            f"${spent:.4f} is already spent. This call can cost up to ${wanted:.4f}."
        )


class UnpricedTool(Exception):
    pass


@dataclass
class Limits:
    per_run: float | None = 1.00
    per_day: float | None = 2.00
    per_month: float | None = 40.00


@dataclass
class Charge:
    planned: float
    actual: float | None = None  # set by the caller once the real cost is known
    note: str | None = None


def _now() -> datetime:
    return datetime.now().astimezone()


def read_ledger(path: Path) -> list[dict]:
    if not path.exists():
        return []
    entries = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # a half-written line from a crash; skip it
    return entries


def _day_start(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _month_start(now: datetime) -> datetime:
    return _day_start(now).replace(day=1)


def _sum_since(entries: list[dict], since: datetime) -> float:
    total = 0.0
    for e in entries:
        if datetime.fromisoformat(e["ts"]) >= since:
            total += float(e.get("usd", 0))
    return total


class Meter:
    def __init__(
        self,
        prices: dict,
        limits: Limits,
        ledger_path: Path,
        runs_dir: Path,
        run_id: str | None = None,
        now: Callable[[], datetime] = _now,
    ):
        self.prices, self.limits, self.ledger_path, self.runs_dir, self.now = prices, limits, ledger_path, runs_dir, now
        self.started = now()
        self.run_id = run_id or self.started.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
        past = read_ledger(ledger_path)
        self.day_spent = _sum_since(past, _day_start(self.started))
        self.month_spent = _sum_since(past, _month_start(self.started))
        self.run_spent = 0.0
        self.by_provider: dict[str, float] = defaultdict(float)
        self.by_step: dict[str, float] = defaultdict(float)
        self.by_trigger: dict[str, float] = defaultdict(float)
        self.calls: dict[str, int] = defaultdict(int)
        self.estimated_usd = 0.0
        self.stopped: str | None = None
        # Calls can run in parallel. Each paid call reserves its most-it-could-cost while it runs,
        # so two calls started together can't both slip under a limit.
        self._lock = threading.Lock()
        self._pending = 0.0

    # ---- limits -------------------------------------------------------------
    def check(self, usd: float) -> None:
        p = self._pending
        checks = [
            ("per-run", self.run_spent + p, self.limits.per_run),
            ("daily", self.day_spent + p, self.limits.per_day),
            ("monthly", self.month_spent + p, self.limits.per_month),
        ]
        for scope, spent, limit in checks:
            if limit is not None and spent + usd > limit + EPS:
                self.stopped = scope
                raise LimitReached(scope, limit, spent, usd)

    # ---- pricing ------------------------------------------------------------
    def planned_cost(self, tool: str, endpoint: str | None, units: float = 1, hold_usd: float | None = None) -> float:
        """The most a call could cost. This is what the limits are checked against."""
        item = price_of(self.prices, tool, endpoint)
        if item is None:
            raise UnpricedTool(f"No price entry for {tool} / {endpoint}; not calling it.")
        if hold_usd is not None:
            return float(hold_usd)
        per_unit = item.get("usd_max", item.get("usd"))
        if per_unit is None:
            raise UnpricedTool(f"{tool} / {endpoint} has no known price yet; not calling it.")
        return float(per_unit) * units

    # ---- the one way to spend money -------------------------------------------
    @contextmanager
    def charge(
        self,
        tool: str,
        endpoint: str | None = None,
        units: float = 1,
        step: str = "find",
        trigger: str | None = None,
        hold_usd: float | None = None,
    ) -> Iterator[Charge]:
        """Use around every tool call:

            with meter.charge("treg", "crustdata.people.search", units=15, trigger="CE-2") as c:
                result = call(...)
                c.actual = result.cost_usd     # leave unset if the tool doesn't report cost

        Raises LimitReached or UnpricedTool before the call if it must not happen.
        """
        provider = tool
        planned = self.planned_cost(tool, endpoint, units, hold_usd)
        with self._lock:
            self.check(planned)
            self._pending += planned
        c = Charge(planned=planned)
        error: str | None = None
        try:
            yield c
        except BaseException as exc:
            error = f"{type(exc).__name__}: {exc}"[:300]
            raise
        finally:
            with self._lock:
                self._pending -= planned
                self._record(provider, tool, endpoint, units, step, trigger, c, error)

    def count_free(self, tool: str, endpoint: str | None = None, n: int = 1) -> None:
        """Count a free call for the receipt without the overhead of charge()."""
        with self._lock:
            self.calls[f"{tool}:{endpoint}" if endpoint else tool] += n

    def _record(self, provider, tool, endpoint, units, step, trigger, c: Charge, error):
        """Caller holds self._lock."""
        estimated = c.actual is None
        usd = float(c.planned if estimated else c.actual)
        self.calls[f"{tool}:{endpoint}" if endpoint else tool] += 1
        if usd <= 0 and c.planned <= 0:
            return  # free call: counted, not written
        self.run_spent += usd
        self.day_spent += usd
        self.month_spent += usd
        self.by_provider[provider] += usd
        self.by_step[step] += usd
        if trigger:
            self.by_trigger[trigger] += usd
        if estimated:
            self.estimated_usd += usd
        entry = {
            "ts": self.now().isoformat(timespec="seconds"),
            "run": self.run_id,
            "provider": provider,
            "tool": tool,
            "endpoint": endpoint,
            "units": units,
            "step": step,
            "trigger": trigger,
            "usd": round(usd, 6),
            "planned": round(c.planned, 6),
            "estimated": estimated,
        }
        if c.note:
            entry["note"] = c.note
        if error:
            entry["error"] = error
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.ledger_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
            f.flush()

    # ---- end of run --------------------------------------------------------------
    def finish(self, leads: int = 0, actionable: int | None = None, extra: dict | None = None) -> dict:
        actionable = leads if actionable is None else actionable
        receipt = {
            "run_id": self.run_id,
            "started": self.started.isoformat(timespec="seconds"),
            "finished": self.now().isoformat(timespec="seconds"),
            "spent_usd": round(self.run_spent, 6),
            "estimated_part_usd": round(self.estimated_usd, 6),
            "by_provider": {k: round(v, 6) for k, v in self.by_provider.items()},
            "by_step": {k: round(v, 6) for k, v in self.by_step.items()},
            "by_trigger": {k: round(v, 6) for k, v in self.by_trigger.items()},
            "calls": dict(self.calls),
            "leads": leads,
            "actionable_leads": actionable,
            "cost_per_actionable_lead": round(self.run_spent / actionable, 6) if actionable else None,
            "stopped_by_limit": self.stopped,
            "limits": {
                "per_run": self.limits.per_run,
                "per_day": self.limits.per_day,
                "per_month": self.limits.per_month,
            },
            "today_usd": round(self.day_spent, 6),
            "month_usd": round(self.month_spent, 6),
        }
        if extra:
            receipt.update(extra)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        with open(self.runs_dir / f"{self.run_id}.json", "w", encoding="utf-8") as f:
            json.dump(receipt, f, indent=2)
        return receipt


def estimate(prices: dict, items: list[dict]) -> dict:
    """Cost before a run. items: [{tool, endpoint, units}]. Returns low/high totals and lines.

    low = the usual price, high = the most it could cost (holds, usd_max).
    """
    lines, low, high, unpriced = [], 0.0, 0.0, []
    for it in items:
        tool, endpoint, units = it["tool"], it.get("endpoint"), float(it.get("units", 1))
        item = price_of(prices, tool, endpoint)
        if item is None or item.get("usd") is None:
            unpriced.append(f"{tool}/{endpoint}" if endpoint else tool)
            continue
        usual = float(item.get("usd") or 0) * units
        most = float(item.get("usd_max", item.get("usd")) or 0) * units
        low += usual
        high += most
        lines.append({"provider": tool, "tool": tool, "endpoint": endpoint,
                      "units": units, "usual_usd": round(usual, 6), "most_usd": round(most, 6)})
    return {"usual_usd": round(low, 6), "most_usd": round(high, 6), "lines": lines, "unpriced": unpriced}


def spend_summary(ledger_path: Path, runs_dir: Path, now: datetime | None = None, last_runs: int = 5) -> dict:
    now = now or _now()
    entries = read_ledger(ledger_path)
    month = _month_start(now)
    by_provider: dict[str, float] = defaultdict(float)
    for e in entries:
        if datetime.fromisoformat(e["ts"]) >= month:
            by_provider[e["provider"]] += float(e["usd"])
    receipts = sorted((p for p in runs_dir.glob("*.json") if not p.name.endswith(".leads.json")),
                      reverse=True)[:last_runs] if runs_dir.exists() else []
    runs = []
    for p in receipts:
        try:
            r = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        runs.append({k: r.get(k) for k in ("run_id", "started", "spent_usd", "actionable_leads", "cost_per_actionable_lead", "stopped_by_limit")})
    return {
        "today_usd": round(_sum_since(entries, _day_start(now)), 6),
        "month_usd": round(_sum_since(entries, month), 6),
        "month_by_provider": {k: round(v, 6) for k, v in sorted(by_provider.items())},
        "all_time_usd": round(sum(float(e["usd"]) for e in entries), 6),
        "estimated_usd_month": round(sum(float(e["usd"]) for e in entries
                                         if e.get("estimated") and datetime.fromisoformat(e["ts"]) >= month), 6),
        "last_runs": runs,
    }

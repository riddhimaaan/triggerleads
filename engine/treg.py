"""Calls to Treg (treg.to) with the user's own key, always through the cost meter.

- Every call sends X-Treg-Route-Max-Cost = the most the meter allowed for it, so Treg refuses
  any provider dearer than that.
- The real charge comes back in the X-Treg-Cost-Micro header and is what the ledger records.
- If Treg doesn't report a charge, the meter records the most it could have been.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from .keys import get_key, redact

BASE = "https://treg.to/call/"


class TregError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(f"Treg {status}: {message}")


class NoTregKey(Exception):
    pass


def available() -> bool:
    return bool(get_key("TREG_TOKEN"))


def call(ctx, endpoint: str, params: dict, *, method: str = "GET", units: float = 1, step: str = "find",
         trigger: str | None = None, base: str | None = None, timeout: float = 90,
         headers: dict | None = None) -> dict:
    """Run one Treg catalog tool. GET sends params as the query string; POST sends them as a JSON body.

    Returns the provider's answer (parsed JSON) plus '_treg' = {cost_usd, empty}.
    """
    token = get_key("TREG_TOKEN")
    if not token:
        raise NoTregKey("No Treg key: add it in /setup (TREG_TOKEN).")
    url = (base or BASE) + endpoint
    with ctx.meter.charge("treg", endpoint, units=units, step=step, trigger=trigger) as c:
        extra = headers or {}
        headers = {**extra, "X-Treg-Token": token, "X-Treg-Route-Max-Cost": f"{c.planned:.6f}",
                   "User-Agent": "triggerleads/0.1", "Accept": "application/json"}
        data = None
        if method == "GET":
            q = {k: (str(v).lower() if isinstance(v, bool) else v) for k, v in params.items() if v is not None}
            if q:
                url += "?" + urllib.parse.urlencode(q)
        else:
            data = json.dumps(params).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                c.actual = _cost(r.headers)
                body = r.read().decode("utf-8", "ignore")
                empty = r.headers.get("X-Treg-Result-State") == "empty"
                served_by = r.headers.get("X-Treg-Served-By")
        except urllib.error.HTTPError as e:
            cost = _cost(e.headers)
            # Treg's own refusals (no balance, bad request, not allowed) happen before anything is charged
            c.actual = cost if cost is not None else 0.0
            msg = e.read().decode("utf-8", "ignore")[:300]
            raise TregError(e.code, redact(msg)) from None
        try:
            out = json.loads(body) if body.strip() else {}
        except json.JSONDecodeError:
            out = {"raw": body[:2000]}
        if not isinstance(out, dict):
            out = {"data": out}
        out["_treg"] = {**(out.get("_treg") or {}), "cost_usd": c.actual, "empty": empty, "served_by": served_by}
        return out


def _cost(headers) -> float | None:
    v = headers.get("X-Treg-Cost-Micro") if headers else None
    try:
        return int(v) / 1_000_000 if v is not None else None
    except ValueError:
        return None


def find_list(obj, keys=("items", "posts", "elements", "profiles", "results", "data", "tweets")) -> list:
    """Providers wrap their rows differently (output.data.items, elements, posts...). Find the row list."""
    if isinstance(obj, list):
        return obj
    if not isinstance(obj, dict):
        return []
    for k in keys:
        v = obj.get(k)
        if isinstance(v, list) and (not v or isinstance(v[0], dict)):
            return v
    for k in ("output", "data", "result"):
        if isinstance(obj.get(k), (dict, list)):
            found = find_list(obj[k], keys)
            if found:
                return found
    return []

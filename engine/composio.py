"""Google Sheets through the user's own Composio account. Free tool calls.

Two kinds of Composio key work, and the key itself says which one it is:
  ck_...  a Composio Connect key (the consumer app, the same account as the Composio connector in
          Claude). Calls go to Composio Connect's MCP address, connect.composio.dev/mcp.
  other   a developer project key (Composio dashboard, API keys). Calls go to the REST API v3.1.

Either way the user's Google Sheets connection is found once and saved in their profile, with its
email so they can see which Google account gets the leads. The key is never printed or logged.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from .keys import get_key, redact

BASE = "https://backend.composio.dev/api/v3.1/"
CONNECT = "https://connect.composio.dev/mcp"
UA = "triggerleads/0.1"


class ComposioError(Exception):
    pass


def available() -> bool:
    return bool(get_key("COMPOSIO_API_KEY"))


def _key() -> str:
    key = get_key("COMPOSIO_API_KEY")
    if not key:
        raise ComposioError("There is no Composio key. Add COMPOSIO_API_KEY with /triggerleads:setup.")
    return key


def is_connect_key(key: str | None) -> bool:
    """Pure: Composio Connect (consumer) keys start with ck_."""
    return bool(key) and key.startswith("ck_")


# ---- developer key: REST v3.1 ------------------------------------------------------------------
def _req(method: str, path: str, body: dict | None = None, query: dict | None = None, base: str | None = None,
         timeout: float = 60) -> dict:
    key = _key()
    url = (base or BASE) + path + ("?" + urllib.parse.urlencode(query, doseq=True) if query else "")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "x-api-key": key, "Content-Type": "application/json", "Accept": "application/json", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "ignore") or "{}")
    except urllib.error.HTTPError as e:
        msg = e.read().decode("utf-8", "ignore")[:400]
        try:
            err = json.loads(msg).get("error") or {}
            msg = err.get("message") or msg
            if err.get("suggested_fix"):
                msg += f" ({err['suggested_fix']})"
        except (ValueError, AttributeError):
            pass
        raise ComposioError(f"Composio {e.code}: {redact(str(msg))}") from None


# ---- Connect key: MCP over HTTP ----------------------------------------------------------------
def parse_mcp(text: str, want_id: int) -> dict:
    """Pure: the JSON-RPC answer with this id, from a plain JSON or an event-stream body."""
    for line in text.splitlines():
        if line.startswith("data:"):
            try:
                d = json.loads(line[5:].strip())
            except ValueError:
                continue
            if d.get("id") == want_id:
                return d
    try:
        return json.loads(text)
    except ValueError:
        raise ComposioError("Composio Connect gave an answer we could not read.") from None


def _mcp(tool: str, arguments: dict, url: str | None = None, timeout: float = 120) -> dict:
    """Call one Composio Connect meta tool; returns its JSON answer (the text content, parsed)."""
    key = _key()
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    req = urllib.request.Request(url or CONNECT, data=json.dumps(body).encode(), method="POST", headers={
        "x-consumer-api-key": key, "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            text = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        msg = e.read().decode("utf-8", "ignore")[:300]
        if e.code in (401, 403):
            msg = "the Composio key was not accepted. Check it in /setup."
        raise ComposioError(f"Composio {e.code}: {redact(msg)}") from None
    except urllib.error.URLError as e:
        raise ComposioError(f"Could not reach Composio: {e.reason}") from None
    ans = parse_mcp(text, 1)
    if ans.get("error"):
        raise ComposioError(f"Composio: {redact(str(ans['error'].get('message') or ans['error']))[:300]}")
    content = (ans.get("result") or {}).get("content") or []
    raw = next((c.get("text") for c in content if c.get("type") == "text"), "") or "{}"
    try:
        return json.loads(raw)
    except ValueError:
        raise ComposioError(f"Composio: {redact(raw)[:300]}") from None


# ---- both ----------------------------------------------------------------------------------------
def sheets_accounts(base: str | None = None, url: str | None = None) -> list[dict]:
    """The user's active Google Sheets connections: [{id, email, default}]."""
    if is_connect_key(get_key("COMPOSIO_API_KEY")):
        res = _mcp("COMPOSIO_MANAGE_CONNECTIONS", {"toolkits": [{"name": "googlesheets", "action": "list"}]}, url)
        accts = (((res.get("data") or {}).get("results") or {}).get("googlesheets") or {}).get("accounts") or []
        return [{"id": a["id"], "email": (a.get("user_info") or {}).get("email"), "default": bool(a.get("is_default"))}
                for a in accts if str(a.get("status", "")).lower() == "active"]
    res = _req("GET", "connected_accounts", query={"toolkit_slugs": "googlesheets", "statuses": "ACTIVE"}, base=base)
    return [{"id": i["id"], "email": None, "default": False} for i in res.get("items", [])
            if i.get("status") == "ACTIVE" and not i.get("is_disabled")
            and ((i.get("toolkit") or {}).get("slug", "googlesheets") == "googlesheets")]


def pick_account(accounts: list[dict], prefer: str | None = None) -> dict:
    """Pure: the connection to use. A named one (id or email) must exist; else the default; else the first."""
    if not accounts:
        raise ComposioError("No active Google Sheets connection in your Composio account. "
                            "Connect Google Sheets in Composio, then run setup again.")
    if prefer:
        p = prefer.strip().lower()
        for a in accounts:
            if a["id"].lower() == p or (a.get("email") or "").lower() == p:
                return a
        raise ComposioError(f"No Google Sheets connection matches '{prefer}'. Connected: "
                            + ", ".join(f"{a['id']} ({a.get('email') or 'no email shown'})" for a in accounts))
    return next((a for a in accounts if a.get("default")), accounts[0])


def find_sheets_account(base: str | None = None, prefer: str | None = None, url: str | None = None) -> dict:
    """{id, email, default, choices}: the Google Sheets connection to write with."""
    accts = sheets_accounts(base=base, url=url)
    # one Google account can be connected twice; count the accounts, not the connections
    return {**pick_account(accts, prefer), "choices": len({a.get("email") or a["id"] for a in accts})}


def find_key(obj, names: tuple[str, ...]):
    """Pure: the first value under any of these keys, anywhere in a nested answer."""
    if isinstance(obj, dict):
        for n in names:
            if obj.get(n) not in (None, ""):
                return obj[n]
        for v in obj.values():
            found = find_key(v, names)
            if found not in (None, ""):
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = find_key(v, names)
            if found not in (None, ""):
                return found
    return None


class ComposioSheets:
    """engine.sheet.Writer over Composio's Google Sheets tools."""

    def __init__(self, account_id: str, meter=None, base: str | None = None, url: str | None = None):
        self.account_id, self.meter, self.base, self.url = account_id, meter, base, url

    def _execute(self, slug: str, arguments: dict) -> dict:
        """{successful, data, error} for one tool, whichever kind of key the user has."""
        if not is_connect_key(get_key("COMPOSIO_API_KEY")):
            return _req("POST", f"tools/execute/{slug}", {"connected_account_id": self.account_id,
                                                          "version": "latest", "arguments": arguments}, base=self.base)
        res = _mcp("COMPOSIO_MULTI_EXECUTE_TOOL", {
            "tools": [{"tool_slug": slug, "arguments": arguments, "account": self.account_id}],
            "sync_response_to_workbench": False, "thought": "TriggerLeads sheet update"}, self.url)
        results = (res.get("data") or {}).get("results") or []
        if not results:
            return {"successful": False, "error": res.get("error") or "no answer"}
        one = results[0]
        if one.get("error"):
            return {"successful": False, "error": one["error"]}
        return one.get("response") or {"successful": False, "error": "no answer"}

    def run(self, slug: str, arguments: dict) -> dict:
        res = self._execute(slug, arguments)
        if self.meter is not None:
            self.meter.count_free("composio", "googlesheets")
        if not res.get("successful", False):
            raise ComposioError(f"{slug} failed: {redact(str(res.get('error') or 'no reason given'))[:300]}")
        return res.get("data") or {}

    def create(self, title: str) -> tuple[str, str]:
        d = self.run("GOOGLESHEETS_CREATE_GOOGLE_SHEET1", {"title": title})
        sid = find_key(d, ("spreadsheetId", "spreadsheet_id", "id"))
        if not sid:
            raise ComposioError("Composio made the sheet, but it did not send back the sheet ID.")
        # a clean link: Google's own one can carry the account's user number (?ouid=...)
        return sid, f"https://docs.google.com/spreadsheets/d/{sid}/edit"

    def tabs(self, sheet_id: str) -> list[str]:
        d = self.run("GOOGLESHEETS_GET_SHEET_NAMES", {"spreadsheet_id": sheet_id})
        names = find_key(d, ("sheet_names", "sheetNames"))
        if names is None:  # fall back to spreadsheet info
            sheets = find_key(d, ("sheets",)) or []
            names = [s.get("properties", {}).get("title") if isinstance(s, dict) else s for s in sheets]
        return [n for n in names if n]

    def add_tab(self, sheet_id: str, title: str) -> None:
        self.run("GOOGLESHEETS_ADD_SHEET", {"spreadsheet_id": sheet_id, "title": title, "force_unique": False,
                                            "properties": {"gridProperties": {"frozenRowCount": 1}}})

    def delete_tab(self, sheet_id: str, title: str) -> bool:
        """Remove one tab by its title (used only for the empty 'Sheet1' a new sheet comes with)."""
        d = self.run("GOOGLESHEETS_GET_SPREADSHEET_INFO", {"spreadsheet_id": sheet_id,
                                                           "fields": "sheets.properties(sheetId,title)"})
        for s in find_key(d, ("sheets",)) or []:
            props = (s or {}).get("properties") or {}
            if props.get("title") == title and props.get("sheetId") is not None:
                self.run("GOOGLESHEETS_DELETE_SHEET", {"spreadsheetId": sheet_id, "sheetId": int(props["sheetId"])})
                return True
        return False

    def read(self, sheet_id: str, a1: str) -> list[list[str]]:
        d = self.run("GOOGLESHEETS_BATCH_GET", {"spreadsheet_id": sheet_id, "ranges": [a1]})
        vr = find_key(d, ("valueRanges", "value_ranges")) or []
        if vr and isinstance(vr, list):
            return vr[0].get("values") or []
        return find_key(d, ("values",)) or []

    def write(self, sheet_id: str, a1: str, rows: list[list]) -> None:
        self.run("GOOGLESHEETS_VALUES_UPDATE", {"spreadsheet_id": sheet_id, "range": a1, "values": rows,
                                                "value_input_option": "RAW", "major_dimension": "ROWS"})

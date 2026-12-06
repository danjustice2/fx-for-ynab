"""YNAB HTTP client and ECB rates. The only module that touches the network."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request

YNAB_API = "https://api.ynab.com/v1"
FX_API = "https://api.frankfurter.app"


class YnabError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class Ynab:
    """Thin YNAB v1 client. One instance per token."""

    def __init__(self, token: str, timeout: int = 60):
        self.token = token.strip().removeprefix("Bearer ").strip()
        self.timeout = timeout

    def call(self, method: str, path: str, payload: dict | None = None) -> dict:
        hdrs = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode()
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(YNAB_API + path, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            body = e.read()
            try:
                detail = json.loads(body).get("error", {}).get("detail") or body[:200]
            except ValueError:
                detail = body.decode("utf-8", "replace")[:200]
            if e.code == 401:
                raise YnabError("YNAB rejected the token (401) - check it in Settings", 401) from e
            raise YnabError(f"YNAB {method} {path} -> HTTP {e.code}: {detail}", e.code) from e
        except urllib.error.URLError as e:
            raise YnabError(f"YNAB unreachable: {e.reason}") from e

    # ---------------------------------------------------------------- reading

    def plans(self) -> list[dict]:
        return self.call("GET", "/plans").get("data", {}).get("plans", [])

    def plan(self, plan_id: str) -> dict:
        return self.call("GET", f"/plans/{plan_id}").get("data", {}).get("plan", {})

    def base_currency(self, plan_id: str, default: str = "DKK") -> str:
        try:
            fmt = self.plan(plan_id).get("currency_format") or {}
            return (fmt.get("iso_code") or default).upper()
        except YnabError:
            return default

    def accounts(self, plan_id: str) -> list[dict]:
        return self.call("GET", f"/plans/{plan_id}/accounts").get("data", {}).get("accounts", [])

    def categories(self, plan_id: str) -> list[dict]:
        data = self.call("GET", f"/plans/{plan_id}/categories").get("data", {})
        groups = {g["id"]: g.get("name", "") for g in data.get("category_groups", [])}
        out = []
        for c in data.get("categories", []):
            out.append({"id": c["id"], "name": c.get("name", ""),
                        "group": groups.get(c.get("category_group_id"), ""),
                        "hidden": bool(c.get("hidden"))})
        return out

    def transactions(self, plan_id: str, account_id: str, since: str | None = None) -> list[dict]:
        path = f"/plans/{plan_id}/accounts/{account_id}/transactions"
        if since:
            path += "?since_date=" + urllib.parse.quote(since)
        data = self.call("GET", path).get("data", {}).get("transactions", [])
        return [t for t in data if not t.get("deleted")]

    # ---------------------------------------------------------------- writing

    def update_transaction(self, plan_id: str, txn_id: str, fields: dict) -> dict:
        return self.call("PUT", f"/plans/{plan_id}/transactions/{txn_id}",
                         {"transaction": fields})


# ---------------------------------------------------------------- rates

_rate_cache: dict[tuple, tuple[float, str, dict]] = {}
RATE_TTL = 3600


def rates(base: str, symbols: str | None = None, on: str | None = None) -> tuple[str, dict]:
    """ECB reference rates through Frankfurter. Cached for an hour."""
    key = (base.upper(), (symbols or "").upper(), on or "latest")
    hit = _rate_cache.get(key)
    if hit and time.time() - hit[0] < RATE_TTL:
        return hit[1], hit[2]
    path = f"/{on}" if on else "/latest"
    q = f"?from={base.upper()}"
    if symbols:
        q += "&to=" + symbols.upper()
    req = urllib.request.Request(FX_API + path + q, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise YnabError(f"rate API HTTP {e.code}: {e.read()[:200]!r}", e.code) from e
    except (urllib.error.URLError, ValueError) as e:
        raise YnabError(f"rate API unreachable: {e}") from e
    day, table = data.get("date", ""), data.get("rates", {})
    _rate_cache[key] = (time.time(), day, table)
    return day, table


def currencies() -> dict[str, str]:
    """Currency code -> name, from the rate provider. Cached for a day."""
    key = ("__currencies__", "", "")
    hit = _rate_cache.get(key)
    if hit and time.time() - hit[0] < 86400:
        return hit[2]
    req = urllib.request.Request(FX_API + "/currencies", headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            table = json.loads(r.read())
    except (urllib.error.URLError, ValueError):
        table = {"USD": "United States Dollar", "EUR": "Euro", "GBP": "British Pound",
                 "SEK": "Swedish Krona", "NOK": "Norwegian Krone", "CHF": "Swiss Franc"}
    _rate_cache[key] = (time.time(), "", table)
    return table

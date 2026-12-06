"""YNAB HTTP client and ECB rates. The only module that touches the network."""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

YNAB_API = "https://api.ynab.com/v1"
# ECB reference rates. frankfurter.app now 301s here; call the new host directly
# instead of paying a redirect on every rate lookup.
FX_API = "https://api.frankfurter.dev/v1"
# Broad daily market rates, no key, for the currencies the ECB does not publish.
# MIT-licensed: github.com/fawazahmed0/currency-api
MARKET_API = "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1"

# ISO 4217 fiat codes. The market feed also carries crypto tokens ("1inch",
# "aave", "doge"); a picker full of those is worse than a picker missing the
# odd exotic currency, so its list is filtered through this.
FIAT_CODES = set("""
AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BOV
BRL BSD BTN BWP BYN BZD CAD CDF CHE CHF CHW CLF CLP CNY COP COU CRC CUC CUP CVE
CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD
HNL HRK HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD
KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN
MXV MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD
RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SLL SOS SRD SSP STN SVC SYP SZL THB TJS
TMT TND TOP TRY TTD TWD TZS UAH UGX USD USN UYI UYU UYW UZS VED VES VND VUV WST
XAF XAG XAU XBA XBB XBC XBD XCD XCG XDR XOF XPD XPF XPT XSU XTS XUA XXX YER ZAR
ZMW ZWG
""".split())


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

    def categories(self, plan_id: str, include_internal: bool = False) -> list[dict]:
        """Categories grouped as YNAB returns them.

        The v1 response has no flat `categories` array: every category lives
        inside its group's `categories`. Reading a top-level list was why the
        fee-category picker came up empty. Internal groups (Inflow: Ready to
        Assign, Deferred Income) are not real budget categories, so they are
        excluded unless asked for.
        """
        data = self.call("GET", f"/plans/{plan_id}/categories").get("data", {})
        out = []
        for g in data.get("category_groups") or []:
            if g.get("deleted"):
                continue
            if g.get("internal") and not include_internal:
                continue
            for c in g.get("categories") or []:
                if c.get("deleted"):
                    continue
                out.append({"id": c["id"], "name": c.get("name", ""),
                            "group": g.get("name", ""),
                            "hidden": bool(c.get("hidden")) or bool(g.get("hidden"))})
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
# Both feeds publish once per business day (ECB around 16:00 CET), so an hourly
# refresh is 24x more traffic than the data can change. 12 hours keeps a rate
# never older than about a day while staying polite; the lock stops gunicorn's
# threads from all fetching the same pair at once after a restart.
RATE_TTL = 12 * 3600
_rate_lock = threading.Lock()
log = logging.getLogger(__name__)

# The web app installs a hook so a degraded feed becomes a visible notice
# instead of a line in `docker logs` that nobody reads.
_warn_hook = None


def set_warn_hook(fn) -> None:
    global _warn_hook
    _warn_hook = fn


def _warn(message: str, detail: str = "") -> None:
    log.warning("%s", message)
    if _warn_hook:
        try:
            _warn_hook(message, detail)
        except Exception:                  # a broken hook must not break a rate
            log.exception("warn hook failed")


def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def ecb_currencies() -> dict[str, str]:
    """The currencies the ECB publishes (code -> name). Cached for a day."""
    key = ("__ecb_currencies__", "", "")
    hit = _rate_cache.get(key)
    if hit and time.time() - hit[0] < 86400:
        return hit[2]
    try:
        table = _get_json(FX_API + "/currencies")
    except (urllib.error.URLError, ValueError):
        table = {"USD": "United States Dollar", "EUR": "Euro", "GBP": "British Pound",
                 "SEK": "Swedish Krona", "NOK": "Norwegian Krone", "CHF": "Swiss Franc",
                 "DKK": "Danish Krone", "JPY": "Japanese Yen", "CAD": "Canadian Dollar"}
    _rate_cache[key] = (time.time(), "", table)
    return table


def currencies() -> dict[str, str]:
    """Every currency this app can convert between: ECB set plus the fiat
    currencies the market feed carries. Cached for a day."""
    key = ("__currencies__", "", "")
    hit = _rate_cache.get(key)
    if hit and time.time() - hit[0] < 86400:
        return hit[2]
    table = dict(ecb_currencies())
    try:
        raw = _get_json(MARKET_API + "/currencies.json")
    except (urllib.error.URLError, ValueError):
        raw = {}
    for code, name in raw.items():
        code = code.upper()
        if code in FIAT_CODES and code not in table:
            table[code] = name
    _rate_cache[key] = (time.time(), "", table)
    return table


def rates(base: str, symbols: str | None = None, on: str | None = None) -> tuple[str, dict]:
    """ECB reference rates for one base. Cached for RATE_TTL."""
    key = ("table", base.upper(), (symbols or "").upper(), on or "latest")
    hit = _rate_cache.get(key)
    if hit and time.time() - hit[0] < RATE_TTL:
        return hit[1], hit[2]
    path = f"/{on}" if on else "/latest"
    q = f"?base={base.upper()}"
    if symbols:
        q += "&symbols=" + symbols.upper()
    try:
        data = _get_json(FX_API + path + q)
    except urllib.error.HTTPError as e:
        raise YnabError(f"rate API HTTP {e.code}: {e.read()[:200]!r}", e.code) from e
    except (urllib.error.URLError, ValueError) as e:
        raise YnabError(f"rate API unreachable: {e}") from e
    day, table = data.get("date", ""), data.get("rates", {})
    _rate_cache[key] = (time.time(), day, table)
    return day, table


def rate_for(currency: str, base: str) -> tuple[float, str, str]:
    """How much `base` one unit of `currency` is worth, plus the date and source.

    ECB reference rates when the pair is published, otherwise the daily market
    feed. The direction is deliberately "base per one unit of the account
    currency" - asking the other way round returns ~0.14 for USD/DKK and every
    amount lands ~48x too small.
    """
    cur, bse = currency.upper(), base.upper()
    key = ("pair", cur, bse, "")
    hit = _rate_cache.get(key)
    if hit and time.time() - hit[0] < RATE_TTL:
        return hit[2]["rate"], hit[1], hit[2]["source"]
    with _rate_lock:                       # one fetch per pair, even with 8 threads
        hit = _rate_cache.get(key)
        if hit and time.time() - hit[0] < RATE_TTL:
            return hit[2]["rate"], hit[1], hit[2]["source"]
        try:
            rate, day, source = _fetch_pair(cur, bse)
        except YnabError as e:
            if hit:
                # a publisher outage should not break a conversion that worked
                # an hour ago; the preview shows the older rate date
                _warn(f"Rate feed unreachable - using the {cur}/{bse} rate from {hit[1]}",
                      str(e))
                return hit[2]["rate"], hit[1], hit[2]["source"]
            raise
        out = {"rate": rate, "source": source}
        _rate_cache[key] = (time.time(), day, out)
        return rate, day, source


def rate_series(currency: str, base: str, start: str, end: str) -> tuple[dict[str, float], str]:
    """ECB rates for every published business day in [start, end].

    One request for the whole span, because a year of transactions is one call
    rather than one per transaction. Historical rates never change, so there is
    no TTL. A pair the ECB does not publish returns {} and the caller falls back
    to a current rate rather than failing the conversion.
    """
    cur, bse = currency.upper(), base.upper()
    if not start or not end or start > end:
        return {}, ""
    key = ("series", cur, bse, start, end)
    hit = _rate_cache.get(key)
    if hit:
        return hit[2]["rates"], hit[2]["source"]
    try:
        data = _get_json(f"{FX_API}/{start}..{end}?base={cur}&symbols={bse}")
    except (urllib.error.HTTPError, urllib.error.URLError, ValueError) as e:
        log.warning("no %s/%s series for %s..%s: %s", cur, bse, start, end, e)
        return {}, ""
    out: dict[str, float] = {}
    for day, table in (data.get("rates") or {}).items():
        value = (table or {}).get(bse)
        if value:
            out[day] = float(value)
    source = "ECB" if out else ""
    _rate_cache[key] = (time.time(), "", {"rates": out, "source": source})
    return out, source


def _fetch_pair(cur: str, bse: str) -> tuple[float, str, str]:
    """ECB first, market feed for the pairs the ECB does not publish."""
    try:
        day, table = rates(cur, bse)
        rate = table.get(bse)
        if rate:
            return float(rate), day, "ECB"
    except YnabError as e:
        log.warning("ECB has no usable %s/%s rate: %s", cur, bse, e)
    try:
        data = _get_json(f"{MARKET_API}/currencies/{cur.lower()}.json")
        rate = (data.get(cur.lower()) or {}).get(bse.lower())
    except (urllib.error.URLError, ValueError) as e:
        raise YnabError(f"no {cur}/{bse} rate available ({e})") from e
    if not rate:
        raise YnabError(f"no {cur}/{bse} rate available")
    return float(rate), data.get("date", ""), "market"

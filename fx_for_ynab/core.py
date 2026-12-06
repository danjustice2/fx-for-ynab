"""The conversion rules. Pure functions plus one orchestrator both the CLI and
the web app use, so there is exactly one implementation of "what gets converted".
"""
from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field

from . import api

# Existing conversions in a budget carry memos like
#   "301.01 USD (FX rate: 6.4214)"  with the amount already in the budget currency.
# Adopting that exact shape means an old conversion is never converted twice.
# rmillan's app writes "(FX rate: 6.8842)" and older budgets carry the
# deprecated "(CX rate: …)". Recognising both is what makes this a drop-in
# replacement: a budget it already converted is left completely alone.
FX_MARK = re.compile(r"\((?:FX|CX) rate:\s*[0-9.]+\)")
FX_SKIP_PATH = re.compile(r"reconcil|starting balance|balance adjustment", re.I)
FX_FEE_RE = re.compile(r"fee[:=]\s*(-?[0-9]+(?:[.,][0-9]+)?)", re.I)


# ---------------------------------------------------------------- config shape

def entry_currency(entry) -> str:
    """config accounts values are "USD" or {"currency": "USD", ...}."""
    if isinstance(entry, str):
        return entry.upper()
    if isinstance(entry, dict):
        return str(entry.get("currency") or "").upper()
    return ""


def entry_meta(entry) -> dict:
    return entry if isinstance(entry, dict) else {}


def account_map(entries: dict) -> dict[str, str]:
    """id -> currency for one budget's configured accounts.

    Transfers only ever point at accounts in the same budget, so this map must
    be scoped per budget or a DKK account in budget A would look like a
    cross-currency target for an account in budget B.
    """
    out = {}
    for acc_id, entry in (entries or {}).items():
        cur = entry_currency(entry)
        if cur:
            out[acc_id] = cur
    return out


def budgets(cfg: dict) -> dict[str, dict]:
    return cfg.get("budgets") or {}


@dataclass
class AccountRef:
    plan_id: str
    plan_name: str
    base: str
    fee_category_id: str | None
    account_id: str
    entry: dict

    @property
    def currency(self) -> str:
        return entry_currency(self.entry)

    @property
    def meta(self) -> dict:
        return entry_meta(self.entry)


def all_accounts(cfg: dict) -> list[AccountRef]:
    """Every configured account, budget by budget."""
    out: list[AccountRef] = []
    for plan_id, b in budgets(cfg).items():
        for acc_id, entry in (b.get("accounts") or {}).items():
            out.append(AccountRef(plan_id=plan_id, plan_name=b.get("name", ""),
                                  base=(b.get("base") or "DKK").upper(),
                                  fee_category_id=b.get("fee_category_id"),
                                  account_id=acc_id, entry=entry))
    return out


def find_account(cfg: dict, account_id: str) -> AccountRef | None:
    return next((a for a in all_accounts(cfg) if a.account_id == account_id), None)


# ---------------------------------------------------------------- rules

def fx_converted(t: dict) -> bool:
    return bool(FX_MARK.search(t.get("memo") or ""))


def fx_classify(t: dict, currency: str, accounts: dict, base: str) -> tuple[str, str]:
    """Should this transaction be converted, and if not, why not."""
    memo = t.get("memo") or ""
    # rmillan skipped on the substring "skip", so budgets coming from it can
    # contain "skip", "skipped" or "skip this"; match all of those as words.
    if "(skipped)" in memo.lower() or re.search(r"\bskip(?:ped)?\b", memo, re.I):
        return "skip", "marked skip in the memo"
    if fx_converted(t):
        return "skip", "already converted"
    if FX_SKIP_PATH.search(t.get("payee_name") or ""):
        return "skip", "reconciliation / starting balance"
    other = t.get("transfer_account_id")
    if other:
        other_cur = accounts.get(other, base)
        if other_cur != currency:
            return "skip", f"transfer to a {other_cur} account"
        return "convert", "transfer inside the same currency"
    if int(t.get("amount") or 0) == 0:
        return "skip", "zero amount"
    return "convert", ""


def fee_from_memo(memo: str | None) -> float | None:
    m = FX_FEE_RE.search(memo or "")
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "."))
    except ValueError:
        return None


def fx_fields(t: dict, rate: float, currency: str, fee: float | None,
              fee_category: str | None) -> dict:
    """The PUT body: converted amount, marker memo, splits in proportion."""
    orig = int(t["amount"])
    new = int(round(orig * rate))
    memo = (t.get("memo") or "").strip()
    mark = f"{orig / 1000:.2f} {currency} (FX rate: {fmt_rate(rate)})"
    fields: dict = {"amount": new, "memo": f"{memo} | {mark}" if memo else mark}

    subs = t.get("subtransactions") or []
    if subs:
        conv, total = [], 0
        for sub in subs:
            amount = int(round(int(sub["amount"]) * rate))
            total += amount
            conv.append({"amount": amount, "category_id": sub.get("category_id"),
                         "memo": sub.get("memo") or ""})
        conv[-1]["amount"] += new - total            # absorb rounding in the last line
        fields["subtransactions"] = conv
    elif fee and t.get("transfer_account_id"):
        fields["fee_note"] = "fee on a transfer: YNAB does not allow splits on transfers"
    elif fee:
        # fee is noted in whole units of the account currency; YNAB amounts are
        # milliunits, so it scales by 1000 before the rate is applied.
        fee_conv = int(round(abs(fee) * 1000 * rate))
        fields["subtransactions"] = [
            {"amount": new - fee_conv,
             "category_id": (t.get("category_ids") or [None])[0], "memo": ""},
            {"amount": fee_conv, "category_id": fee_category,
             "memo": f"fee {abs(fee):g} {currency}"},
        ]
    return fields


def converted_milli(amount: int, rate: float) -> int:
    return int(round(amount * rate))


def fmt_rate(rate: float) -> str:
    """Enough digits to be truthful at both ends of the range.

    Four decimals is right for 1 USD = 6.8842 DKK, and wrong for 1 JPY = 0.0453
    DKK or 1 NGN = 0.005 DKK, where it would throw away most of the rate.
    """
    if rate >= 1:
        return f"{rate:.4f}"
    return f"{rate:.10f}".rstrip("0")


def _rate_on(series: dict[str, float], keys: list[str], on: str,
             fallback: float, fallback_day: str) -> tuple[float, str]:
    """The rate for one transaction date: exact, else the last published day
    before it (weekends and holidays), else the current rate."""
    if not series:
        return fallback, fallback_day
    if on in series:
        return series[on], on
    i = bisect.bisect_right(keys, on)
    if i:
        day = keys[i - 1]
        return series[day], day
    return fallback, fallback_day


# ---------------------------------------------------------------- orchestrator

@dataclass
class Row:
    transaction: dict
    action: str
    reason: str
    converted: int | None = None
    fee: float | None = None
    rate: float | None = None
    rate_date: str | None = None


@dataclass
class Preview:
    account_id: str
    currency: str
    base: str
    rate: float
    rate_date: str
    source: str = "ECB"
    # True when rows carry the ECB rate for their own transaction date rather
    # than one current rate for all of them
    date_accurate: bool = False
    rows: list[Row] = field(default_factory=list)

    @property
    def todo(self) -> list[Row]:
        return [r for r in self.rows if r.action == "convert"]

    @property
    def skipped(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in self.rows:
            if r.action == "skip":
                out[r.reason] = out.get(r.reason, 0) + 1
        return dict(sorted(out.items(), key=lambda kv: -kv[1]))

    @property
    def total_converted(self) -> int:
        return sum(r.converted or 0 for r in self.todo)


def preview(ynab: api.Ynab, plan_id: str, account_id: str, currency: str,
            base: str, accounts: dict[str, str], since: str | None = None,
            fee_category: str | None = None) -> Preview:
    """Read-only: what would change, without writing anything."""
    currency = currency.upper()
    accounts = dict(accounts)
    accounts.setdefault(account_id, currency)        # classify against itself
    # "1 USD = ? DKK": base units per one unit of the account currency. Asking
    # the other way round (DKK -> USD) yields 0.14 and every amount comes out
    # ~48x too small. rate_for falls back to the market feed off the ECB list.
    rate, day, source = api.rate_for(currency, base)
    if not rate:
        raise api.YnabError(f"no {currency}/{base} rate available")
    pv = Preview(account_id=account_id, currency=currency, base=base.upper(),
                 rate=float(rate), rate_date=day, source=source)
    for t in ynab.transactions(plan_id, account_id, since):
        action, why = fx_classify(t, currency, accounts, base.upper())
        fee = fee_from_memo(t.get("memo")) if action == "convert" else None
        pv.rows.append(Row(transaction=t, action=action, reason=why, fee=fee))

    # A transaction converted at today's rate is wrong for anything old: 2025's
    # rate is not 2026's. Ask the ECB for the span once, then give each row the
    # rate of its own date. Currencies outside the ECB set have no history, so
    # they keep the current rate and the preview says so.
    dates = sorted({str(r.transaction.get("date") or "") for r in pv.rows
                    if r.action == "convert" and r.transaction.get("date")})
    series: dict[str, float] = {}
    if dates and source == "ECB":
        series, _ = api.rate_series(currency, pv.base, dates[0], dates[-1])
    pv.date_accurate = bool(series)
    keys = sorted(series)
    for r in pv.rows:
        if r.action != "convert":
            continue
        r.rate, r.rate_date = _rate_on(series, keys, str(r.transaction.get("date") or ""),
                                       float(rate), day)
        r.converted = converted_milli(int(r.transaction.get("amount") or 0), r.rate)
    return pv


def apply(ynab: api.Ynab, plan_id: str, account_id: str, currency: str, base: str,
          accounts: dict[str, str], rate: float, rate_date: str,
          fee_category: str | None = None, since: str | None = None,
          rows: list[Row] | None = None) -> dict:
    """Write the conversion. Returns counts and per-transaction errors."""
    if rows is None:
        rows = preview(ynab, plan_id, account_id, currency, base, accounts,
                       since=since, fee_category=fee_category).todo
    else:
        rows = [r for r in rows if r.action == "convert"]
    converted, errors, fees = 0, [], 0
    for row in rows:
        t = row.transaction
        # the row's own date rate when the preview resolved one, otherwise the
        # reference rate that was shown and confirmed
        fields = fx_fields(t, row.rate or rate, currency.upper(), row.fee, fee_category)
        if row.fee:
            fees += 1
        try:
            ynab.update_transaction(plan_id, t["id"], fields)
            converted += 1
        except api.YnabError as e:
            errors.append({"transaction_id": t.get("id"), "payee": t.get("payee_name"),
                           "date": t.get("date"), "error": str(e)})
    return {"converted": converted, "errors": errors, "fees": fees,
            "rate": rate, "rate_date": rate_date}

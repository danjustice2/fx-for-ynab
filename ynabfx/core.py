"""The conversion rules. Pure functions plus one orchestrator both the CLI and
the web app use, so there is exactly one implementation of "what gets converted".
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import api

# Existing conversions in a budget carry memos like
#   "301.01 USD (FX rate: 6.4214)"  with the amount already in the budget currency.
# Adopting that exact shape means an old conversion is never converted twice.
FX_MARK = re.compile(r"\(FX rate:\s*[0-9.]+\)")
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


def account_map(cfg: dict) -> dict[str, str]:
    """id -> currency for every configured account."""
    out = {}
    for acc_id, entry in (cfg.get("accounts") or {}).items():
        cur = entry_currency(entry)
        if cur:
            out[acc_id] = cur
    return out


# ---------------------------------------------------------------- rules

def fx_converted(t: dict) -> bool:
    return bool(FX_MARK.search(t.get("memo") or ""))


def fx_classify(t: dict, currency: str, accounts: dict, base: str) -> tuple[str, str]:
    """Should this transaction be converted, and if not, why not."""
    memo = t.get("memo") or ""
    if "(skipped)" in memo.lower() or re.search(r"\bskip\b", memo, re.I):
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
    mark = f"{orig / 1000:.2f} {currency} (FX rate: {rate:.4f})"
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


# ---------------------------------------------------------------- orchestrator

@dataclass
class Row:
    transaction: dict
    action: str
    reason: str
    converted: int | None = None
    fee: float | None = None


@dataclass
class Preview:
    account_id: str
    currency: str
    base: str
    rate: float
    rate_date: str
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
    # ask for "1 USD = ? DKK", i.e. base units per one unit of the account
    # currency. Asking the other way round (DKK -> USD) yields 0.14 and every
    # amount comes out ~48x too small.
    day, table = api.rates(currency, base)
    rate = table.get(base.upper())
    if not rate:
        raise api.YnabError(f"no {currency}/{base} rate - "
                            f"the ECB list does not carry that currency")
    pv = Preview(account_id=account_id, currency=currency, base=base.upper(),
                 rate=float(rate), rate_date=day)
    for t in ynab.transactions(plan_id, account_id, since):
        action, why = fx_classify(t, currency, accounts, base.upper())
        fee = fee_from_memo(t.get("memo")) if action == "convert" else None
        pv.rows.append(Row(transaction=t, action=action, reason=why, fee=fee,
                           converted=converted_milli(int(t.get("amount") or 0), rate)
                           if action == "convert" else None))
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
        fields = fx_fields(t, rate, currency.upper(), row.fee, fee_category)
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

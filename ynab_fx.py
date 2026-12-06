#!/usr/bin/env python3
"""ynab-fx - keep foreign-currency accounts inside YNAB's single-currency budget.

YNAB gives a budget exactly one currency, so a USD account in a DKK budget has
to be stored in DKK. This tool rewrites those transactions in place and records
what they used to be in the memo, in the shape the budget already uses:

    amount : converted, in the budget currency
    memo   : "301.01 USD (FX rate: 6.4214)"

That memo is also the marker: anything carrying it is left alone, so a
transaction can never be converted twice.

    rates     ECB reference rates (Frankfurter, no key, no quota)
    accounts  YNAB accounts with their ids, for building the config
    plan      what would be converted in one account (read-only)
    apply     convert every configured account (--dry-run writes nothing)

Config lives in ~/.local/state/ynab-fx/config.json (mode 600):

    {"plan_id": "last-used",
     "base": "DKK",
     "accounts": {"<ynab account id>": "USD"},
     "fee_category_id": null}

YNAB API tokens are read from $YNAB_TOKEN, then
~/.local/state/ynab-fx/ynab.token, then ~/.hermes/credentials/ynab.token.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

YNAB_API = "https://api.ynab.com/v1"
FX_API = "https://api.frankfurter.app"          # ECB reference rates, free, no key
STATE = Path(os.environ.get("YNAB_FX_STATE", Path.home() / ".local/state/ynab-fx"))
CONFIG = STATE / "config.json"
LAST_APPLY = STATE / "last-apply.json"
TOKEN_PATHS = [STATE / "ynab.token",
               Path.home() / ".hermes/credentials/ynab.token"]

# Everything the budget's own conversions look like. Adopting that exact shape
# means an old conversion is never converted twice.
FX_MARK = re.compile(r"\(FX rate:\s*[0-9.]+\)")
FX_SKIP_PATH = re.compile(r"reconcil|starting balance|balance adjustment", re.I)
FX_FEE_RE = re.compile(r"fee[:=]\s*(-?[0-9]+(?:[.,][0-9]+)?)", re.I)


# ---------------------------------------------------------------- plumbing

def die(msg: str, code: int = 1) -> None:
    print(f"ynab-fx: {msg}", file=sys.stderr)
    raise SystemExit(code)


def _ensure_state() -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    os.chmod(STATE, 0o700)


# ---------------------------------------------------------------- ynab

def ynab_token() -> str:
    env = (os.environ.get("YNAB_TOKEN") or "").strip()
    if env:
        return env.removeprefix("Bearer ").strip()
    for path in TOKEN_PATHS:
        if path.exists():
            val = path.read_text().strip().removeprefix("Bearer ").strip()
            if val:
                return val
    die(f"no YNAB token: set YNAB_TOKEN or write one to {TOKEN_PATHS[0]}", 4)


def ynab_call(method: str, path: str, payload: dict | None = None) -> tuple[int, object]:
    hdrs = {"Authorization": f"Bearer {ynab_token()}", "Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(YNAB_API + path, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            return e.code, json.loads(body)
        except ValueError:
            return e.code, body.decode("utf-8", "replace")[:400]


def ynab_transactions(plan: str, account_id: str, since: str | None = None) -> list[dict]:
    """Every live transaction YNAB already holds on that account."""
    path = f"/plans/{plan}/accounts/{account_id}/transactions"
    if since:
        path += f"?since_date={since}"
    status, data = ynab_call("GET", path)
    if status != 200:
        die(f"YNAB GET transactions HTTP {status}: {str(data)[:300]}", 2)
    return [t for t in (data.get("data", {}).get("transactions") or []) if not t.get("deleted")]


# ---------------------------------------------------------------- config

def load_config(create: bool = False) -> dict:
    if CONFIG.exists():
        try:
            return json.loads(CONFIG.read_text())
        except ValueError:
            die(f"{CONFIG} is not valid JSON", 2)
    if not create:
        return {}
    cfg = {"plan_id": "last-used", "base": "DKK", "accounts": {}, "fee_category_id": None}
    _ensure_state()
    CONFIG.write_text(json.dumps(cfg, indent=1) + "\n")
    os.chmod(CONFIG, 0o600)
    print(f"wrote {CONFIG} - fill in plan_id and accounts (YNAB account id -> its currency)")
    return cfg


# ---------------------------------------------------------------- rates

def fx_rates(base: str, symbols: str | None = None, on: str | None = None) -> tuple[str, dict]:
    """ECB reference rates for a date (latest by default). No key, no quota."""
    path = f"/{on}" if on else "/latest"
    q = f"?from={base.upper()}"
    if symbols:
        q += f"&to={symbols.upper()}"
    req = urllib.request.Request(FX_API + path + q, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        die(f"rate API HTTP {e.code}: {e.read()[:200]!r}", 2)
    except (urllib.error.URLError, ValueError) as e:
        die(f"rate API unreachable: {e}", 2)
    return data.get("date", ""), data.get("rates", {})


def _converted_milli(amount: int, rate: float) -> int:
    return int(round(amount * rate))


# ---------------------------------------------------------------- conversion

def fx_converted(t: dict) -> bool:
    return bool(FX_MARK.search(t.get("memo") or ""))


def fx_classify(t: dict, currency: str, accounts: dict, base: str) -> tuple[str, str]:
    """Should this transaction be converted, and if not, why not."""
    memo = t.get("memo") or ""
    if "(skipped)" in memo.lower():
        return "skip", "(skipped) in memo"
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


# ---------------------------------------------------------------- commands

def cmd_init(args) -> int:
    load_config(create=True)
    print("next: python3 ynab_fx.py accounts   # to find the ids to map")
    return 0


def cmd_rates(args) -> int:
    day, rates = fx_rates(args.base, args.symbols, args.date)
    print(f"{day}  base {args.base.upper()}")
    for cur, rate in sorted(rates.items()):
        print(f"  1 {args.base.upper()} = {rate:.6f} {cur}   "
              f"(1 {cur} = {1/rate:.4f} {args.base.upper()})")
    return 0


def cmd_accounts(args) -> int:
    plan = args.plan or load_config().get("plan_id") or "last-used"
    status, data = ynab_call("GET", f"/plans/{plan}/accounts")
    if status != 200:
        die(f"YNAB /accounts HTTP {status}: {data}", 2)
    print(f"{'ynab account id':38} {'name':28} {'type':12} {'balance':>12}")
    for a in data.get("data", {}).get("accounts", []):
        print(f"{a['id']:38} {a.get('name', '')[:28]:28} {a.get('type', ''):12} "
              f"{a.get('balance', 0)/1000:>12,.2f}{'  closed' if a.get('closed') else ''}")
    return 0


def cmd_plan(args) -> int:
    """List what would be rewritten in a foreign-currency account. Read-only."""
    cfg = load_config()
    plan = args.plan or cfg.get("plan_id") or "last-used"
    currency = args.currency.upper()
    accounts = dict(cfg.get("accounts") or {})
    accounts.setdefault(args.account, currency)      # classify against itself
    day, rates = fx_rates(args.base, currency, args.date)
    rate = rates.get(currency)
    if not rate:
        die(f"no {currency} rate for base {args.base.upper()}", 2)
    txs = ynab_transactions(plan, args.account, args.since)
    todo, skipped = [], {}
    for t in txs:
        action, why = fx_classify(t, currency, accounts, args.base)
        if action == "skip":
            skipped[why] = skipped.get(why, 0) + 1
            continue
        todo.append(t)
    print(f"account {args.account}: {len(txs)} transactions, {len(txs) - len(todo)} to leave alone, "
          f"{len(todo)} to convert at 1 {currency} = {1/rate:.4f} {args.base.upper()} ({day})")
    total = 0
    for t in sorted(todo, key=lambda x: x.get("date") or ""):
        orig = int(t["amount"])
        conv = _converted_milli(orig, rate)
        total += conv
        print(f"  {t.get('date')} {orig/1000:>12,.2f} {currency} -> "
              f"{conv/1000:>12,.2f} {args.base.upper()}  {(t.get('payee_name') or '')[:34]}")
    for why, n in sorted(skipped.items(), key=lambda kv: -kv[1]):
        print(f"  skipped {n:3}  {why}")
    print(f"  net: {total/1000:,.2f} {args.base.upper()}")
    if args.dry_run:
        print("dry run: nothing written")
    return 0


def cmd_apply(args) -> int:
    cfg = load_config()
    base = (cfg.get("base") or "DKK").upper()
    accounts = cfg.get("accounts") or {}
    if not accounts:
        die(f"no accounts in {CONFIG}: map YNAB account id -> its currency", 2)
    plan = args.plan or cfg.get("plan_id") or "last-used"
    day, rates = fx_rates(base, args.symbols, args.date)
    fee_cat = cfg.get("fee_category_id")

    targets = [(a, c) for a, c in accounts.items() if not args.account or a == args.account]
    if not targets:
        die(f"{args.account} is not in {CONFIG}", 2)
    convert_n = skip_n = fee_n = 0
    skipped: dict[str, int] = {}
    for acc_id, currency in sorted(targets):
        rate = rates.get(currency.upper())
        if not rate:
            print(f"  {acc_id[:8]}: no {currency} rate, skipped account")
            continue
        txs = ynab_transactions(plan, acc_id, args.since)
        actions = []
        for t in txs:
            action, why = fx_classify(t, currency.upper(), accounts, base)
            if action == "skip":
                skip_n += 1
                skipped[why] = skipped.get(why, 0) + 1
                continue
            fee = None
            m = FX_FEE_RE.search(t.get("memo") or "")
            if m:
                fee = float(m.group(1).replace(",", "."))
                fee_n += 1
            actions.append((t, fx_fields(t, rate, currency.upper(), fee, fee_cat), fee))
        convert_n += len(actions)
        print(f"{acc_id[:8]} {currency}: {len(txs)} tx, {len(actions)} to convert "
              f"at 1 {currency} = {1/rate:.4f} {base} ({day})")
        for t, fields, fee in actions[:args.show]:
            flag = f"  [fee {fee:g} split]" if fee else ""
            print(f"   {t.get('date')} {int(t['amount'])/1000:>12,.2f} {currency} -> "
                  f"{fields['amount']/1000:>12,.2f} {base}  "
                  f"{(t.get('payee_name') or '')[:30]}{flag}")
        if args.dry_run:
            continue
        for t, fields, _fee in actions:
            status, resp = ynab_call("PUT", f"/plans/{plan}/transactions/{t['id']}",
                                     {"transaction": fields})
            if status not in (200, 201):
                print(f"   ! {t['id'][:8]} HTTP {status}: {str(resp)[:160]}")
    print(f"\nwould convert {convert_n}, skip {skip_n}"
          + (f", {fee_n} carry a fee note" if fee_n else ""))
    for why, n in sorted(skipped.items(), key=lambda kv: -kv[1]):
        print(f"  skipped {n:3}  {why}")
    if args.dry_run:
        print("dry run: nothing written")
        return 0
    _ensure_state()
    LAST_APPLY.write_text(json.dumps({
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rate_date": day, "rates": {c: r for c, r in rates.items()},
        "converted": convert_n, "skipped": skip_n}, indent=1) + "\n")
    os.chmod(LAST_APPLY, 0o600)
    return 0


def main() -> int:
    p = argparse.ArgumentParser(prog="ynab-fx", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="write a config template")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("accounts", help="list YNAB accounts (ids for the config)")
    s.add_argument("--plan")
    s.set_defaults(fn=cmd_accounts)

    s = sub.add_parser("rates", help="ECB reference rates")
    s.add_argument("--base", default="DKK")
    s.add_argument("--symbols")
    s.add_argument("--date", help="YYYY-MM-DD (default: latest)")
    s.set_defaults(fn=cmd_rates)

    s = sub.add_parser("plan", help="show what would be converted in an account (read-only)")
    s.add_argument("--account", required=True, help="YNAB account id")
    s.add_argument("--currency", required=True, help="the account's own currency, e.g. USD")
    s.add_argument("--base", default="DKK")
    s.add_argument("--plan")
    s.add_argument("--since")
    s.add_argument("--date", help="rate date (default: latest)")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_plan)

    s = sub.add_parser("apply", help="convert every configured foreign account")
    s.add_argument("--plan")
    s.add_argument("--since")
    s.add_argument("--symbols", help="comma-separated currencies (default: all configured)")
    s.add_argument("--date", help="rate date (default: latest)")
    s.add_argument("--account", help="only this YNAB account id")
    s.add_argument("--show", type=int, default=3, help="sample rows per account")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_apply)

    args = p.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())

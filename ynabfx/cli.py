"""Command line interface - the same engine the web app uses.

    python3 ynab_fx.py init | accounts | rates | plan | apply
"""
from __future__ import annotations

import argparse
import sys

from . import api, core
from .store import Store


def _client(st: Store) -> api.Ynab:
    tok = st.token()
    if not tok:
        print("ynab-fx: no YNAB token: run `ynab_fx.py init` and set it, "
              "or export YNAB_TOKEN", file=sys.stderr)
        raise SystemExit(4)
    return api.Ynab(tok)


def cmd_init(st: Store, args) -> int:
    cfg = st.config()
    if cfg.get("plan_id"):
        print(f"config already at {st.config_path} (plan {cfg.get('plan_id')})")
        return 0
    token = (args.token or "").strip()
    if token:
        api.Ynab(token).plans()              # raises if the token is no good
        st.put_token(token)
    if args.plan:
        st.update_config(plan_id=args.plan)
    print(f"wrote {st.config_path}")
    print("next: ynab_fx.py accounts   # ids to map in accounts{}")
    return 0


def cmd_accounts(st: Store, args) -> int:
    cfg = st.config()
    client = _client(st)
    plan = args.plan or cfg.get("plan_id") or "last-used"
    print(f"{'ynab account id':38} {'name':28} {'type':12} {'balance':>12}")
    for a in client.accounts(plan):
        print(f"{a['id']:38} {a.get('name', '')[:28]:28} {a.get('type', ''):12} "
              f"{a.get('balance', 0)/1000:>12,.2f}{'  closed' if a.get('closed') else ''}")
    print(f"\nbase currency: {client.base_currency(plan)}")
    return 0


def cmd_rates(st: Store, args) -> int:
    day, table = api.rates(args.base, args.symbols, args.date)
    print(f"{day}  base {args.base.upper()}")
    for cur, rate in sorted(table.items()):
        print(f"  1 {args.base.upper()} = {rate:.6f} {cur}   "
              f"(1 {cur} = {1/rate:.4f} {args.base.upper()})")
    return 0


def cmd_plan(st: Store, args) -> int:
    cfg = st.config()
    client = _client(st)
    pv = core.preview(client, args.plan or cfg.get("plan_id") or "last-used",
                      args.account, args.currency, args.base,
                      core.account_map(cfg), since=args.since,
                      fee_category=cfg.get("fee_category_id"))
    print(f"account {args.account}: {len(pv.rows)} transactions, "
          f"{len(pv.rows) - len(pv.todo)} to leave alone, {len(pv.todo)} to convert "
          f"at 1 {pv.currency} = {pv.rate:.4f} {pv.base} "
          f"({pv.source}, {pv.rate_date})")
    for row in sorted(pv.todo, key=lambda r: r.transaction.get("date") or ""):
        t = row.transaction
        print(f"  {t.get('date')} {int(t['amount'])/1000:>12,.2f} {pv.currency} -> "
              f"{(row.converted or 0)/1000:>12,.2f} {pv.base}  {(t.get('payee_name') or '')[:34]}")
    for why, n in pv.skipped.items():
        print(f"  skipped {n:3}  {why}")
    print(f"  net: {pv.total_converted/1000:,.2f} {pv.base}")
    if args.dry_run:
        print("dry run: nothing written")
    return 0


def cmd_apply(st: Store, args) -> int:
    cfg = st.config()
    accounts = core.account_map(cfg)
    if not accounts:
        print(f"ynab-fx: no accounts in {st.config_path}", file=sys.stderr)
        return 2
    client = _client(st)
    plan = args.plan or cfg.get("plan_id") or "last-used"
    base = (cfg.get("base") or args.base or "DKK").upper()
    targets = [(a, c) for a, c in accounts.items() if not args.account or a == args.account]
    if not targets:
        print(f"ynab-fx: {args.account} is not configured", file=sys.stderr)
        return 2
    total_conv = total_skip = total_fee = 0
    for acc_id, currency in sorted(targets):
        meta = core.entry_meta((cfg.get("accounts") or {}).get(acc_id, {}))
        pv = core.preview(client, plan, acc_id, currency, base, accounts,
                          since=args.since or meta.get("since"),
                          fee_category=cfg.get("fee_category_id"))
        print(f"{acc_id[:8]} {currency}: {len(pv.rows)} tx, {len(pv.todo)} to convert "
              f"at 1 {currency} = {pv.rate:.4f} {base} ({pv.source}, {pv.rate_date})")
        for row in pv.todo[:args.show]:
            t = row.transaction
            flag = f"  [fee {row.fee:g} split]" if row.fee else ""
            print(f"   {t.get('date')} {int(t['amount'])/1000:>12,.2f} {currency} -> "
                  f"{(row.converted or 0)/1000:>12,.2f} {base}  {(t.get('payee_name') or '')[:30]}{flag}")
        total_conv += len(pv.todo)
        total_skip += len(pv.rows) - len(pv.todo)
        total_fee += sum(1 for r in pv.todo if r.fee)
        if args.dry_run or not pv.todo:
            continue
        result = core.apply(client, plan, acc_id, currency, base, accounts,
                            pv.rate, pv.rate_date, fee_category=cfg.get("fee_category_id"),
                            rows=pv.todo)
        st.log_run(account_id=acc_id, account_name=acc_id[:8], currency=currency, base=base,
                   rate=pv.rate, rate_date=pv.rate_date, converted=result["converted"],
                   skipped=len(pv.rows) - len(pv.todo), fees=result["fees"],
                   errors=result["errors"], trigger="cli")
        for err in result["errors"]:
            print(f"   ! {err['transaction_id'][:8]} {err['error']}")
    print(f"\nconverted {total_conv if not args.dry_run else 0}, skip {total_skip}"
          + (f", {total_fee} carry a fee note" if total_fee else "")
          + (" (dry run)" if args.dry_run else ""))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="ynab-fx",
        description="Convert foreign-currency YNAB accounts into a single-currency budget.")
    p.add_argument("--data", help="data directory (default: $YNAB_FX_DATA or ~/.local/state/ynab-fx)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="write config; optionally store a token and plan id")
    s.add_argument("--token")
    s.add_argument("--plan")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("accounts", help="list YNAB accounts and the budget currency")
    s.add_argument("--plan")
    s.set_defaults(fn=cmd_accounts)

    s = sub.add_parser("rates", help="ECB reference rates")
    s.add_argument("--base", default="DKK")
    s.add_argument("--symbols")
    s.add_argument("--date", help="YYYY-MM-DD (default: latest)")
    s.set_defaults(fn=cmd_rates)

    s = sub.add_parser("plan", help="show what would be converted in one account (read-only)")
    s.add_argument("--account", required=True, help="YNAB account id")
    s.add_argument("--currency", required=True, help="the account's own currency, e.g. USD")
    s.add_argument("--base", default="DKK")
    s.add_argument("--plan")
    s.add_argument("--since")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_plan)

    s = sub.add_parser("apply", help="convert every configured account")
    s.add_argument("--plan")
    s.add_argument("--base", default="DKK")
    s.add_argument("--since")
    s.add_argument("--account", help="only this YNAB account id")
    s.add_argument("--show", type=int, default=3, help="sample rows per account")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_apply)

    args = p.parse_args(argv)
    st = Store(args.data) if args.data else Store()
    return args.fn(st, args)

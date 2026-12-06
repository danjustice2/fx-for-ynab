"""Command line interface - the same engine the web app uses.

    python3 ratefold_for_ynab.py init | accounts | rates | plan | apply

Budgets live in config under `budgets`, the same shape the web UI writes, so a
setup done in the browser can be scripted afterwards and vice versa.
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys

from . import api, autostart, core
from . import secrets as sealing
from .store import Store


def _client(st: Store) -> api.Ynab:
    tok = (os.environ.get("YNAB_TOKEN") or "").strip().removeprefix("Bearer ").strip()
    if not tok and st.is_sealed:
        pw = os.environ.get("YNAB_FX_PASSWORD") or getpass.getpass("ratefold-for-ynab password: ")
        try:
            tok = st.unseal_token(pw)
        except sealing.BadPassword as e:
            print(f"ratefold-for-ynab: {e}", file=sys.stderr)
            raise SystemExit(4) from e
    tok = tok or st.token()
    if not tok:
        print("ratefold-for-ynab: no YNAB token: run `ratefold-for-ynab init --token <pat>` or export "
              "YNAB_TOKEN", file=sys.stderr)
        raise SystemExit(4)
    return api.Ynab(tok)


def cmd_init(st: Store, args) -> int:
    cfg = st.config()
    token = (args.token or "").strip()
    if token:
        api.Ynab(token).plans()              # raises if the token is no good
        if cfg.get("password_hash"):
            pw = args.password or os.environ.get("YNAB_FX_PASSWORD") or \
                getpass.getpass("ratefold-for-ynab password (encrypts the token): ")
            st.seal_token(token, pw)
        else:
            print("ratefold-for-ynab: no password set yet, so the token is stored with the key file; "
                  "set a password in the web UI to seal it", file=sys.stderr)
            st.put_token(token)
    if args.plan:
        client = _client(st)
        name = next((p.get("name", "") for p in client.plans() if p["id"] == args.plan), "")
        cfg = st.config()
        cfg.setdefault("budgets", {}).setdefault(args.plan, {
            "name": name, "base": client.base_currency(args.plan, "DKK"),
            "fee_category_id": None, "accounts": {}})
        st.save_config(cfg)
    print(f"config at {st.config_path}")
    if not core.budgets(st.config()):
        print("no budget connected yet: `init --plan <id>` or use the web UI")
    print("next: ratefold_for_ynab.py accounts   # ids to map")
    return 0


def cmd_accounts(st: Store, args) -> int:
    cfg = st.config()
    client = _client(st)
    plans = [args.plan] if args.plan else list(core.budgets(cfg)) or ["last-used"]
    for plan in plans:
        name = (core.budgets(cfg).get(plan) or {}).get("name", "")
        print(f"== {name or plan}  ({plan})  base {client.base_currency(plan)}")
        print(f"   {'ynab account id':38} {'name':28} {'type':12} {'balance':>12}")
        for a in client.accounts(plan):
            print(f"   {a['id']:38} {a.get('name', '')[:28]:28} {a.get('type', ''):12} "
                  f"{a.get('balance', 0)/1000:>12,.2f}"
                  f"{'  closed' if a.get('closed') else ''}")
        print()
    return 0


def cmd_rates(st: Store, args) -> int:
    day, table = api.rates(args.base, args.symbols, args.date)
    print(f"{day}  base {args.base.upper()}")
    for cur, rate in sorted(table.items()):
        print(f"  1 {args.base.upper()} = {rate:.6f} {cur}   "
              f"(1 {cur} = {1/rate:.4f} {args.base.upper()})")
    return 0


def _scope(cfg: dict, plan_id: str) -> dict[str, str]:
    return core.account_map((core.budgets(cfg).get(plan_id) or {}).get("accounts"))


def cmd_plan(st: Store, args) -> int:
    cfg = st.config()
    client = _client(st)
    ref = core.find_account(cfg, args.account)
    plan = args.plan or (ref.plan_id if ref else None) \
        or next(iter(core.budgets(cfg)), "last-used")
    currency = (args.currency or (ref.currency if ref else "")).upper()
    base = (args.base or (ref.base if ref else "DKK")).upper()
    if not currency:
        print("ratefold-for-ynab: --currency is required for an account that is not configured",
              file=sys.stderr)
        return 2
    pv = core.preview(client, plan, args.account, currency, base, _scope(cfg, plan),
                      since=args.since,
                      fee_category=ref.fee_category_id if ref else None)
    print(f"account {args.account}: {len(pv.rows)} transactions, "
          f"{len(pv.rows) - len(pv.todo)} to leave alone, {len(pv.todo)} to convert "
          f"at 1 {pv.currency} = {pv.rate:.4f} {pv.base} ({pv.source}, {pv.rate_date})")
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
    refs = [r for r in core.all_accounts(cfg)
            if (not args.account or r.account_id == args.account)
            and (not args.plan or r.plan_id == args.plan)]
    if not refs:
        print(f"ratefold-for-ynab: no matching accounts in {st.config_path}", file=sys.stderr)
        return 2
    client = _client(st)
    total_conv = total_skip = total_fee = 0
    for ref in refs:
        currency, base = ref.currency, (args.base or ref.base).upper()
        scoped = _scope(cfg, ref.plan_id)
        label = ref.plan_name or ref.plan_id[:8]
        pv = core.preview(client, ref.plan_id, ref.account_id, currency, base, scoped,
                          since=args.since or ref.meta.get("since"),
                          fee_category=ref.fee_category_id)
        print(f"{label} {ref.account_id[:8]} {currency}: {len(pv.rows)} tx, "
              f"{len(pv.todo)} to convert at 1 {currency} = {pv.rate:.4f} {base} "
              f"({pv.source}, {pv.rate_date})")
        for row in pv.todo[:args.show]:
            t = row.transaction
            flag = f"  [fee {row.fee:g} split]" if row.fee else ""
            print(f"   {t.get('date')} {int(t['amount'])/1000:>12,.2f} {currency} -> "
                  f"{(row.converted or 0)/1000:>12,.2f} {base}  "
                  f"{(t.get('payee_name') or '')[:30]}{flag}")
        total_conv += len(pv.todo)
        total_skip += len(pv.rows) - len(pv.todo)
        total_fee += sum(1 for r in pv.todo if r.fee)
        if args.dry_run or not pv.todo:
            continue
        result = core.apply(client, ref.plan_id, ref.account_id, currency, base, scoped,
                            pv.rate, pv.rate_date, fee_category=ref.fee_category_id,
                            rows=pv.todo)
        st.log_run(plan_id=ref.plan_id, account_id=ref.account_id,
                   account_name=ref.meta.get("name") or ref.account_id[:8], currency=currency,
                   base=base, rate=pv.rate, rate_date=pv.rate_date, source=pv.source,
                   converted=result["converted"], skipped=len(pv.rows) - len(pv.todo),
                   fees=result["fees"], errors=result["errors"], trigger="cli")
        for err in result["errors"]:
            print(f"   ! {err['transaction_id'][:8]} {err['error']}")
    print(f"\nconverted {total_conv if not args.dry_run else 0}, skip {total_skip}"
          + (f", {total_fee} carry a fee note" if total_fee else "")
          + (" (dry run)" if args.dry_run else ""))
    return 0


def cmd_serve(st: Store, args) -> int:
    os.environ["YNAB_FX_DATA"] = str(st.root)
    return autostart.serve(args.host, args.port, args.open_browser)


def cmd_autostart(st: Store, args) -> int:
    if args.action == "install":
        print(autostart.install(dry_run=args.dry_run))
    elif args.action == "remove":
        print(autostart.remove())
    else:
        print(autostart.status())
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="ratefold-for-ynab",
        description="Convert foreign-currency YNAB accounts into each budget's own currency.")
    p.add_argument("--data", help="data directory (default: $YNAB_FX_DATA or ~/.local/state/ratefold-for-ynab)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="store a token and optionally connect a budget")
    s.add_argument("--token")
    s.add_argument("--password", help="used to encrypt the token (prompted if omitted)")
    s.add_argument("--plan")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("accounts", help="list YNAB accounts per connected budget")
    s.add_argument("--plan")
    s.set_defaults(fn=cmd_accounts)

    s = sub.add_parser("rates", help="ECB reference rates")
    s.add_argument("--base", default="DKK")
    s.add_argument("--symbols")
    s.add_argument("--date", help="YYYY-MM-DD (default: latest)")
    s.set_defaults(fn=cmd_rates)

    s = sub.add_parser("plan", help="show what would be converted in one account (read-only)")
    s.add_argument("--account", required=True, help="YNAB account id")
    s.add_argument("--currency", help="the account's own currency, e.g. USD")
    s.add_argument("--base", help="defaults to the account's budget currency")
    s.add_argument("--plan")
    s.add_argument("--since")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_plan)

    s = sub.add_parser("apply", help="convert every configured account, in every budget")
    s.add_argument("--plan", help="only this budget")
    s.add_argument("--base", help="override the budget currency")
    s.add_argument("--since")
    s.add_argument("--account", help="only this YNAB account id")
    s.add_argument("--show", type=int, default=3, help="sample rows per account")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_apply)

    s = sub.add_parser("serve", help="run the web app on this machine (no Docker needed)")
    s.add_argument("--host", default="127.0.0.1",
                   help="127.0.0.1 keeps it to this machine; 0.0.0.0 exposes it on the LAN")
    s.add_argument("--port", type=int, default=autostart.default_port())
    s.add_argument("--open", action="store_true", dest="open_browser",
                   help="open the browser when it is up")
    s.set_defaults(fn=cmd_serve)

    s = sub.add_parser("autostart", help="start automatically when you log in")
    asub = s.add_subparsers(dest="action", required=True)
    for action, text in (("install", "install and start it"),
                         ("remove", "stop it and remove the file"),
                         ("status", "show whether it is installed")):
        a = asub.add_parser(action, help=text)
        a.add_argument("--dry-run", action="store_true",
                       help="print the file instead of writing it")
        a.set_defaults(fn=cmd_autostart)

    args = p.parse_args(argv)
    st = Store(args.data) if args.data else Store()
    return args.fn(st, args)


if __name__ == "__main__":
    sys.exit(main())

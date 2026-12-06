#!/usr/bin/env python3
"""Regenerate docs/screenshots/*.png from a seeded instance.

No YNAB account and no network: the API client is stubbed with a small demo
budget, the pages are rendered through Flask's test client with the stylesheet
inlined, and headless Chromium takes the picture. Run from the repo root:

    .venv/bin/python scripts/screenshots.py
"""
from __future__ import annotations

import pathlib
import re
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ratefold_for_ynab import api  # noqa: E402
from ratefold_for_ynab.store import Store  # noqa: E402
from ratefold_for_ynab.web import create_app  # noqa: E402

OUT = ROOT / "docs" / "screenshots"

PLANS = {"p1": ("Household", "DKK"), "p2": ("Freelance", "EUR")}
ACCOUNTS = {
    "p1": [
        {"id": "acc_card", "name": "Apple Card", "type": "creditCard", "balance": -184230,
         "closed": False},
        {"id": "acc_wise", "name": "Wise USD", "type": "checking", "balance": 421500,
         "closed": False},
    ],
    "p2": [
        {"id": "acc_bank", "name": "Revolut", "type": "checking", "balance": 90000,
         "closed": False},
    ],
}

TXNS = {
    ("p1", "acc_card"): [
        {"id": "t1", "date": "2026-12-01", "amount": -42300, "memo": "",
         "payee_name": "Amazon"},
        {"id": "t2", "date": "2026-12-02", "amount": -10990, "memo": "",
         "payee_name": "Spotify"},
        {"id": "t3", "date": "2026-12-03", "amount": -87120, "memo": "groceries",
         "payee_name": "Whole Foods"},
        {"id": "t4", "date": "2026-12-03", "amount": -22000,
         "memo": "20.00 USD (FX rate: 6.8712)", "payee_name": "Uber"},
        {"id": "t5", "date": "2026-12-04", "amount": -15000, "memo": "(skipped)",
         "payee_name": "Manual adjustment"},
        {"id": "t6", "date": "2026-12-04", "amount": -50000, "memo": "",
         "payee_name": "Transfer: Checking", "transfer_account_id": "acc_dkk"},
    ],
    ("p1", "acc_wise"): [
        {"id": "w1", "date": "2026-11-28", "amount": -30000, "memo": "",
         "payee_name": "Namecheap"},
    ],
    ("p2", "acc_bank"): [
        {"id": "b1", "date": "2026-11-30", "amount": -12000, "memo": "",
         "payee_name": "Adobe"},
    ],
}

CATEGORIES = {
    "p1": [{"id": "g1", "name": "Fees", "internal": False,
            "categories": [{"id": "cat_fee", "name": "Bank fees", "hidden": False}]}],
    "p2": [{"id": "g2", "name": "Software", "internal": False,
            "categories": [{"id": "cat_soft", "name": "Subscriptions", "hidden": False}]}],
}


def fake_call(self, method, path, payload=None):
    if path == "/plans":
        return {"data": {"plans": [{"id": k, "name": v[0]} for k, v in PLANS.items()]}}
    for pid, (name, ccy) in PLANS.items():
        if path == f"/plans/{pid}":
            return {"data": {"plan": {"id": pid, "name": name,
                                      "currency_format": {"iso_code": ccy}}}}
        if path == f"/plans/{pid}/accounts":
            return {"data": {"accounts": ACCOUNTS[pid]}}
        if path == f"/plans/{pid}/categories":
            return {"data": {"category_groups": CATEGORIES[pid],
                             "server_knowledge": 1}}
        if method == "PUT" and path.startswith(f"/plans/{pid}/transactions/"):
            return {"data": {}}
    for (pid, acc), rows in TXNS.items():
        if path.startswith(f"/plans/{pid}/accounts/{acc}/transactions"):
            return {"data": {"transactions": rows}}
    return {"data": {}}


def seeded_store(tmp: pathlib.Path) -> Store:
    st = Store(tmp)
    st.put_token("demo")
    st.set_password("demo-password")
    st.update_config(budgets={
        "p1": {"name": "Household", "base": "DKK", "fee_category_id": "cat_fee",
               "accounts": {"acc_card": {"currency": "USD", "auto": True},
                            "acc_wise": {"currency": "USD"}}},
        "p2": {"name": "Freelance", "base": "EUR", "fee_category_id": None,
               "accounts": {"acc_bank": {"currency": "USD", "auto": False}}},
    }, auto_interval_min=360)
    st.log_run(account_id="acc_wise", account_name="Wise USD", currency="USD", base="DKK",
               rate=6.9189, rate_date="2026-12-03", converted=12, skipped=3, fees=1,
               errors=[], plan_id="p1", source="ECB", trigger="auto")
    return st


PAGES = [
    ("dashboard", "/", 1280, 960),
    ("preview", "/accounts/acc_card", 1280, 760),
    ("budgets", "/budgets", 1280, 620),
    ("help", "/help", 1280, 900),
]


def render(app, path: str) -> str:
    c = app.test_client()
    with c.session_transaction() as s:
        s["ok"] = True
        s["csrf"] = "x" * 24
    html = c.get(path).get_data(as_text=True)
    css = (ROOT / "ratefold_for_ynab/static/app.css").read_text()
    return re.sub(r'<link rel="stylesheet" href="[^"]+">', f"<style>{css}</style>", html)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as d, \
            patch.object(api.Ynab, "call", fake_call), \
            patch("ratefold_for_ynab.api.rate_for", return_value=(6.9189, "2026-12-04", "ECB")), \
            patch("ratefold_for_ynab.api.rate_series",
                  return_value=({"2026-11-27": 6.9051, "2026-11-30": 6.9118,
                                 "2026-12-01": 6.9237, "2026-12-02": 6.9154,
                                 "2026-12-03": 6.9086, "2026-12-04": 6.9189}, "ECB")), \
            patch("ratefold_for_ynab.api.currencies",
                  return_value={"USD": "US Dollar", "EUR": "Euro", "DKK": "Danish Krone",
                                "GBP": "British Pound", "NGN": "Nigerian Naira"}):
        app = create_app(seeded_store(pathlib.Path(d)), scheduler=False)
        for name, path, width, height in PAGES:
            html_path = pathlib.Path(d) / f"{name}.html"
            html_path.write_text(render(app, path))
            png = OUT / f"{name}.png"
            subprocess.run([
                "chromium", "--headless=new", "--no-sandbox", "--disable-gpu",
                "--hide-scrollbars", f"--window-size={width},{height}",
                f"--screenshot={png}", f"file://{html_path}",
            ], check=True, capture_output=True)
            print(f"{png.relative_to(ROOT)}  {png.stat().st_size // 1024} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

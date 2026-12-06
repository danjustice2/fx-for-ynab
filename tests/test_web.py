"""End-to-end through the Flask app with a fake YNAB. Exercises every route."""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ratefold_for_ynab import api
from ratefold_for_ynab.store import Store
from ratefold_for_ynab.web import create_app

RATE = 6.8842          # 1 USD (or GBP, here) = 6.8842 of the budget currency

_offline = None


def setUpModule():
    """Keep the rate history feed out of the test run; tests re-patch for data."""
    global _offline
    _offline = patch("ratefold_for_ynab.api.rate_series", return_value=({}, ""))
    _offline.start()


def tearDownModule():
    _offline.stop()
PLAN = "plan1"          # DKK budget
PLAN2 = "plan2"         # EUR budget

TXNS = {
    (PLAN, "acc_usd"): [
        {"id": "t1", "date": "2026-12-01", "amount": -100000, "memo": "",
         "payee_name": "Amazon"},
        {"id": "t2", "date": "2026-12-01", "amount": -5000, "memo": "(skipped)",
         "payee_name": "Manual"},
        {"id": "t3", "date": "2026-12-02", "amount": -20000,
         "memo": "1.00 USD (FX rate: 6.4)", "payee_name": "Old"},
        {"id": "t4", "date": "2026-12-02", "amount": -30000, "memo": "",
         "payee_name": "Transfer", "transfer_account_id": "acc_dkk"},
        {"id": "t5", "date": "2026-12-03", "amount": -50000, "memo": "fee: 3.50",
         "payee_name": "Wise"},
    ],
    (PLAN2, "acc_gbp"): [
        {"id": "t6", "date": "2026-12-01", "amount": -20000, "memo": "",
         "payee_name": "UK shop"},
    ],
}

# pristine copy: the fake rewrites memos on PUT, so every test must start clean
PRISTINE = {k: [dict(t) for t in v] for k, v in TXNS.items()}

ACCOUNTS = {
    PLAN: [{"id": "acc_usd", "name": "Wise USD", "type": "checking", "balance": 100000,
            "closed": False},
           {"id": "acc_dkk", "name": "Everyday", "type": "checking", "balance": 500000,
            "closed": False},
           {"id": "acc_old", "name": "Closed one", "type": "checking", "balance": 0,
            "closed": True}],
    PLAN2: [{"id": "acc_gbp", "name": "Wise GBP", "type": "checking", "balance": 20000,
             "closed": False}],
}

PLANS = [{"id": PLAN, "name": "Test Budget", "ccy": "DKK"},
         {"id": PLAN2, "name": "Household", "ccy": "EUR"}]

# YNAB returns categories NESTED in groups; a flat list is what broke the picker
CATEGORY_GROUPS = {
    PLAN: [{"id": "g1", "name": "Fees", "internal": False,
            "categories": [{"id": "cat_fee", "name": "Bank fees", "hidden": False},
                           {"id": "cat_hidden", "name": "Hidden fee", "hidden": True}]},
           {"id": "g_internal", "name": "Internal Master Category", "internal": True,
            "categories": [{"id": "cat_inflow", "name": "Inflow: Ready to Assign",
                            "hidden": False}]}],
    PLAN2: [{"id": "g2", "name": "Bills", "internal": False,
             "categories": [{"id": "cat_util", "name": "Utilities", "hidden": False}]}],
}


class FakeApi:
    """Routes the YNAB paths the app uses; records PUTs as (plan, txn, payload)."""

    def __init__(self):
        self.puts = []
        self.fail_puts = set()

    def call(self, method, path, payload=None):
        if path == "/plans":
            return {"data": {"plans": [{"id": p["id"], "name": p["name"]} for p in PLANS]}}
        for p in PLANS:
            if path == f"/plans/{p['id']}":
                return {"data": {"plan": {"id": p["id"], "name": p["name"],
                                          "currency_format": {"iso_code": p["ccy"]}}}}
            if path == f"/plans/{p['id']}/accounts":
                return {"data": {"accounts": ACCOUNTS[p["id"]]}}
            if path == f"/plans/{p['id']}/categories":
                return {"data": {"category_groups": CATEGORY_GROUPS[p["id"]]}}
            for (plan, acc), rows in TXNS.items():
                if plan == p["id"] and path.startswith(f"/plans/{plan}/accounts/{acc}/transactions"):
                    return {"data": {"transactions": rows}}
            if method == "PUT" and path.startswith(f"/plans/{p['id']}/transactions/"):
                txn_id = path.rsplit("/", 1)[1]
                if txn_id in self.fail_puts:
                    raise api.YnabError(f"YNAB refused {txn_id}", 422)
                self.puts.append((p["id"], txn_id, payload["transaction"]))
                for (plan, _acc), rows in TXNS.items():
                    for t in rows:
                        if t["id"] == txn_id:
                            t["memo"] = payload["transaction"]["memo"]
                return {"data": {}}
        raise AssertionError(f"unexpected YNAB call {method} {path}")

    def written(self, plan=PLAN):
        return {txn: body for p, txn, body in self.puts if p == plan}


class WebFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeApi()
        for k, v in PRISTINE.items():
            TXNS[k] = [dict(t) for t in v]
        self.p_pairs = [
            patch.object(api.Ynab, "call",
                         lambda s, m, p, payload=None: self.fake.call(m, p, payload)),
            patch("ratefold_for_ynab.api.rate_for", return_value=(RATE, "2026-12-04", "ECB")),
            patch("ratefold_for_ynab.api.currencies",
                  return_value={"USD": "US Dollar", "EUR": "Euro", "DKK": "Danish Krone",
                                "GBP": "British Pound", "NGN": "Nigerian Naira"}),
            patch("ratefold_for_ynab.api.ecb_currencies",
                  return_value={"USD": "US Dollar", "EUR": "Euro", "DKK": "Danish Krone"}),
        ]
        for p in self.p_pairs:
            p.start()
        self.addCleanup(self.cleanup)
        self.app = create_app(Store(Path(self.tmp.name)), scheduler=False)
        self.app.config.update(TESTING=True)
        self.c = self.app.test_client()

    def cleanup(self):
        for p in self.p_pairs:
            p.stop()
        self.tmp.cleanup()

    # ------------------------------------------------------------ helpers

    def csrf(self, path="/settings"):
        html = self.c.get(path).get_data(as_text=True)
        m = re.search(r'name="csrf" value="([^"]+)"', html)
        assert m, f"no csrf token on {path}"
        return m.group(1)

    def do_setup(self, token="tok", pw="hunter2hunter2"):
        return self.c.post("/setup", data={"csrf": self.csrf("/setup"), "token": token,
                                           "password": pw, "password2": pw})

    def connect(self, plan=PLAN):
        return self.c.post("/budgets", data={"csrf": self.csrf("/budgets"),
                                             "plan_id": plan})

    def add_account(self, acc="acc_usd", currency="USD", plan=PLAN, extra=None):
        data = {"csrf": self.csrf("/accounts/new"), "account": f"{plan}|{acc}",
                "currency": currency, "since": "", "auto": ""}
        data.update(extra or {})
        return self.c.post("/accounts/new", data=data)

    def full_flow(self, plan=PLAN, acc="acc_usd", currency="USD"):
        self.do_setup()
        self.connect(plan)
        r = self.add_account(acc, currency, plan)
        self.assertEqual(r.status_code, 302)
        return self.c.get("/accounts/" + acc).get_data(as_text=True)

    def cfg(self):
        return self.app.store.config()

    # ------------------------------------------------------------ tests

    def test_health_and_redirect_to_setup(self):
        body = self.c.get("/healthz").get_json()
        self.assertEqual(body["budgets"], 0)
        r = self.c.get("/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/setup", r.headers["Location"])

    def test_bad_token_is_rejected(self):
        with patch.object(api.Ynab, "plans", side_effect=api.YnabError("401 nope", 401)):
            r = self.do_setup()
        self.assertEqual(r.status_code, 200)
        self.assertIn("did not work", r.get_data(as_text=True))
        self.assertFalse(self.app.store.has_password)

    def test_setup_then_connect_a_budget(self):
        r = self.do_setup()
        self.assertEqual(r.status_code, 302)
        self.assertIn("/budgets", r.headers["Location"])
        html = self.c.get("/budgets").get_data(as_text=True)
        self.assertIn("Test Budget", html)
        self.assertIn("Household", html)
        r = self.connect()
        self.assertEqual(r.status_code, 302)
        b = self.cfg()["budgets"][PLAN]
        self.assertEqual(b["base"], "DKK")          # detected from YNAB
        self.assertEqual(b["accounts"], {})
        # connecting twice is a no-op, not a duplicate
        self.connect()
        self.assertEqual(len(self.cfg()["budgets"]), 1)

    def test_password_gate_on_every_route(self):
        self.do_setup()
        self.c.post("/logout", data={"csrf": self.csrf("/budgets")}, follow_redirects=True)
        for path in ("/", "/accounts/new", "/runs", "/settings", "/budgets"):
            r = self.c.get(path)
            self.assertEqual(r.status_code, 302, path)
            self.assertIn("/login", r.headers["Location"], path)

    def test_missing_csrf_is_rejected(self):
        self.do_setup()
        r = self.c.post("/budgets", data={"plan_id": PLAN})
        self.assertEqual(r.status_code, 400)

    def test_currency_picker_offers_non_ecb_currencies(self):
        self.do_setup()
        self.connect()
        html = self.c.get("/accounts/new").get_data(as_text=True)
        self.assertIn("ECB reference rates", html)
        self.assertIn("Other currencies (daily market rate)", html)
        self.assertIn('value="NGN"', html)
        self.assertIn('value="USD"', html)

    def test_two_budgets_are_listed_with_their_own_currency(self):
        self.do_setup()
        self.connect(PLAN)
        self.connect(PLAN2)
        self.assertEqual(set(self.cfg()["budgets"]), {PLAN, PLAN2})
        self.assertEqual(self.cfg()["budgets"][PLAN2]["base"], "EUR")
        html = self.c.get("/accounts/new").get_data(as_text=True)
        self.assertIn("Test Budget (DKK)", html)
        self.assertIn("Household (EUR)", html)

    def test_account_setup_rejects_the_budget_currency(self):
        self.do_setup()
        self.connect()
        r = self.c.post("/accounts/new", data={"csrf": self.csrf("/accounts/new"),
                                               "account": f"{PLAN}|acc_usd",
                                               "currency": "DKK"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("budget&#39;s own", r.get_data(as_text=True))
        self.assertEqual(self.cfg()["budgets"][PLAN]["accounts"], {})

    def test_preview_shows_the_rate_for_each_transactions_own_date(self):
        series = {"2026-12-01": 6.90, "2026-12-02": 6.91, "2026-12-03": 6.92}
        with patch("ratefold_for_ynab.api.rate_series", return_value=(series, "ECB")):
            body = self.full_flow()
        self.assertIn("each transaction's date", body)
        self.assertIn('<th class="num c-rate">Rate</th>', body)
        self.assertIn("6.90", body)
        self.assertIn("6.92", body)

    def test_preview_then_convert(self):
        html = self.full_flow()
        self.assertIn("2 of 5 transactions would change", html)
        self.assertIn("688.42", html)                      # -100 USD at 6.8842
        self.assertIn("marked skip in the memo", html)
        self.assertIn("already converted", html)
        self.assertIn("transfer to a DKK account", html)

        r = self.c.post("/accounts/acc_usd/convert",
                        data={"csrf": self.csrf("/accounts/acc_usd"),
                              "rate": str(RATE), "rate_date": "2026-12-04"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("/runs/", r.headers["Location"])
        written = self.fake.written(PLAN)
        self.assertEqual(set(written), {"t1", "t5"})
        self.assertEqual(written["t1"]["amount"], -688420)
        self.assertIn("(FX rate: 6.8842)", written["t1"]["memo"])
        self.assertEqual([s["amount"] for s in written["t5"]["subtransactions"]],
                         [-368305, 24095])
        run = self.app.store.runs()[0]
        self.assertEqual((run["converted"], run["skipped"]), (2, 3))
        self.assertEqual(run["plan_id"], PLAN)
        self.assertIn("Nothing to convert", self.c.get("/accounts/acc_usd").get_data(as_text=True))

    def test_each_budget_converts_into_its_own_currency(self):
        self.full_flow()                                   # DKK budget, acc_usd
        self.connect(PLAN2)
        self.add_account("acc_gbp", "GBP", PLAN2)
        html = self.c.get("/accounts/acc_gbp").get_data(as_text=True)
        self.assertIn("GBP", html)
        self.assertIn("EUR", html)                         # plan2's base, not DKK
        r = self.c.post("/accounts/acc_gbp/convert",
                        data={"csrf": self.csrf("/accounts/acc_gbp"),
                              "rate": str(RATE), "rate_date": "2026-12-04"})
        self.assertEqual(r.status_code, 302)
        written = self.fake.written(PLAN2)
        self.assertEqual(written["t6"]["amount"], -137684)  # -20 GBP x 6.8842
        self.assertEqual(self.app.store.runs()[0]["base"], "EUR")

    def test_dashboard_groups_accounts_by_budget(self):
        self.full_flow()
        self.connect(PLAN2)
        self.add_account("acc_gbp", "GBP", PLAN2)
        html = self.c.get("/").get_data(as_text=True)
        self.assertIn("Test Budget", html)
        self.assertIn("Household", html)
        sections = re.split(r'<section class="budget">', html)
        dkk_section = next(s for s in sections if "Test Budget" in s)
        eur_section = next(s for s in sections if "Household" in s)
        self.assertIn("Wise USD", dkk_section)
        self.assertNotIn("Wise GBP", dkk_section)
        self.assertIn("Wise GBP", eur_section)
        self.assertNotIn("Wise USD", eur_section)

    def test_rate_is_not_taken_from_the_client_without_validation(self):
        self.full_flow()
        r = self.c.post("/accounts/acc_usd/convert",
                        data={"csrf": self.csrf("/accounts/acc_usd"), "rate": "0"})
        self.assertEqual(r.status_code, 400)

    def test_stale_rate_from_an_old_preview_is_refused(self):
        self.full_flow()
        r = self.c.post("/accounts/acc_usd/convert",
                        data={"csrf": self.csrf("/accounts/acc_usd"),
                              "rate": "0.14453", "rate_date": "2026-12-01"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("/accounts/acc_usd", r.headers["Location"])
        self.assertEqual(self.fake.puts, [])

    def test_settings_shows_real_categories_per_budget(self):
        self.do_setup()
        self.connect(PLAN)
        self.connect(PLAN2)
        html = self.c.get("/settings").get_data(as_text=True)
        self.assertIn("Fees / Bank fees", html)            # nested groups were the bug
        self.assertIn("Bills / Utilities", html)           # plan2's own list
        self.assertNotIn("Hidden fee", html)
        self.assertNotIn("Inflow: Ready to Assign", html)  # internal groups excluded
        self.assertIn("Nigerian Naira", html)              # base currency list is complete

    def test_settings_saves_fee_category_and_base_per_budget(self):
        self.do_setup()
        self.connect(PLAN)
        r = self.c.post("/settings", data={"csrf": self.csrf("/settings"),
                                           "action": "budget", "plan_id": PLAN,
                                           "base": "DKK", "fee_category_id": "cat_fee"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.cfg()["budgets"][PLAN]["fee_category_id"], "cat_fee")
        r = self.c.post("/settings", data={"csrf": self.csrf("/settings"),
                                           "action": "budget", "plan_id": PLAN,
                                           "base": "XYZ", "fee_category_id": ""})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.cfg()["budgets"][PLAN]["base"], "DKK")   # junk refused

    def test_token_is_encrypted_with_the_password_at_rest(self):
        self.do_setup(token="secret-token-value")
        raw = (Path(self.tmp.name) / "config.json").read_text()
        self.assertNotIn("secret-token-value", raw)
        self.assertIn("token_sealed", raw)
        self.assertEqual(self.app.store.unseal_token("hunter2hunter2"), "secret-token-value")
        with self.assertRaises(Exception):
            self.app.store.unseal_token("wrong-password")

    def test_a_restart_locks_the_token_until_sign_in(self):
        self.do_setup(token="secret-token-value")
        self.connect()
        # a new process over the same data directory: cookie survives, key does not
        restarted = create_app(Store(Path(self.tmp.name)), scheduler=False)
        c2 = restarted.test_client()
        with c2.session_transaction() as s:
            s["ok"] = True
            s["csrf"] = "y" * 20
        r = c2.get("/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])
        self.assertTrue(restarted.vault.locked)
        # signing in decrypts it again
        html = c2.get("/login").get_data(as_text=True)
        self.assertIn("Locked after a restart", html)
        tok = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
        r = c2.post("/login", data={"csrf": tok, "password": "hunter2hunter2"})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(restarted.vault.locked)
        self.assertEqual(restarted.vault.get(), "secret-token-value")

    def test_auto_conversion_pauses_and_says_so_when_locked(self):
        from ratefold_for_ynab.web import scheduler_tick
        self.do_setup()
        self.connect()
        self.add_account()
        cfg = self.cfg()
        cfg["budgets"][PLAN]["accounts"]["acc_usd"]["auto"] = True
        cfg["auto_interval_min"] = 60
        self.app.store.save_config(cfg)
        self.app.vault.lock()
        self.assertEqual(scheduler_tick(self.app), [])
        messages = [n["message"] for n in self.app.store.notices()]
        self.assertTrue(any("locked" in m for m in messages), messages)
        self.assertEqual(self.fake.puts, [])

    def test_changing_the_password_reseals_the_token(self):
        self.do_setup(token="secret-token-value")
        r = self.c.post("/settings", data={"csrf": self.csrf("/settings"),
                                           "action": "password",
                                           "password": "newpassword1",
                                           "password2": "newpassword1"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.app.store.unseal_token("newpassword1"), "secret-token-value")
        with self.assertRaises(Exception):
            self.app.store.unseal_token("hunter2hunter2")

    def test_replacing_the_token_needs_the_password_to_reseal(self):
        self.do_setup(token="old-token")
        r = self.c.post("/settings", data={"csrf": self.csrf("/settings"),
                                           "action": "token", "token": "new-token"})
        self.assertEqual(r.status_code, 302)
        # refused: no password, so nothing changed
        self.assertEqual(self.app.store.unseal_token("hunter2hunter2"), "old-token")
        r = self.c.post("/settings", data={"csrf": self.csrf("/settings"),
                                           "action": "token", "token": "new-token",
                                           "password": "hunter2hunter2"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.app.store.unseal_token("hunter2hunter2"), "new-token")

    def test_auto_pass_covers_every_budget(self):
        from ratefold_for_ynab.web import run_auto
        self.do_setup()
        self.connect(PLAN)
        self.connect(PLAN2)
        self.add_account("acc_usd", "USD", PLAN)
        self.add_account("acc_gbp", "GBP", PLAN2)
        self.assertEqual(run_auto(self.app), [])           # nothing flagged yet
        cfg = self.cfg()
        cfg["budgets"][PLAN]["accounts"]["acc_usd"]["auto"] = True
        cfg["budgets"][PLAN2]["accounts"]["acc_gbp"]["auto"] = True
        self.app.store.save_config(cfg)
        done = run_auto(self.app)
        self.assertEqual({d["account_id"] for d in done}, {"acc_usd", "acc_gbp"})
        self.assertEqual({d["converted"] for d in done}, {2, 1})
        self.assertEqual({p for p, _t, _b in self.fake.puts}, {PLAN, PLAN2})
        self.assertEqual(len([r for r in self.app.store.runs() if r["trigger"] == "auto"]), 2)
        self.assertEqual(run_auto(self.app), [])

    def test_auto_can_be_toggled_without_re_adding_the_account(self):
        self.do_setup()
        self.connect()
        self.add_account()
        # a schedule is a precondition, so set one first
        self.c.post("/settings", data={"csrf": self.csrf("/settings"),
                                       "action": "general", "auto_interval_min": "60"})
        r = self.c.post("/accounts/acc_usd/auto", data={"csrf": self.csrf("/")})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(self.cfg()["budgets"][PLAN]["accounts"]["acc_usd"]["auto"])
        self.c.post("/accounts/acc_usd/auto", data={"csrf": self.csrf("/")})
        self.assertFalse(self.cfg()["budgets"][PLAN]["accounts"]["acc_usd"]["auto"])

    def test_auto_cannot_be_switched_on_without_a_schedule(self):
        self.do_setup()
        self.connect()
        self.add_account()
        self.assertEqual(self.cfg().get("auto_interval_min") or 0, 0)
        r = self.c.post("/accounts/acc_usd/auto", data={"csrf": self.csrf("/")})
        self.assertEqual(r.status_code, 302)
        self.assertIn("/settings", r.headers["Location"])          # sent to pick one
        # the switch holds the intent ...
        self.assertTrue(self.cfg()["budgets"][PLAN]["accounts"]["acc_usd"].get("auto"))
        # ... and the dashboard says plainly it will not run
        html = self.c.get("/").get_data(as_text=True)
        self.assertIn("will never run", html)
        self.assertIn("no schedule", html)

    def test_dashboard_says_so_when_auto_has_no_schedule(self):
        self.do_setup()
        self.connect()
        self.add_account()
        cfg = self.cfg()
        cfg["budgets"][PLAN]["accounts"]["acc_usd"]["auto"] = True   # as if the schedule was later turned off
        self.app.store.save_config(cfg)
        html = self.c.get("/").get_data(as_text=True)
        self.assertIn("marked Auto will never run", html)
        self.assertIn("no schedule", html)
        # and with a schedule it stops warning
        self.c.post("/settings", data={"csrf": self.csrf("/settings"),
                                       "action": "general", "auto_interval_min": "60"})
        html = self.c.get("/").get_data(as_text=True)
        self.assertNotIn("marked Auto will never run", html)

    def test_auto_schedule_is_a_setting_not_an_env_var(self):
        self.do_setup()
        self.connect()
        html = self.c.get("/settings").get_data(as_text=True)
        self.assertIn('name="auto_interval_min"', html)
        self.assertNotIn("AUTO_SYNC_INTERVAL_MIN", html)
        r = self.c.post("/settings", data={"csrf": self.csrf("/settings"),
                                           "action": "general", "auto_interval_min": "360"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.cfg()["auto_interval_min"], 360)
        self.c.post("/settings", data={"csrf": self.csrf("/settings"), "action": "general",
                                       "auto_interval_min": "soon"})
        self.assertEqual(self.cfg()["auto_interval_min"], 0)

    def test_account_can_be_edited_without_touching_config_files(self):
        self.full_flow()
        self.assertEqual(self.cfg()["budgets"][PLAN]["accounts"]["acc_usd"]["currency"], "USD")
        html = self.c.get("/accounts/acc_usd/edit").get_data(as_text=True)
        self.assertIn("Other currencies (daily market rate)", html)
        r = self.c.post("/accounts/acc_usd/edit",
                        data={"csrf": self.csrf("/accounts/acc_usd/edit"),
                              "currency": "EUR", "since": "2026-01-01", "auto": "on"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.cfg()["budgets"][PLAN]["accounts"]["acc_usd"],
                         {"currency": "EUR", "since": "2026-01-01", "auto": True})
        r = self.c.post("/accounts/acc_usd/edit",
                        data={"csrf": self.csrf("/accounts/acc_usd/edit"), "currency": "DKK"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.cfg()["budgets"][PLAN]["accounts"]["acc_usd"]["currency"], "EUR")

    def test_disconnecting_one_budget_leaves_the_other_alone(self):
        self.full_flow()
        self.connect(PLAN2)
        self.add_account("acc_gbp", "GBP", PLAN2)
        r = self.c.post(f"/budgets/{PLAN2}/remove", data={"csrf": self.csrf("/budgets")})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(set(self.cfg()["budgets"]), {PLAN})
        self.assertEqual(len(self.cfg()["budgets"][PLAN]["accounts"]), 1)

    def test_session_cookie_is_secure_only_over_https(self):
        self.full_flow()
        plain = self.c.post("/accounts/acc_usd/auto", data={"csrf": self.csrf("/")},
                            headers={"X-Forwarded-Proto": "http"})
        self.assertNotIn("Secure", plain.headers.get("Set-Cookie", ""))
        self.assertFalse(self.app.config["SESSION_COOKIE_SECURE"])
        proxied = self.c.post("/accounts/acc_usd/auto", data={"csrf": self.csrf("/")},
                              headers={"X-Forwarded-Proto": "https"})
        self.assertIn("Secure", proxied.headers.get("Set-Cookie", ""))
        self.assertTrue(self.app.config["SESSION_COOKIE_SECURE"])

    def test_timestamps_are_human_readable_on_cards(self):
        from datetime import datetime, timezone
        from ratefold_for_ynab.web import time_ago
        now = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(time_ago("2026-12-06T11:59:40Z", now), "just now")
        self.assertEqual(time_ago("2026-12-06T11:55:00Z", now), "5 min ago")
        self.assertEqual(time_ago("2026-12-06T09:00:00Z", now), "3 h ago")
        self.assertEqual(time_ago("2026-12-03T12:00:00Z", now), "3 d ago")
        self.assertEqual(time_ago("2026-11-01T12:00:00Z", now), "2026-11-01")
        self.assertEqual(time_ago("", now), "")

    def test_a_failed_conversion_is_recorded_and_shown_on_every_page(self):
        self.full_flow()
        self.fake.fail_puts = {"t1"}
        self.c.post("/accounts/acc_usd/convert",
                    data={"csrf": self.csrf("/accounts/acc_usd"),
                          "rate": str(RATE), "rate_date": "2026-12-04"})
        notices = self.app.store.notices()
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]["level"], "error")
        self.assertEqual(notices[0]["source"], "convert")
        self.assertIn("1 transaction(s) failed", notices[0]["message"])
        # visible on the dashboard and on settings, not just the run page
        for path in ("/", "/settings", "/runs"):
            self.assertIn("transaction(s) failed", self.c.get(path).get_data(as_text=True), path)

    def test_an_unhandled_exception_becomes_a_notice_and_a_500_page(self):
        self.app.config.update(TESTING=False, PROPAGATE_EXCEPTIONS=False)
        # routes must be registered before the app serves anything
        self.app.add_url_rule("/boom", "boom", lambda: 1 / 0)
        self.do_setup()
        r = self.c.get("/boom")
        self.assertEqual(r.status_code, 500)
        self.assertIn("has been recorded", r.get_data(as_text=True))
        notices = self.app.store.notices()
        self.assertEqual(notices[0]["source"], "app")
        self.assertIn("ZeroDivisionError", notices[0]["detail"])

    def test_api_errors_are_recorded_by_the_handler(self):
        self.app.config.update(TESTING=False, PROPAGATE_EXCEPTIONS=False)

        def boom():
            raise api.YnabError("YNAB is down", 503)

        self.app.add_url_rule("/boom", "boom", boom)
        self.do_setup()
        r = self.c.get("/boom")
        self.assertEqual(r.status_code, 503)
        notices = self.app.store.notices()
        self.assertEqual(notices[0]["source"], "ynab")
        self.assertEqual(notices[0]["level"], "error")

    def test_notices_can_be_dismissed_and_are_not_repeated_while_open(self):
        self.full_flow()
        self.fake.fail_puts = {"t1"}
        for _ in range(2):
            self.c.post("/accounts/acc_usd/convert",
                        data={"csrf": self.csrf("/accounts/acc_usd"),
                              "rate": str(RATE), "rate_date": "2026-12-04"})
        notices = self.app.store.notices()
        self.assertEqual(len(notices), 1)                 # collapsed, not duplicated
        self.assertEqual(notices[0]["count"], 2)
        self.assertIn("2 times", self.c.get("/").get_data(as_text=True))
        page = self.c.get("/notices").get_data(as_text=True)
        self.assertIn("transaction(s) failed", page)
        r = self.c.post(f"/notices/{notices[0]['id']}/dismiss",
                        data={"csrf": self.csrf("/notices")})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.app.store.notices(), [])
        self.assertNotIn("transaction(s) failed", self.c.get("/").get_data(as_text=True))

    def test_notices_page_survives_being_empty(self):
        self.do_setup()
        page = self.c.get("/notices").get_data(as_text=True)
        self.assertIn("Nothing open", page)

    def test_help_page_explains_the_app(self):
        self.do_setup()
        self.connect()                      # the dashboard redirects to /budgets without one
        page = self.c.get("/help").get_data(as_text=True)
        self.assertEqual(self.c.get("/help").status_code, 200)
        for phrase in ("How Ratefold for YNAB works",
                       "(FX rate: 6.8842)",          # the marker, shown concretely
                       "1 USD = 6.8842 DKK",          # the direction, spelled out
                       "groceries | -100.00 USD",     # existing notes are appended to
                       "no more often than",          # schedule semantics
                       "ECB reference rates",
                       "When something looks wrong",
                       "No undo button"):
            self.assertIn(phrase, page, phrase)
        self.assertIn('href="/help"', self.c.get("/").get_data(as_text=True))
        self.assertIn('href="/help"', self.c.get("/settings").get_data(as_text=True))

    def test_unknown_account_is_404(self):
        self.do_setup()
        self.connect()
        self.assertEqual(self.c.get("/accounts/nope").status_code, 404)


if __name__ == "__main__":
    unittest.main()

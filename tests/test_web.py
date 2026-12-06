"""End-to-end through the Flask app with a fake YNAB. Exercises every route."""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ynabfx import api
from ynabfx.store import Store
from ynabfx.web import create_app

RATE = 6.8842          # 1 USD = 6.8842 DKK, the direction the engine must use
PLAN = "plan1"


class FakeApi:
    """Routes the YNAB paths the app uses; records PUTs."""

    def __init__(self):
        self.puts = []
        self.txns = [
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
        ]

    def call(self, method, path, payload=None):
        if path == "/plans":
            return {"data": {"plans": [{"id": PLAN, "name": "Test Budget"}]}}
        if path == f"/plans/{PLAN}":
            return {"data": {"plan": {"id": PLAN, "name": "Test Budget",
                                      "currency_format": {"iso_code": "DKK"}}}}
        if path == f"/plans/{PLAN}/accounts":
            return {"data": {"accounts": [
                {"id": "acc_usd", "name": "Wise USD", "type": "checking", "balance": 100000,
                 "closed": False},
                {"id": "acc_dkk", "name": "Everyday", "type": "checking", "balance": 500000,
                 "closed": False},
                {"id": "acc_old", "name": "Closed one", "type": "checking", "balance": 0,
                 "closed": True}]}}
        if path == f"/plans/{PLAN}/categories":
            return {"data": {"category_groups": [{"id": "g1", "name": "Fees"}],
                             "categories": [{"id": "cat_fee", "name": "Bank fees",
                                             "category_group_id": "g1", "hidden": False},
                                            {"id": "cat_hidden", "name": "Hidden",
                                             "category_group_id": "g1", "hidden": True}]}}
        if path.startswith(f"/plans/{PLAN}/accounts/acc_usd/transactions"):
            return {"data": {"transactions": self.txns}}
        if method == "PUT" and path.startswith(f"/plans/{PLAN}/transactions/"):
            txn_id = path.rsplit("/", 1)[1]
            self.puts.append((txn_id, payload["transaction"]))
            for t in self.txns:
                if t["id"] == txn_id:
                    t["memo"] = payload["transaction"]["memo"]
            return {"data": {}}
        raise AssertionError(f"unexpected YNAB call {method} {path}")


class WebFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeApi()
        self.p_pairs = [
            patch.object(api.Ynab, "call", lambda s, m, p, payload=None: self.fake.call(m, p, payload)),
            patch("ynabfx.api.rate_for", return_value=(RATE, "2026-12-04", "ECB")),
            patch("ynabfx.api.currencies",
                  return_value={"USD": "US Dollar", "EUR": "Euro", "DKK": "Danish Krone",
                                "NGN": "Nigerian Naira"}),
            patch("ynabfx.api.ecb_currencies",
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

    def csrf(self, path="/settings"):
        html = self.c.get(path).get_data(as_text=True)
        m = re.search(r'name="csrf" value="([^"]+)"', html)
        assert m, f"no csrf token on {path}"
        return m.group(1)

    def do_setup(self, token="tok", pw="hunter2hunter2"):
        tok = self.csrf("/setup")
        return self.c.post("/setup", data={"csrf": tok, "token": token,
                                           "password": pw, "password2": pw},
                           follow_redirects=False)

    # ------------------------------------------------------------ tests

    def test_health_and_redirect_to_setup(self):
        self.assertEqual(self.c.get("/healthz").status_code, 200)
        r = self.c.get("/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/setup", r.headers["Location"])

    def test_bad_token_is_rejected(self):
        with patch.object(api.Ynab, "plans", side_effect=api.YnabError("401 nope", 401)):
            r = self.do_setup()
        self.assertEqual(r.status_code, 200)
        self.assertIn("did not work", r.get_data(as_text=True))
        self.assertFalse(self.app.store.has_password)

    def test_setup_then_choose_plan(self):
        r = self.do_setup()
        self.assertEqual(r.status_code, 302)
        self.assertIn("/plan", r.headers["Location"])
        html = self.c.get("/plan").get_data(as_text=True)
        self.assertIn("Test Budget", html)
        tok = self.csrf("/plan")
        r = self.c.post("/plan", data={"csrf": tok, "plan_id": PLAN})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.app.store.config()["plan_id"], PLAN)
        self.assertEqual(self.app.store.config()["base"], "DKK")   # from the budget, not asked

    def test_password_gate_on_every_route(self):
        self.do_setup()
        self.c.post("/logout", data={"csrf": self.csrf("/plan")}, follow_redirects=True)
        for path in ("/", "/accounts/new", "/runs", "/settings"):
            r = self.c.get(path)
            self.assertEqual(r.status_code, 302, path)
            self.assertIn("/login", r.headers["Location"], path)

    def test_missing_csrf_is_rejected(self):
        self.do_setup()
        r = self.c.post("/plan", data={"plan_id": PLAN})
        self.assertEqual(r.status_code, 400)

    def full_flow(self):
        self.do_setup()
        self.c.post("/plan", data={"csrf": self.csrf("/plan"), "plan_id": PLAN})
        tok = self.csrf("/accounts/new")
        r = self.c.post("/accounts/new",
                        data={"csrf": tok, "account_id": "acc_usd", "currency": "USD",
                              "since": "", "auto": ""})
        self.assertEqual(r.status_code, 302)
        self.assertIn("/accounts/acc_usd", r.headers["Location"])
        return self.c.get("/accounts/acc_usd").get_data(as_text=True)

    def test_currency_picker_offers_non_ecb_currencies(self):
        self.do_setup()
        self.c.post("/plan", data={"csrf": self.csrf("/plan"), "plan_id": PLAN})
        html = self.c.get("/accounts/new").get_data(as_text=True)
        self.assertIn("ECB reference rates", html)
        self.assertIn("Other currencies (daily market rate)", html)
        self.assertIn('value="NGN"', html)
        self.assertIn('value="USD"', html)
        self.assertNotIn('value="DKK"', html)          # the budget's own currency is not a choice

    def test_account_setup_rejects_the_budget_currency(self):
        self.do_setup()
        self.c.post("/plan", data={"csrf": self.csrf("/plan"), "plan_id": PLAN})
        r = self.c.post("/accounts/new", data={"csrf": self.csrf("/accounts/new"),
                                               "account_id": "acc_usd", "currency": "DKK"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("budget&#39;s own", r.get_data(as_text=True))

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
        self.assertEqual(len(self.fake.puts), 2)
        written = dict(self.fake.puts)
        self.assertEqual(written["t1"]["amount"], -688420)
        self.assertIn("(FX rate: 6.8842)", written["t1"]["memo"])
        self.assertEqual([s["amount"] for s in written["t5"]["subtransactions"]],
                         [-368305, 24095])
        run = self.app.store.runs()[0]
        self.assertEqual((run["converted"], run["skipped"]), (2, 3))
        # idempotent: the marker memo now stops a second conversion
        self.assertIn("Nothing to convert", self.c.get("/accounts/acc_usd").get_data(as_text=True))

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
        self.assertEqual(r.status_code, 302)                       # back to the preview
        self.assertIn("/accounts/acc_usd", r.headers["Location"])
        self.assertEqual(self.fake.puts, [])                       # nothing written

    def test_settings_saves_fee_category_and_base(self):
        self.do_setup()
        self.c.post("/plan", data={"csrf": self.csrf("/plan"), "plan_id": PLAN})
        html = self.c.get("/settings").get_data(as_text=True)
        self.assertIn("Fees / Bank fees", html)
        self.assertIn("Nigerian Naira", html)          # base currency picker is complete
        self.assertNotIn("Hidden", html)                   # hidden categories stay out
        r = self.c.post("/settings", data={"csrf": self.csrf("/settings"),
                                           "action": "general", "base": "DKK",
                                           "fee_category_id": "cat_fee"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.app.store.config()["fee_category_id"], "cat_fee")

    def test_token_is_encrypted_at_rest(self):
        self.do_setup(token="secret-token-value")
        raw = (Path(self.tmp.name) / "config.json").read_text()
        self.assertNotIn("secret-token-value", raw)
        self.assertEqual(self.app.store.token(), "secret-token-value")

    def test_auto_pass_converts_flagged_accounts_only(self):
        from ynabfx.web import run_auto
        self.do_setup()
        self.c.post("/plan", data={"csrf": self.csrf("/plan"), "plan_id": PLAN})
        self.c.post("/accounts/new", data={"csrf": self.csrf("/accounts/new"),
                                           "account_id": "acc_usd", "currency": "USD"})
        cfg = self.app.store.config()
        self.assertEqual(run_auto(self.app), [])          # auto not flagged yet
        self.assertEqual(self.fake.puts, [])
        cfg["accounts"]["acc_usd"]["auto"] = True
        self.app.store.save_config(cfg)
        done = run_auto(self.app)
        self.assertEqual(done, [{"account_id": "acc_usd", "converted": 2}])
        self.assertEqual(len(self.fake.puts), 2)
        runs = self.app.store.runs()
        self.assertEqual(runs[0]["trigger"], "auto")
        self.assertEqual(run_auto(self.app), [])          # nothing left

    def test_auto_can_be_toggled_without_re_adding_the_account(self):
        self.do_setup()
        self.c.post("/plan", data={"csrf": self.csrf("/plan"), "plan_id": PLAN})
        self.c.post("/accounts/new", data={"csrf": self.csrf("/accounts/new"),
                                           "account_id": "acc_usd", "currency": "USD"})
        r = self.c.post("/accounts/acc_usd/auto", data={"csrf": self.csrf("/")})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(self.app.store.config()["accounts"]["acc_usd"]["auto"])
        self.c.post("/accounts/acc_usd/auto", data={"csrf": self.csrf("/")})
        self.assertFalse(self.app.store.config()["accounts"]["acc_usd"]["auto"])

    def test_auto_schedule_is_a_setting_not_an_env_var(self):
        self.do_setup()
        self.c.post("/plan", data={"csrf": self.csrf("/plan"), "plan_id": PLAN})
        html = self.c.get("/settings").get_data(as_text=True)
        self.assertIn('name="auto_interval_min"', html)
        self.assertNotIn("AUTO_SYNC_INTERVAL_MIN", html)     # no env-var instructions
        r = self.c.post("/settings", data={"csrf": self.csrf("/settings"),
                                           "action": "general", "base": "DKK",
                                           "fee_category_id": "",
                                           "auto_interval_min": "360"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.app.store.config()["auto_interval_min"], 360)
        # nonsense falls back to off rather than crashing the scheduler
        self.c.post("/settings", data={"csrf": self.csrf("/settings"), "action": "general",
                                       "base": "DKK", "auto_interval_min": "soon"})
        self.assertEqual(self.app.store.config()["auto_interval_min"], 0)

    def test_account_can_be_edited_without_touching_config_files(self):
        self.full_flow()
        cfg = self.app.store.config()
        self.assertEqual(cfg["accounts"]["acc_usd"]["currency"], "USD")
        html = self.c.get("/accounts/acc_usd/edit").get_data(as_text=True)
        self.assertIn("Other currencies (daily market rate)", html)
        r = self.c.post("/accounts/acc_usd/edit",
                        data={"csrf": self.csrf("/accounts/acc_usd/edit"),
                              "currency": "EUR", "since": "2026-01-01", "auto": "on"})
        self.assertEqual(r.status_code, 302)
        entry = self.app.store.config()["accounts"]["acc_usd"]
        self.assertEqual(entry, {"currency": "EUR", "since": "2026-01-01", "auto": True})
        # the budget's own currency is refused as an account currency
        r = self.c.post("/accounts/acc_usd/edit",
                        data={"csrf": self.csrf("/accounts/acc_usd/edit"), "currency": "DKK"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.app.store.config()["accounts"]["acc_usd"]["currency"], "EUR")

    def test_switching_budget_clears_stale_account_mappings(self):
        self.full_flow()
        self.assertEqual(len(self.app.store.config()["accounts"]), 1)
        fake = self.fake
        original = fake.call

        def call(method, path, payload=None):
            if path == "/plans":
                return {"data": {"plans": [{"id": PLAN, "name": "Test Budget"},
                                           {"id": "plan2", "name": "Other Budget"}]}}
            if path == "/plans/plan2":
                return {"data": {"plan": {"id": "plan2", "name": "Other Budget",
                                          "currency_format": {"iso_code": "EUR"}}}}
            return original(method, path, payload)

        fake.call = call
        html = self.c.get("/plan").get_data(as_text=True)
        self.assertIn("Other Budget", html)
        r = self.c.post("/plan", data={"csrf": self.csrf("/plan"), "plan_id": "plan2"})
        self.assertEqual(r.status_code, 302)
        cfg = self.app.store.config()
        self.assertEqual(cfg["plan_id"], "plan2")
        self.assertEqual(cfg["accounts"], {})

    def test_session_cookie_is_secure_only_over_https(self):
        self.full_flow()
        # a POST sets a flash, which rewrites the session cookie
        plain = self.c.post("/accounts/acc_usd/auto",
                            data={"csrf": self.csrf("/")},
                            headers={"X-Forwarded-Proto": "http"})
        self.assertNotIn("Secure", plain.headers.get("Set-Cookie", ""))
        self.assertFalse(self.app.config["SESSION_COOKIE_SECURE"])
        proxied = self.c.post("/accounts/acc_usd/auto",
                              data={"csrf": self.csrf("/")},
                              headers={"X-Forwarded-Proto": "https"})
        self.assertIn("Secure", proxied.headers.get("Set-Cookie", ""))
        self.assertTrue(self.app.config["SESSION_COOKIE_SECURE"])

    def test_unknown_account_is_404(self):
        self.do_setup()
        self.c.post("/plan", data={"csrf": self.csrf("/plan"), "plan_id": PLAN})
        self.assertEqual(self.c.get("/accounts/nope").status_code, 404)


if __name__ == "__main__":
    unittest.main()

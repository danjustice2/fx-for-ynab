"""The scheduler: driven entirely by config the UI writes, not by env vars."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from ratefold_for_ynab import api
from ratefold_for_ynab.store import Store
from ratefold_for_ynab.web import auto_due, create_app, run_auto, scheduler_tick

from test_web import PLAN, PRISTINE, RATE, TXNS, FakeApi


class Due(unittest.TestCase):
    @staticmethod
    def cfg(interval, auto=True, extra_budget=False):
        budgets = {"p1": {"name": "One", "base": "DKK",
                          "accounts": {"a": {"currency": "USD", "auto": auto}}}}
        if extra_budget:
            budgets["p2"] = {"name": "Two", "base": "EUR",
                             "accounts": {"b": {"currency": "GBP", "auto": auto}}}
        return {"auto_interval_min": interval, "budgets": budgets}

    def test_off_means_off(self):
        self.assertFalse(auto_due(self.cfg(0), None, 1000))

    def test_no_account_flagged_means_nothing_to_do(self):
        self.assertFalse(auto_due(self.cfg(60, auto=False), None, 1000))

    def test_first_run_is_due_then_the_interval_has_to_pass(self):
        cfg = self.cfg(60)
        self.assertTrue(auto_due(cfg, None, 1000))
        self.assertFalse(auto_due(cfg, 1000, 1000 + 59 * 60))
        self.assertTrue(auto_due(cfg, 1000, 1000 + 60 * 60))

    def test_junk_values_do_not_wedge_the_loop(self):
        self.assertFalse(auto_due(self.cfg("abc"), None, 1000))

    def test_interval_change_is_picked_up_without_a_restart(self):
        cfg = self.cfg(0)
        self.assertFalse(auto_due(cfg, 0, 3600))
        cfg["auto_interval_min"] = 15
        self.assertTrue(auto_due(cfg, 0, 3600))

    def test_a_flag_in_any_budget_counts(self):
        self.assertTrue(auto_due(self.cfg(60, extra_budget=True), None, 1000))
        both_off = {"auto_interval_min": 60,
                    "budgets": {"p1": {"accounts": {"a": {"currency": "USD"}}},
                                "p2": {"accounts": {"b": {"currency": "GBP"}}}}}
        self.assertFalse(auto_due(both_off, None, 1000))


class SchedulerUsesTheRunLog(unittest.TestCase):
    """A restart must not immediately convert again: the last auto pass is in sqlite."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fake = FakeApi()
        for k, v in PRISTINE.items():          # the fake rewrites memos on PUT
            TXNS[k] = [dict(t) for t in v]
        self.p = patch.object(api.Ynab, "call",
                              lambda s, m, path, payload=None: self.fake.call(m, path, payload))
        self.p.start()
        self.addCleanup(self.p.stop)
        self.r = patch("ratefold_for_ynab.api.rate_for", return_value=(RATE, "2026-12-04", "ECB"))
        self.r.start()
        self.addCleanup(self.r.stop)
        self.app = create_app(Store(Path(self.tmp.name)), scheduler=False)
        st = self.app.store
        st.put_token("test-token")
        st.update_config(auto_interval_min=60,
                         budgets={PLAN: {"name": "Test Budget", "base": "DKK",
                                         "fee_category_id": None,
                                         "accounts": {"acc_usd": {"currency": "USD",
                                                                  "auto": True}}}})

    def test_last_auto_at_starts_empty_and_records_a_pass(self):
        st = self.app.store
        self.assertIsNone(st.last_auto_at())
        done = run_auto(self.app)
        self.assertEqual(done, [{"account_id": "acc_usd", "converted": 2}])
        stamp = st.last_auto_at()
        self.assertIsNotNone(stamp)
        self.assertLess(abs(stamp - time.time()), 60)
        # and the pass is idempotent: nothing left, nothing logged
        self.assertEqual(run_auto(self.app), [])
        self.assertEqual(st.last_auto_at(), stamp)

    def test_tick_converts_once_and_then_waits(self):
        self.assertEqual(scheduler_tick(self.app), [{"account_id": "acc_usd", "converted": 2}])
        self.assertEqual(scheduler_tick(self.app), [])          # interval has not elapsed

    def test_tick_does_nothing_with_no_schedule(self):
        st = self.app.store
        cfg = st.config()
        cfg["auto_interval_min"] = 0
        st.save_config(cfg)
        self.assertEqual(scheduler_tick(self.app), [])
        self.assertEqual(self.fake.puts, [])

    def test_laptop_case_first_tick_after_downtime_catches_up(self):
        # the app was off for three days: last auto pass is old, nothing since
        st = self.app.store
        st.log_run(account_id="acc_usd", account_name="Wise USD", currency="USD",
                   base="DKK", rate=RATE, rate_date="2026-12-01", source="ECB",
                   converted=0, skipped=5, fees=0, errors=[], trigger="auto",
                   plan_id=PLAN)
        with patch("ratefold_for_ynab.store.Store.last_auto_at",
                   return_value=time.time() - 3 * 86400):
            self.assertEqual(scheduler_tick(self.app),
                             [{"account_id": "acc_usd", "converted": 2}])

    def test_due_respects_the_recorded_pass(self):
        st = self.app.store
        run_auto(self.app)
        cfg = st.config()
        self.assertFalse(auto_due(cfg, st.last_auto_at(), time.time()))
        self.assertTrue(auto_due(cfg, st.last_auto_at(), time.time() + 61 * 60))


if __name__ == "__main__":
    unittest.main()

"""The scheduler: driven entirely by config the UI writes, not by env vars."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from ynabfx import api
from ynabfx.store import Store
from ynabfx.web import auto_due, create_app, run_auto

from test_web import PLAN, RATE, FakeApi


class Due(unittest.TestCase):
    def test_off_means_off(self):
        cfg = {"auto_interval_min": 0, "accounts": {"a": {"currency": "USD", "auto": True}}}
        self.assertFalse(auto_due(cfg, None, 1000))

    def test_no_account_flagged_means_nothing_to_do(self):
        cfg = {"auto_interval_min": 60, "accounts": {"a": {"currency": "USD"}}}
        self.assertFalse(auto_due(cfg, None, 1000))

    def test_first_run_is_due_then_the_interval_has_to_pass(self):
        cfg = {"auto_interval_min": 60, "accounts": {"a": {"currency": "USD", "auto": True}}}
        self.assertTrue(auto_due(cfg, None, 1000))
        self.assertFalse(auto_due(cfg, 1000, 1000 + 59 * 60))
        self.assertTrue(auto_due(cfg, 1000, 1000 + 60 * 60))

    def test_junk_values_do_not_wedge_the_loop(self):
        cfg = {"auto_interval_min": "abc", "accounts": {"a": {"currency": "USD", "auto": True}}}
        self.assertFalse(auto_due(cfg, None, 1000))

    def test_interval_change_is_picked_up_without_a_restart(self):
        cfg = {"auto_interval_min": 0, "accounts": {"a": {"currency": "USD", "auto": True}}}
        self.assertFalse(auto_due(cfg, 0, 3600))
        cfg["auto_interval_min"] = 15
        self.assertTrue(auto_due(cfg, 0, 3600))


class SchedulerUsesTheRunLog(unittest.TestCase):
    """A restart must not immediately convert again: the last auto pass is in sqlite."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fake = FakeApi()
        self.p = patch.object(api.Ynab, "call",
                              lambda s, m, path, payload=None: self.fake.call(m, path, payload))
        self.p.start()
        self.addCleanup(self.p.stop)
        self.r = patch("ynabfx.api.rate_for", return_value=(RATE, "2026-12-04", "ECB"))
        self.r.start()
        self.addCleanup(self.r.stop)
        self.app = create_app(Store(Path(self.tmp.name)), scheduler=False)
        st = self.app.store
        st.update_config(plan_id=PLAN, base="DKK",
                         accounts={"acc_usd": {"currency": "USD", "auto": True}},
                         auto_interval_min=60)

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

    def test_due_respects_the_recorded_pass(self):
        st = self.app.store
        run_auto(self.app)
        cfg = st.config()
        self.assertFalse(auto_due(cfg, st.last_auto_at(), time.time()))
        self.assertTrue(auto_due(cfg, st.last_auto_at(), time.time() + 61 * 60))


if __name__ == "__main__":
    unittest.main()

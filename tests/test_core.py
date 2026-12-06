"""The conversion rules and the engine. No network: a fake YNAB, fixed rates."""

import unittest
from unittest.mock import patch

from ratefold_for_ynab import api, core

RATE = 6.8842          # 1 USD = 6.8842 DKK, the direction the engine must use
ACCS = {"acct_usd": "USD", "acct_dkk": "DKK"}

_offline = None


def setUpModule():
    """No test may reach the rate feeds. Individual tests re-patch to return data."""
    global _offline
    from unittest.mock import patch as _patch
    _offline = _patch("ratefold_for_ynab.api.rate_series", return_value=({}, ""))
    _offline.start()


def tearDownModule():
    _offline.stop()


class FakeYnab:
    def __init__(self, transactions):
        self.transactions_list = transactions
        self.puts = []

    def transactions(self, plan_id, account_id, since=None):
        return self.transactions_list

    def update_transaction(self, plan_id, txn_id, fields):
        if txn_id == "boom":
            raise api.YnabError("YNAB said no", 422)
        self.puts.append((txn_id, fields))
        for t in self.transactions_list:
            if t["id"] == txn_id:
                t["memo"] = fields["memo"]
        return {"data": {}}


class Marker(unittest.TestCase):
    def test_existing_conversion_is_recognised(self):
        self.assertTrue(core.fx_converted({"memo": "301.01 USD (FX rate: 6.4214)"}))
        self.assertTrue(core.fx_converted({"memo": "note | 12.00 USD (FX rate: 6.9)"}))
        self.assertFalse(core.fx_converted({"memo": "301.01 USD"}))
        self.assertFalse(core.fx_converted({}))


class RmillanCompatibility(unittest.TestCase):
    """Memos written by ynab.rmillan.com must be recognised as converted.

    Its source (mhoad/ynab-multi-currency) writes
    "<amount> <CCY> (FX rate: <rate>)", prepended or appended around an existing
    memo with " · ", and older budgets carry the deprecated "(CX rate: …)".
    """

    def test_prepended_rmillan_memo(self):
        t = {"amount": -100, "memo": "100.00 USD (FX rate: 6.8842)"}
        self.assertTrue(core.fx_converted(t))
        self.assertEqual(core.fx_classify(t, "USD", ACCS, "DKK")[0], "skip")

    def test_appended_rmillan_memo_keeps_the_old_note(self):
        t = {"amount": -100, "memo": "lunch · 100.00 USD (FX rate: 6.8842)"}
        self.assertTrue(core.fx_converted(t))

    def test_deprecated_cx_rate_marker(self):
        t = {"amount": -100, "memo": "100.00 USD (CX rate: 6.77)"}
        self.assertTrue(core.fx_converted(t))
        self.assertEqual(core.fx_classify(t, "USD", ACCS, "DKK")[0], "skip")

    def test_rmillan_skip_words(self):
        for memo in ("skip", "Skipped", "skip this one · 100.00 USD", "do not skipjack"):
            action, _ = core.fx_classify({"amount": -1, "memo": memo}, "USD", ACCS, "DKK")
            expected = "convert" if memo == "do not skipjack" else "skip"
            self.assertEqual(action, expected, memo)

    def test_a_budget_converted_entirely_by_rmillan_has_nothing_to_do(self):
        rows = [
            {"id": "1", "amount": -100000, "memo": "100.00 USD (FX rate: 6.8842)"},
            {"id": "2", "amount": -5000, "memo": "skip · 50.00 USD (FX rate: 6.9)"},
            {"id": "3", "amount": -2000, "memo": "20.00 USD (CX rate: 6.7)"},
        ]
        pv_rows = [core.fx_classify(t, "USD", ACCS, "DKK") for t in rows]
        self.assertEqual({a for a, _ in pv_rows}, {"skip"})


class Classify(unittest.TestCase):
    def test_hand_skipped(self):
        for memo in ("(skipped)", "x (SKIPPED) y", "skip", "please skip this"):
            self.assertEqual(core.fx_classify({"memo": memo, "amount": -100}, "USD", ACCS, "DKK")[0],
                             "skip", memo)

    def test_already_converted(self):
        self.assertEqual(core.fx_classify({"memo": "1.00 USD (FX rate: 6.4)", "amount": -6400},
                                          "USD", ACCS, "DKK")[0], "skip")

    def test_reconciliation_and_starting_balance(self):
        for payee in ("Reconciliation Balance Adjustment", "Starting Balance",
                      "Manual Balance Adjustment"):
            self.assertEqual(core.fx_classify({"payee_name": payee, "amount": -100},
                                              "USD", ACCS, "DKK")[0], "skip", payee)

    def test_skipping_on_the_word_skip_does_not_eat_skipjack(self):
        self.assertEqual(core.fx_classify({"memo": "Skipjack tuna", "amount": -100},
                                          "USD", ACCS, "DKK")[0], "convert")

    def test_transfer_across_currencies_is_left_alone(self):
        t = {"amount": -100, "transfer_account_id": "acct_dkk"}
        self.assertEqual(core.fx_classify(t, "USD", ACCS, "DKK"),
                         ("skip", "transfer to a DKK account"))

    def test_transfer_inside_one_currency_is_converted(self):
        t = {"amount": -100, "transfer_account_id": "acct_usd"}
        self.assertEqual(core.fx_classify(t, "USD", ACCS, "DKK"),
                         ("convert", "transfer inside the same currency"))

    def test_unknown_transfer_target_is_treated_as_budget_currency(self):
        self.assertEqual(core.fx_classify({"amount": -100, "transfer_account_id": "other"},
                                          "USD", ACCS, "DKK")[0], "skip")

    def test_zero_amount(self):
        self.assertEqual(core.fx_classify({"amount": 0}, "USD", ACCS, "DKK"),
                         ("skip", "zero amount"))

    def test_plain_transaction(self):
        self.assertEqual(core.fx_classify({"amount": -123456}, "USD", ACCS, "DKK"),
                         ("convert", ""))


class Fields(unittest.TestCase):
    def test_amount_and_marker(self):
        f = core.fx_fields({"amount": -123456, "memo": ""}, RATE, "USD", None, None)
        self.assertEqual(f["amount"], -849896)                     # -123.456 USD x 6.8842
        self.assertEqual(f["memo"], "-123.46 USD (FX rate: 6.8842)")

    def test_existing_memo_is_kept_in_front(self):
        f = core.fx_fields({"amount": -100000, "memo": "groceries"}, RATE, "USD", None, None)
        self.assertEqual(f["memo"], "groceries | -100.00 USD (FX rate: 6.8842)")

    def test_split_keeps_the_ratio_and_sums_to_the_parent(self):
        t = {"amount": -1830700, "memo": "",
             "subtransactions": [{"amount": -1600000, "category_id": "catA", "memo": ""},
                                 {"amount": -230700, "category_id": "catB", "memo": ""}]}
        f = core.fx_fields(t, RATE, "USD", None, None)
        subs = f["subtransactions"]
        self.assertEqual(sum(s["amount"] for s in subs), f["amount"])
        self.assertAlmostEqual(subs[0]["amount"] / -1600000, RATE, places=4)
        self.assertAlmostEqual(subs[1]["amount"] / -230700, RATE, places=4)

    def test_fee_is_scaled_from_units_to_milliunits(self):
        f = core.fx_fields({"amount": -500000, "memo": "fee: 3.50"}, RATE, "USD", 3.5, "feeCat")
        subs = f["subtransactions"]
        self.assertEqual(subs[1]["amount"], 24095)                 # 3.50 USD = 24.095 DKK
        self.assertEqual(subs[1]["category_id"], "feeCat")
        self.assertEqual(sum(s["amount"] for s in subs), f["amount"])
        self.assertEqual(subs[0]["amount"], f["amount"] - 24095)

    def test_negative_fee_note_still_means_a_fee(self):
        f = core.fx_fields({"amount": -500000, "memo": "fee: -3.50"}, RATE, "USD", -3.5, "feeCat")
        self.assertEqual(f["subtransactions"][1]["amount"], 24095)

    def test_fee_on_a_transfer_is_reported_not_split(self):
        f = core.fx_fields({"amount": -500000, "memo": "fee: 3.50",
                            "transfer_account_id": "acct_usd"}, RATE, "USD", 3.5, "feeCat")
        self.assertNotIn("subtransactions", f)
        self.assertIn("fee on a transfer", f["fee_note"])

    def test_rounding_absorbed_by_last_split_line(self):
        t = {"amount": -100, "memo": "",
             "subtransactions": [{"amount": -33, "category_id": "a"},
                                 {"amount": -33, "category_id": "b"},
                                 {"amount": -34, "category_id": "c"}]}
        f = core.fx_fields(t, RATE, "USD", None, None)
        self.assertEqual(sum(s["amount"] for s in f["subtransactions"]), f["amount"])

    def test_fee_from_memo(self):
        self.assertEqual(core.fee_from_memo("Transfer, fee: 3,50"), 3.5)
        self.assertEqual(core.fee_from_memo("fee=12"), 12.0)
        self.assertIsNone(core.fee_from_memo("no fee here"))
        self.assertIsNone(core.fee_from_memo(None))


class ConfigShape(unittest.TestCase):
    def test_plain_string_and_object_entries(self):
        accounts = {"a": "USD", "b": {"currency": "eur", "auto": True}, "c": {}}
        self.assertEqual(core.account_map(accounts), {"a": "USD", "b": "EUR"})
        self.assertEqual(core.entry_meta(accounts["b"]), {"currency": "eur", "auto": True})

    def test_budgets_keep_their_own_base_and_accounts(self):
        cfg = {"budgets": {
            "p1": {"name": "Home", "base": "DKK", "fee_category_id": "c1",
                   "accounts": {"a": {"currency": "USD"}}},
            "p2": {"name": "Abroad", "base": "EUR", "fee_category_id": None,
                   "accounts": {"b": "GBP"}},
        }}
        refs = core.all_accounts(cfg)
        self.assertEqual([(r.plan_id, r.account_id, r.base, r.currency) for r in refs],
                         [("p1", "a", "DKK", "USD"), ("p2", "b", "EUR", "GBP")])
        self.assertEqual(core.find_account(cfg, "b").plan_name, "Abroad")
        self.assertIsNone(core.find_account(cfg, "nope"))
        # the transfer map must be scoped: p2's accounts are not targets for p1
        self.assertEqual(core.account_map(cfg["budgets"]["p1"]["accounts"]), {"a": "USD"})


class OtherConvertersMemos(unittest.TestCase):
    """Both existing converters write "(FX rate: …)"; a switch must not re-convert.

    Shapes taken from their own documentation: rmillan writes "(FX rate: 6.8842)"
    and older budgets carry "(CX rate: …)"; Currency Converter for YNAB writes
    "-1,817 JPY (FX rate: 0.0087987)" — thousands separator, seven decimals.
    """

    CASES = [
        "-1,817 JPY (FX rate: 0.0087987)",
        "groceries | -1,817 JPY (FX rate: 0.0087987)",
        "-1,817 JPY (FX rate: 0.0087987) · groceries",
        "-100.00 USD (CX rate: 6.4214)",
        "301.01 USD (FX rate: 6.4214)",
    ]

    def test_every_shape_counts_as_converted(self):
        for memo in self.CASES:
            with self.subTest(memo=memo):
                t = {"id": "x", "date": "2025-03-03", "amount": -1817000,
                     "memo": memo, "payee_name": "Tokyo"}
                self.assertTrue(core.fx_converted(t))
                self.assertEqual(core.fx_classify(t, "JPY", {}, "DKK"),
                                 ("skip", "already converted"))

    def test_a_memo_that_merely_mentions_a_rate_is_not_a_marker(self):
        t = {"id": "y", "date": "2025-03-03", "amount": -1817000,
             "memo": "asked about the FX rate at the bank", "payee_name": "Tokyo"}
        self.assertFalse(core.fx_converted(t))


class DateAccurateRates(unittest.TestCase):
    """A 2025 transaction converted at 2026's rate is wrong. Each row gets its date."""

    def setUp(self):
        self.txns = [
            {"id": "a", "date": "2025-03-03", "amount": -100000, "memo": "", "payee_name": "March"},
            {"id": "b", "date": "2025-03-07", "amount": -100000, "memo": "", "payee_name": "Friday"},
            {"id": "c", "date": "2025-03-08", "amount": -100000, "memo": "", "payee_name": "Saturday"},
        ]
        self.ynab = FakeYnab(self.txns)
        self.series = {"2025-03-03": 6.50, "2025-03-06": 6.60, "2025-03-07": 6.70}

    def preview(self, series=None):
        with patch("ratefold_for_ynab.api.rate_for", return_value=(6.90, "2026-12-04", "ECB")), \
             patch("ratefold_for_ynab.api.rate_series", return_value=(series if series is not None
                                                               else self.series, "ECB")):
            return core.preview(self.ynab, "plan", "acct_usd", "USD", "DKK", ACCS)

    def test_each_row_gets_the_rate_of_its_own_date(self):
        pv = self.preview()
        self.assertTrue(pv.date_accurate)
        rows = {r.transaction["id"]: r for r in pv.todo}
        self.assertEqual(rows["a"].rate, 6.50)
        self.assertEqual(rows["b"].rate, 6.70)
        self.assertEqual(rows["a"].converted, -650000)
        self.assertEqual(rows["b"].converted, -670000)

    def test_a_weekend_uses_the_last_published_day(self):
        pv = self.preview()
        sat = next(r for r in pv.todo if r.transaction["id"] == "c")
        self.assertEqual(sat.rate, 6.70)          # Friday 7 March
        self.assertEqual(sat.rate_date, "2025-03-07")

    def test_without_a_series_every_row_keeps_the_current_rate(self):
        pv = self.preview(series={})
        self.assertFalse(pv.date_accurate)
        self.assertEqual({r.rate for r in pv.todo}, {6.90})
        self.assertEqual({r.rate_date for r in pv.todo}, {"2026-12-04"})

    def test_apply_writes_each_rows_own_rate_into_the_memo(self):
        pv = self.preview()
        with patch("ratefold_for_ynab.api.rate_for", return_value=(6.90, "2026-12-04", "ECB")), \
             patch("ratefold_for_ynab.api.rate_series", return_value=(self.series, "ECB")):
            core.apply(self.ynab, "plan", "acct_usd", "USD", "DKK", ACCS,
                       6.90, "2026-12-04", rows=pv.todo)
        written = dict(self.ynab.puts)
        self.assertEqual(written["a"]["amount"], -650000)
        self.assertIn("(FX rate: 6.5000)", written["a"]["memo"])
        self.assertIn("(FX rate: 6.7000)", written["b"]["memo"])

    def test_a_small_rate_keeps_its_digits(self):
        # 1 JPY = 0.0087987 DKK: four decimals would say 0.0088 and lose 0.2%
        self.assertEqual(core.fmt_rate(0.0087987), "0.0087987")
        self.assertEqual(core.fmt_rate(6.8842), "6.8842")


class PreviewAndApply(unittest.TestCase):
    def setUp(self):
        self.txns = [
            {"id": "t1", "date": "2026-12-01", "amount": -100000, "memo": "", "payee_name": "Amazon"},
            {"id": "t2", "date": "2026-12-01", "amount": -5000, "memo": "(skipped)",
             "payee_name": "Manual"},
            {"id": "t3", "date": "2026-12-02", "amount": -20000,
             "memo": "1.00 USD (FX rate: 6.4)", "payee_name": "Old"},
            {"id": "t4", "date": "2026-12-02", "amount": -30000, "memo": "",
             "payee_name": "Transfer", "transfer_account_id": "acct_dkk"},
            {"id": "t5", "date": "2026-12-03", "amount": -50000, "memo": "fee: 3.50",
             "payee_name": "Wise"},
        ]
        self.ynab = FakeYnab(self.txns)

    def pv(self):
        # the feed is asked how many DKK one USD is worth
        with patch("ratefold_for_ynab.api.rate_for", return_value=(RATE, "2026-12-04", "ECB")) as r:
            pv = core.preview(self.ynab, "plan", "acct_usd", "USD", "DKK", ACCS)
            self.assertEqual(r.call_args.args[:2], ("USD", "DKK"))
        return pv

    def test_rate_direction_is_base_per_unit(self):
        pv = self.pv()
        self.assertEqual(pv.rate, RATE)
        row = next(r for r in pv.rows if r.transaction["id"] == "t1")
        self.assertEqual(row.converted, -688420)      # -688.42 DKK, not -14.45
        self.assertEqual(pv.todo[0].transaction["date"] <= pv.todo[-1].transaction["date"], True)

    def test_a_feed_in_the_wrong_direction_cannot_produce_a_usable_rate(self):
        # the bug shipped once: asking DKK->USD gives 0.14453 for USD/DKK and
        # every amount comes out ~48x too small. Preview must ask USD->DKK, and
        # if a feed ever answers with the inverse, the result is not plausible.
        with patch("ratefold_for_ynab.api.rate_for", return_value=(0.14453, "2026-12-04", "ECB")):
            pv = core.preview(self.ynab, "plan", "acct_usd", "USD", "DKK", ACCS)
        self.assertLess(pv.rate, 1)                 # inverse answer
        converted = next(r for r in pv.rows if r.transaction["id"] == "t1").converted
        self.assertGreater(converted, -100000)      # smaller than the source: nonsense
        # ... and the real direction is what the engine asks for
        self.pv()

    def test_preview_counts_and_reasons(self):
        pv = self.pv()
        self.assertEqual(len(pv.rows), 5)
        self.assertEqual(sorted(r.transaction["id"] for r in pv.todo), ["t1", "t5"])
        self.assertEqual(pv.skipped, {"marked skip in the memo": 1, "already converted": 1,
                                      "transfer to a DKK account": 1})
        self.assertEqual(pv.total_converted, -688420 + -344210)

    def test_apply_writes_both_and_is_then_idempotent(self):
        pv = self.pv()
        with patch("ratefold_for_ynab.api.rate_for", return_value=(RATE, "2026-12-04", "ECB")):
            result = core.apply(self.ynab, "plan", "acct_usd", "USD", "DKK", ACCS,
                                pv.rate, pv.rate_date, fee_category="feeCat", rows=pv.todo)
        self.assertEqual(result["converted"], 2)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["fees"], 1)
        written = dict(self.ynab.puts)
        self.assertEqual(written["t1"]["amount"], -688420)
        self.assertIn("(FX rate: 6.8842)", written["t1"]["memo"])
        self.assertEqual([s["amount"] for s in written["t5"]["subtransactions"]],
                         [-368305, 24095])
        # second pass: nothing left, because the marker memo is now there
        with patch("ratefold_for_ynab.api.rate_for", return_value=(RATE, "2026-12-04", "ECB")):
            again = core.preview(self.ynab, "plan", "acct_usd", "USD", "DKK", ACCS)
        self.assertEqual(again.todo, [])

    def test_apply_collects_per_transaction_errors_instead_of_stopping(self):
        pv = self.pv()
        rows = pv.todo
        rows.append(core.Row(transaction={"id": "boom", "amount": -1000, "memo": "",
                                          "date": "2026-12-04"},
                             action="convert", reason="", converted=-6884))
        with patch("ratefold_for_ynab.api.rate_for", return_value=(RATE, "2026-12-04", "ECB")):
            result = core.apply(self.ynab, "plan", "acct_usd", "USD", "DKK", ACCS,
                                pv.rate, pv.rate_date, rows=rows)
        self.assertEqual(result["converted"], 2)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["errors"][0]["transaction_id"], "boom")


if __name__ == "__main__":
    unittest.main()

"""Tests for the conversion rules. No network: rates are supplied as numbers."""

import unittest

import ynab_fx as fx

RATE = 6.8842          # 1 USD -> DKK, as used in the split from neosbank
ACCS = {"acct_usd": "USD", "acct_dkk": "DKK"}


class Marker(unittest.TestCase):
    def test_existing_conversion_is_recognised(self):
        self.assertTrue(fx.fx_converted({"memo": "301.01 USD (FX rate: 6.4214)"}))
        self.assertTrue(fx.fx_converted({"memo": "note | 12.00 USD (FX rate: 6.9)"}))
        self.assertFalse(fx.fx_converted({"memo": "301.01 USD"}))
        self.assertFalse(fx.fx_converted({}))


class Classify(unittest.TestCase):
    def test_hand_skipped(self):
        self.assertEqual(fx.fx_classify({"memo": "(skipped)", "amount": -100}, "USD", ACCS, "DKK"),
                         ("skip", "(skipped) in memo"))
        self.assertEqual(fx.fx_classify({"memo": "x (SKIPPED) y", "amount": -100}, "USD", ACCS, "DKK"),
                         ("skip", "(skipped) in memo"))

    def test_already_converted(self):
        t = {"memo": "1.00 USD (FX rate: 6.4)", "amount": -6400}
        self.assertEqual(fx.fx_classify(t, "USD", ACCS, "DKK")[0], "skip")

    def test_reconciliation_and_starting_balance(self):
        for payee in ("Reconciliation Balance Adjustment", "Starting Balance",
                      "Manual Balance Adjustment"):
            self.assertEqual(fx.fx_classify({"payee_name": payee, "amount": -100},
                                            "USD", ACCS, "DKK")[0], "skip", payee)

    def test_transfer_across_currencies_is_left_alone(self):
        t = {"amount": -100, "transfer_account_id": "acct_dkk"}
        self.assertEqual(fx.fx_classify(t, "USD", ACCS, "DKK"),
                         ("skip", "transfer to a DKK account"))

    def test_transfer_inside_one_currency_is_converted(self):
        t = {"amount": -100, "transfer_account_id": "acct_usd"}
        self.assertEqual(fx.fx_classify(t, "USD", ACCS, "DKK"),
                         ("convert", "transfer inside the same currency"))

    def test_unknown_transfer_target_is_treated_as_budget_currency(self):
        t = {"amount": -100, "transfer_account_id": "not_configured"}
        self.assertEqual(fx.fx_classify(t, "USD", ACCS, "DKK")[0], "skip")

    def test_zero_amount(self):
        self.assertEqual(fx.fx_classify({"amount": 0}, "USD", ACCS, "DKK"),
                         ("skip", "zero amount"))

    def test_plain_transaction(self):
        self.assertEqual(fx.fx_classify({"amount": -123456}, "USD", ACCS, "DKK"), ("convert", ""))


class Fields(unittest.TestCase):
    def test_amount_and_marker(self):
        f = fx.fx_fields({"amount": -123456, "memo": ""}, RATE, "USD", None, None)
        self.assertEqual(f["amount"], -849896)                     # -123.456 USD x 6.8842
        self.assertEqual(f["memo"], "-123.46 USD (FX rate: 6.8842)")

    def test_existing_memo_is_kept_in_front(self):
        f = fx.fx_fields({"amount": -100000, "memo": "groceries"}, RATE, "USD", None, None)
        self.assertEqual(f["memo"], "groceries | -100.00 USD (FX rate: 6.8842)")

    def test_split_keeps_the_ratio_and_sums_to_the_parent(self):
        t = {"amount": -1830700, "memo": "",
             "subtransactions": [{"amount": -1600000, "category_id": "catA", "memo": ""},
                                 {"amount": -230700, "category_id": "catB", "memo": ""}]}
        f = fx.fx_fields(t, RATE, "USD", None, None)
        subs = f["subtransactions"]
        self.assertEqual(sum(s["amount"] for s in subs), f["amount"])
        self.assertAlmostEqual(subs[0]["amount"] / -1600000, RATE, places=4)
        self.assertAlmostEqual(subs[1]["amount"] / -230700, RATE, places=4)

    def test_fee_is_scaled_from_units_to_milliunits(self):
        f = fx.fx_fields({"amount": -500000, "memo": "fee: 3.50"}, RATE, "USD", 3.5, "feeCat")
        subs = f["subtransactions"]
        self.assertEqual(subs[1]["amount"], 24095)                 # 3.50 USD = 24.095 DKK
        self.assertEqual(subs[1]["category_id"], "feeCat")
        self.assertEqual(sum(s["amount"] for s in subs), f["amount"])
        self.assertEqual(subs[0]["amount"], f["amount"] - 24095)

    def test_negative_fee_note_still_means_a_fee(self):
        f = fx.fx_fields({"amount": -500000, "memo": "fee: -3.50"}, RATE, "USD", -3.5, "feeCat")
        self.assertEqual(f["subtransactions"][1]["amount"], 24095)

    def test_fee_on_a_transfer_is_reported_not_split(self):
        f = fx.fx_fields({"amount": -500000, "memo": "fee: 3.50",
                          "transfer_account_id": "acct_usd"}, RATE, "USD", 3.5, "feeCat")
        self.assertNotIn("subtransactions", f)
        self.assertIn("fee on a transfer", f["fee_note"])

    def test_rounding_absorbed_by_last_split_line(self):
        t = {"amount": -100, "memo": "",
             "subtransactions": [{"amount": -33, "category_id": "a"},
                                 {"amount": -33, "category_id": "b"},
                                 {"amount": -34, "category_id": "c"}]}
        f = fx.fx_fields(t, RATE, "USD", None, None)
        self.assertEqual(sum(s["amount"] for s in f["subtransactions"]), f["amount"])


if __name__ == "__main__":
    unittest.main()

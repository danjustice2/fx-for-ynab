"""Rate plumbing: ECB first, market feed for the currencies the ECB lacks."""

import unittest
import urllib.error
from unittest.mock import patch

from ratefold_for_ynab import api


class RateDirection(unittest.TestCase):
    def setUp(self):
        api._rate_cache.clear()
        self.addCleanup(api._rate_cache.clear)

    def test_ecb_is_used_when_it_has_the_pair(self):
        with patch("ratefold_for_ynab.api._get_json",
                   return_value={"date": "2026-12-04", "rates": {"DKK": 6.9189}}):
            rate, day, source = api.rate_for("USD", "DKK")
        self.assertEqual(rate, 6.9189)          # base per one unit of the account currency
        self.assertEqual((day, source), ("2026-12-04", "ECB"))

    def test_currency_and_base_order_is_what_we_ask_for(self):
        with patch("ratefold_for_ynab.api._get_json",
                   return_value={"date": "2026-12-04", "rates": {"DKK": 6.9189}}) as gj:
            api.rate_for("USD", "DKK")
        self.assertIn("base=USD", gj.call_args.args[0])
        self.assertIn("symbols=DKK", gj.call_args.args[0])

    def test_market_feed_covers_what_the_ecb_does_not(self):
        def fake(url):
            if "frankfurter" in url:
                raise urllib.error.HTTPError(url, 404, "not found", {}, None)
            return {"date": "2026-12-05", "ngn": {"dkk": 0.005091}}
        with patch("ratefold_for_ynab.api._get_json", side_effect=fake):
            rate, day, source = api.rate_for("NGN", "DKK")
        self.assertAlmostEqual(rate, 0.005091)
        self.assertEqual((day, source), ("2026-12-05", "market"))

    def test_unknown_pair_raises_instead_of_guessing(self):
        with patch("ratefold_for_ynab.api._get_json",
                   side_effect=urllib.error.URLError("no network")):
            with self.assertRaises(api.YnabError):
                api.rate_for("XXX", "DKK")

    def test_pair_is_cached(self):
        calls = []

        def fake(url):
            calls.append(url)
            return {"date": "2026-12-04", "rates": {"DKK": 6.9189}}
        with patch("ratefold_for_ynab.api._get_json", side_effect=fake):
            api.rate_for("USD", "DKK")
            api.rate_for("USD", "DKK")
        self.assertEqual(len(calls), 1)


class Categories(unittest.TestCase):
    def test_categories_are_read_from_their_group(self):
        # the shape that broke the fee picker: no flat data["categories"]
        payload = {"data": {"category_groups": [
            {"id": "g1", "name": "Fees", "internal": False,
             "categories": [{"id": "c1", "name": "Bank fees", "hidden": False},
                            {"id": "c2", "name": "Hidden", "hidden": True}]},
            {"id": "g2", "name": "Internal Master Category", "internal": True,
             "categories": [{"id": "c3", "name": "Inflow: Ready to Assign"}]},
            {"id": "g3", "name": "Gone", "deleted": True, "categories": []},
        ]}}
        client = api.Ynab("x")
        with patch.object(client, "call", return_value=payload):
            cats = client.categories("p")
        self.assertEqual([c["id"] for c in cats], ["c1", "c2"])
        self.assertEqual(cats[0]["group"], "Fees")
        self.assertTrue(cats[1]["hidden"])
        self.assertNotIn("c3", [c["id"] for c in cats])       # internal group excluded

    def test_internal_groups_can_be_asked_for(self):
        payload = {"data": {"category_groups": [
            {"id": "g2", "name": "Internal", "internal": True,
             "categories": [{"id": "c3", "name": "Inflow"}]}]}}
        client = api.Ynab("x")
        with patch.object(client, "call", return_value=payload):
            cats = client.categories("p", include_internal=True)
        self.assertEqual([c["id"] for c in cats], ["c3"])


class Caching(unittest.TestCase):
    """How many HTTP calls we actually make. The feeds are daily; be polite."""

    def setUp(self):
        api._rate_cache.clear()
        self.addCleanup(api._rate_cache.clear)
        self.calls = []

    def _feed(self, url):
        self.calls.append(url)
        return {"date": "2026-12-04", "rates": {"DKK": 6.9189}}

    def test_one_fetch_per_pair_no_matter_how_many_conversions(self):
        with patch("ratefold_for_ynab.api._get_json", side_effect=self._feed):
            for _ in range(5):
                api.rate_for("USD", "DKK")
            api.rate_for("GBP", "DKK")
        self.assertEqual(len(self.calls), 2)            # one per pair, not per use

    def test_ttl_is_day_scale_not_hour_scale(self):
        self.assertGreaterEqual(api.RATE_TTL, 6 * 3600)
        self.assertLessEqual(api.RATE_TTL, 24 * 3600)

    def test_expired_entry_is_refreshed(self):
        with patch("ratefold_for_ynab.api._get_json", side_effect=self._feed):
            api.rate_for("USD", "DKK")
            # the pair cache and the rate table age out together
            for k, (stamp, day, table) in list(api._rate_cache.items()):
                api._rate_cache[k] = (stamp - api.RATE_TTL - 1, day, table)
            api.rate_for("USD", "DKK")
        self.assertEqual(len(self.calls), 2)

    def test_feed_outage_falls_back_to_the_last_rate(self):
        with patch("ratefold_for_ynab.api._get_json", side_effect=self._feed):
            rate, day, source = api.rate_for("USD", "DKK")
        for k, (stamp, d, out) in list(api._rate_cache.items()):
            api._rate_cache[k] = (stamp - api.RATE_TTL - 1, d, out)
        with patch("ratefold_for_ynab.api._get_json", side_effect=urllib.error.URLError("down")):
            rate2, day2, source2 = api.rate_for("USD", "DKK")
        self.assertEqual((rate2, day2, source2), (rate, day, source))

    def test_outage_with_nothing_cached_is_an_error_not_a_guess(self):
        with patch("ratefold_for_ynab.api._get_json", side_effect=urllib.error.URLError("down")):
            with self.assertRaises(api.YnabError):
                api.rate_for("USD", "DKK")


class CurrencyList(unittest.TestCase):
    def setUp(self):
        api._rate_cache.clear()
        self.addCleanup(api._rate_cache.clear)

    def test_fiat_filter_keeps_naira_drops_crypto(self):
        def fake(url):
            if url.endswith("/currencies"):
                return {"USD": "United States Dollar", "DKK": "Danish Krone"}
            return {"usd": "US Dollar", "ngn": "Nigerian Naira", "inr": "Indian Rupee",
                    "1inch": "1inch", "aave": "Aave", "doge": "Dogecoin", "btc": "Bitcoin"}
        with patch("ratefold_for_ynab.api._get_json", side_effect=fake):
            table = api.currencies()
        self.assertIn("NGN", table)
        self.assertIn("INR", table)
        self.assertIn("USD", table)
        for crypto in ("1INCH", "AAVE", "DOGE", "BTC"):
            self.assertNotIn(crypto, table)

    def test_falls_back_to_the_ecb_set_when_the_market_feed_is_down(self):
        def fake(url):
            if url.endswith("/currencies"):
                return {"USD": "United States Dollar", "DKK": "Danish Krone"}
            raise urllib.error.URLError("offline")
        with patch("ratefold_for_ynab.api._get_json", side_effect=fake):
            table = api.currencies()
        self.assertEqual(set(table), {"USD", "DKK"})


if __name__ == "__main__":
    unittest.main()

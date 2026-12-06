"""Sealing the token with the password: round trip, wrong password, no plaintext."""

import json
import tempfile
import unittest
from pathlib import Path

from ratefold_for_ynab import secrets as sealing
from ratefold_for_ynab.store import Store


class SealRoundTrip(unittest.TestCase):
    def test_seal_then_unseal(self):
        sealed = sealing.seal("tok-123", "hunter2hunter2")
        self.assertNotIn("tok-123", json.dumps(sealed))
        self.assertEqual(sealing.unseal(sealed, "hunter2hunter2"), "tok-123")

    def test_wrong_password_raises(self):
        sealed = sealing.seal("tok-123", "hunter2hunter2")
        with self.assertRaises(sealing.BadPassword):
            sealing.unseal(sealed, "hunter2hunter3")

    def test_same_password_gives_different_ciphertext(self):
        a = sealing.seal("tok-123", "hunter2hunter2")
        b = sealing.seal("tok-123", "hunter2hunter2")
        self.assertNotEqual(a["blob"], b["blob"])      # salt is random
        self.assertNotEqual(a["salt"], b["salt"])

    def test_tampered_blob_is_rejected(self):
        sealed = sealing.seal("tok-123", "hunter2hunter2")
        sealed["blob"] = sealed["blob"][:-4] + "AAAA"
        with self.assertRaises(sealing.BadPassword):
            sealing.unseal(sealed, "hunter2hunter2")


class StoreSealing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.st = Store(self.root)
        self.addCleanup(self.tmp.cleanup)

    def test_sealed_token_leaves_no_plaintext_and_no_usable_secret_key(self):
        self.st.set_password("hunter2hunter2")
        self.st.seal_token("secret-token-value", "hunter2hunter2")
        raw = self.st.config_path.read_text()
        self.assertNotIn("secret-token-value", raw)
        self.assertIn("token_sealed", raw)
        self.assertNotIn("token_", raw.replace("token_sealed", ""))
        self.assertEqual(self.st.unseal_token("hunter2hunter2"), "secret-token-value")
        # a sealed store deliberately refuses the file fallbacks
        self.assertEqual(self.st.token(), "")

    def test_replacing_a_legacy_token_with_a_sealed_one_removes_the_old_blob(self):
        self.st.put_token("legacy")
        self.assertIn("token", self.st.config())
        self.st.seal_token("legacy", "hunter2hunter2")
        cfg = self.st.config()
        self.assertNotIn("token", cfg)
        self.assertEqual(self.st.unseal_token("hunter2hunter2"), "legacy")

    def test_env_token_still_wins_for_scripts(self):
        import os
        from unittest.mock import patch
        self.st.seal_token("sealed", "hunter2hunter2")
        with patch.dict(os.environ, {"YNAB_TOKEN": "from-env"}):
            self.assertEqual(self.st.token(), "from-env")


if __name__ == "__main__":
    unittest.main()

"""Token discovery. The CLI has to find a token without the web setup having run."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ratefold_for_ynab.store import Store


class LegacyStateDir(unittest.TestCase):
    """0.9 renamed the default state dir; an upgrade must not look like data loss."""

    def test_old_state_dir_is_adopted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "ynab-fx"
            legacy.mkdir()
            (legacy / "config.json").write_text('{"budgets": {}}')
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                os.environ.pop("YNAB_FX_DATA", None)
                Store()
            self.assertTrue((root / "ratefold-for-ynab" / "config.json").is_file())
            self.assertFalse(legacy.exists())

    def test_the_intermediate_name_is_adopted_too(self):
        # 0.9 moved ynab-fx -> fx-for-ynab; 0.11 moved again. Both must be found.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "fx-for-ynab").mkdir()
            (root / "fx-for-ynab" / "config.json").write_text('{"step": 2}')
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                os.environ.pop("YNAB_FX_DATA", None)
                Store()
            self.assertTrue((root / "ratefold-for-ynab" / "config.json").is_file())

    def test_existing_new_dir_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ynab-fx").mkdir()
            (root / "ynab-fx" / "config.json").write_text('{"old": true}')
            (root / "ratefold-for-ynab").mkdir()
            (root / "ratefold-for-ynab" / "config.json").write_text('{"new": true}')
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                os.environ.pop("YNAB_FX_DATA", None)
                Store()
            self.assertIn("new", (root / "ratefold-for-ynab" / "config.json").read_text())


class TokenSources(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.st = Store(self.root)
        self.addCleanup(self.tmp.cleanup)

    def test_env_wins(self):
        self.st.put_token("from-config")
        with patch.dict(os.environ, {"YNAB_TOKEN": "Bearer from-env"}):
            self.assertEqual(self.st.token(), "from-env")

    def test_encrypted_config_is_read_and_not_stored_in_the_clear(self):
        self.st.put_token("from-config")
        self.assertNotIn("from-config", self.st.config_path.read_text())
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.st.token(), "from-config")

    def test_falls_back_to_a_token_file_in_the_data_dir(self):
        (self.root / "ynab.token").write_text("from-file\n")
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.st.token(), "from-file")

    def test_falls_back_to_the_agent_credential(self):
        creds = self.root / ".hermes/credentials"
        creds.mkdir(parents=True)
        (creds / "ynab.token").write_text("from-credentials")
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(Path, "home", return_value=self.root):
            self.assertEqual(self.st.token(), "from-credentials")

    def test_old_single_budget_config_is_migrated_on_open(self):
        import json
        self.st.config_path.write_text(json.dumps({
            "plan_id": "p1", "plan_name": "Old Budget", "base": "DKK",
            "fee_category_id": "cat1", "accounts": {"a": {"currency": "USD"}},
            "auto_interval_min": 60, "password_hash": "x"}))
        reopened = Store(self.root)
        cfg = reopened.config()
        self.assertNotIn("plan_id", cfg)
        self.assertEqual(cfg["auto_interval_min"], 60)
        self.assertEqual(cfg["budgets"], {"p1": {
            "name": "Old Budget", "base": "DKK", "fee_category_id": "cat1",
            "accounts": {"a": {"currency": "USD"}}}})

    def test_migration_is_idempotent(self):
        import json
        self.st.config_path.write_text(json.dumps({"plan_id": "p1", "accounts": {}}))
        Store(self.root)
        once = json.loads(self.st.config_path.read_text())
        Store(self.root)
        self.assertEqual(once, json.loads(self.st.config_path.read_text()))

    def test_no_token_anywhere_is_empty_not_an_error(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(Path, "home", return_value=self.root):
            self.assertEqual(self.st.token(), "")


if __name__ == "__main__":
    unittest.main()

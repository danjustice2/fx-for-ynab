"""Everything that survives a restart: config.json, the token key, the run log."""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from werkzeug.security import check_password_hash, generate_password_hash

from . import secrets as sealing


# 0.9 renamed ynab-fx -> fx-for-ynab and 0.11 renamed again; adopt either
LEGACY_DIRS = ("fx-for-ynab", "ynab-fx")


def _adopt_legacy(root: Path) -> None:
    """0.9 renamed the default state dir; move the old one rather than look empty.

    Only when nobody pointed us somewhere explicit, and only if the new location
    does not exist yet — an existing new dir always wins.
    """
    if os.environ.get("YNAB_FX_DATA") or root.exists():
        return
    for name in LEGACY_DIRS:
        legacy = root.parent / name
        if legacy.is_dir():
            try:
                legacy.rename(root)
            except OSError:
                pass
            else:
                return


def data_dir() -> Path:
    env = os.environ.get("YNAB_FX_DATA")
    if env:
        return Path(env)
    xdg = os.environ.get("XDG_STATE_HOME")
    return Path(xdg) / "ratefold-for-ynab" if xdg else Path.home() / ".local/state/ratefold-for-ynab"


class Store:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else data_dir()
        if root is None:
            _adopt_legacy(self.root)
        self.config_path = self.root / "config.json"
        self.key_path = self.root / "secret.key"
        self.db_path = self.root / "runs.sqlite3"
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass
        self._init_db()
        self._migrate()

    # ---------------------------------------------------------------- config

    def _migrate(self) -> None:
        """Lift an old single-budget config into the budgets{} shape.

        v0.4 and earlier stored plan_id / base / fee_category_id / accounts at
        the top level. One budget has to keep working after the upgrade without
        anyone re-entering their accounts.
        """
        cfg = self.config()
        if "budgets" in cfg:
            return
        plan_id = cfg.pop("plan_id", None)
        if not plan_id:
            return
        cfg["budgets"] = {plan_id: {
            "name": cfg.pop("plan_name", ""),
            "base": cfg.pop("base", "DKK"),
            "fee_category_id": cfg.pop("fee_category_id", None),
            "accounts": cfg.pop("accounts", {}) or {},
        }}
        self.save_config(cfg)

    def config(self) -> dict:
        if not self.config_path.exists():
            return {}
        try:
            return json.loads(self.config_path.read_text())
        except ValueError:
            return {}

    def save_config(self, cfg: dict) -> None:
        tmp = self.config_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, indent=1) + "\n")
        os.chmod(tmp, 0o600)
        tmp.replace(self.config_path)

    def update_config(self, **kw) -> dict:
        cfg = self.config()
        cfg.update(kw)
        self.save_config(cfg)
        return cfg

    # ---------------------------------------------------------------- secrets

    def _key(self) -> bytes:
        if self.key_path.exists():
            return self.key_path.read_bytes().strip()
        key = Fernet.generate_key()
        self.key_path.write_bytes(key)
        os.chmod(self.key_path, 0o600)
        return key

    def put_token(self, token: str) -> None:
        """Legacy: encrypt with the key file that sits beside the config.

        Kept for the CLI and for installs that predate password sealing. It
        protects a leaked config.json, not a leaked data directory.
        """
        cfg = self.config()
        cfg["token"] = Fernet(self._key()).encrypt(token.encode()).decode()
        self.save_config(cfg)

    # ---------------------------------------------------------------- sealed token

    @property
    def is_sealed(self) -> bool:
        return bool(self.config().get("token_sealed"))

    def seal_token(self, token: str, password: str) -> None:
        """Encrypt the token with the password; the key is never written down."""
        cfg = self.config()
        cfg["token_sealed"] = sealing.seal(token, password)
        cfg.pop("token", None)
        self.save_config(cfg)

    def unseal_token(self, password: str) -> str:
        sealed = self.config().get("token_sealed")
        if not sealed:
            raise sealing.BadPassword("no sealed token to unlock")
        return sealing.unseal(sealed, password)

    def token(self) -> str:
        """$YNAB_TOKEN, then the encrypted config value, then the token files.

        The file fallbacks are what the pre-container CLI used, and the README
        still promises them; dropping them here once meant the CLI sent an
        empty bearer token and every call answered 401.
        """
        env = (os.environ.get("YNAB_TOKEN") or "").strip()
        if env:
            return env.removeprefix("Bearer ").strip()
        if self.is_sealed:
            # deliberately no file fallback: a sealed token that also sits in a
            # plaintext file is not sealed at all
            return ""
        blob = (self.config().get("token") or "").strip()
        if blob:
            try:
                return Fernet(self._key()).decrypt(blob.encode()).decode()
            except (InvalidToken, ValueError):
                pass
        for path in (self.root / "ynab.token",
                     Path.home() / ".hermes/credentials/ynab.token"):
            try:
                val = path.read_text().strip().removeprefix("Bearer ").strip()
            except OSError:
                continue
            if val:
                return val
        return ""

    # ---------------------------------------------------------------- password

    @property
    def has_password(self) -> bool:
        return bool(self.config().get("password_hash"))

    def set_password(self, password: str) -> None:
        self.update_config(password_hash=generate_password_hash(password))

    def check_password(self, password: str) -> bool:
        h = self.config().get("password_hash")
        return bool(h) and check_password_hash(h, password)

    def new_session_secret(self) -> str:
        cfg = self.config()
        sec = cfg.get("session_secret")
        if not sec:
            sec = secrets.token_hex(32)
            self.update_config(session_secret=sec)
        return sec

    # ---------------------------------------------------------------- run log

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._db() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                at TEXT NOT NULL,
                plan_id TEXT,
                account_id TEXT NOT NULL,
                account_name TEXT,
                currency TEXT NOT NULL,
                base TEXT NOT NULL,
                rate REAL NOT NULL,
                rate_date TEXT,
                source TEXT NOT NULL DEFAULT 'ECB',
                converted INTEGER NOT NULL,
                skipped INTEGER NOT NULL,
                fees INTEGER NOT NULL DEFAULT 0,
                errors TEXT NOT NULL DEFAULT '[]',
                trigger TEXT NOT NULL DEFAULT 'manual'
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS notices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                at TEXT NOT NULL,
                last_at TEXT NOT NULL,
                level TEXT NOT NULL,
                source TEXT NOT NULL,
                message TEXT NOT NULL,
                detail TEXT,
                count INTEGER NOT NULL DEFAULT 1,
                dismissed_at TEXT
            )""")
            cols = {r[1] for r in c.execute("PRAGMA table_info(runs)")}
            if "source" not in cols:                      # databases from before 0.3
                c.execute("ALTER TABLE runs ADD COLUMN source TEXT NOT NULL DEFAULT 'ECB'")
            if "plan_id" not in cols:                     # databases from before 0.5
                c.execute("ALTER TABLE runs ADD COLUMN plan_id TEXT")

    @contextmanager
    def _db(self):
        conn = self._conn()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def log_run(self, *, account_id: str, account_name: str, currency: str, base: str,
                rate: float, rate_date: str, converted: int, skipped: int, fees: int,
                errors: list, trigger: str = "manual", source: str = "ECB",
                plan_id: str | None = None) -> int:
        with self._db() as c:
            cur = c.execute(
                """INSERT INTO runs (at, plan_id, account_id, account_name, currency, base,
                                     rate, rate_date, source, converted, skipped, fees,
                                     errors, trigger)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), plan_id, account_id,
                 account_name, currency, base, rate, rate_date, source, converted, skipped,
                 fees, json.dumps(errors), trigger))
            return int(cur.lastrowid or 0)

    def runs(self, limit: int = 50) -> list[dict]:
        with self._db() as c:
            rows = c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def run(self, run_id: int) -> dict | None:
        with self._db() as c:
            row = c.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    # ---------------------------------------------------------------- notices

    def note(self, level: str, source: str, message: str, detail: str | None = None) -> int:
        """Record something that went wrong, visible in the UI, not just in logs.

        Identical open notices are collapsed into one row with a count, so a
        scheduler retrying every 30 seconds cannot bury the page in copies.
        """
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self._db() as c:
            row = c.execute(
                """SELECT id, count FROM notices
                   WHERE dismissed_at IS NULL AND level = ? AND source = ? AND message = ?""",
                (level, source, message)).fetchone()
            if row:
                c.execute("UPDATE notices SET count = count + 1, last_at = ?, detail = ? "
                          "WHERE id = ?", (now, detail, row["id"]))
                return int(row["id"])
            cur = c.execute(
                """INSERT INTO notices (at, last_at, level, source, message, detail)
                   VALUES (?,?,?,?,?,?)""", (now, now, level, source, message, detail))
            return int(cur.lastrowid or 0)

    def notices(self, limit: int = 100, open_only: bool = True) -> list[dict]:
        q = "SELECT * FROM notices"
        if open_only:
            q += " WHERE dismissed_at IS NULL"
        q += " ORDER BY last_at DESC, id DESC LIMIT ?"
        with self._db() as c:
            return [dict(r) for r in c.execute(q, (limit,)).fetchall()]

    def dismiss_notice(self, notice_id: int) -> bool:
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self._db() as c:
            cur = c.execute("UPDATE notices SET dismissed_at = ? "
                            "WHERE id = ? AND dismissed_at IS NULL", (now, notice_id))
            return cur.rowcount > 0

    def dismiss_all_notices(self) -> int:
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self._db() as c:
            cur = c.execute("UPDATE notices SET dismissed_at = ? WHERE dismissed_at IS NULL",
                            (now,))
            return cur.rowcount

    def last_auto_at(self) -> float | None:
        """Epoch seconds of the last automatic pass, or None. Lets the scheduler
        survive a container restart without converting again immediately."""
        with self._db() as c:
            row = c.execute("SELECT at FROM runs WHERE trigger = 'auto' "
                            "ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            return None
        try:
            from datetime import datetime, timezone
            return datetime.strptime(row["at"], "%Y-%m-%dT%H:%M:%SZ") \
                .replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            return None

    def last_run(self, account_id: str) -> dict | None:
        with self._db() as c:
            row = c.execute("SELECT * FROM runs WHERE account_id = ? ORDER BY id DESC LIMIT 1",
                            (account_id,)).fetchone()
        return dict(row) if row else None
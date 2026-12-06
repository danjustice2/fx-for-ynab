"""Sealing the YNAB token with the app password.

The token can write to a budget, so it should not be readable from a copy of the
data directory. It is encrypted with a key derived from the password, and the key
is never stored: only the in-memory copy of a running, unlocked process has it.

Consequences, deliberate:
  * a stolen backup of /data is useless without the password
  * after a restart the app is locked until someone signs in, which means an
    unattended auto-conversion pass cannot run in the meantime
  * the password cannot be reset by an admin - nobody can decrypt without it

KDF is scrypt from the standard library (no extra dependency).
"""
from __future__ import annotations

import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken

DEFAULTS = {"n": 2 ** 14, "r": 8, "p": 1}


class BadPassword(Exception):
    """The password did not decrypt the sealed token."""


def _derive(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p,
                        maxmem=132 * 1024 * 1024, dklen=32)
    return base64.urlsafe_b64encode(dk)


def seal(token: str, password: str) -> dict:
    salt = os.urandom(16)
    params = dict(DEFAULTS)
    key = _derive(password, salt, **params)
    return {"v": 1, "kdf": "scrypt", **params,
            "salt": base64.b64encode(salt).decode(),
            "blob": Fernet(key).encrypt(token.encode()).decode()}


def unseal(sealed: dict, password: str) -> str:
    try:
        salt = base64.b64decode(sealed["salt"])
        key = _derive(password, salt, int(sealed["n"]), int(sealed["r"]), int(sealed["p"]))
        return Fernet(key).decrypt(sealed["blob"].encode()).decode()
    except (KeyError, ValueError, TypeError, InvalidToken) as e:
        raise BadPassword("that password does not unlock the saved token") from e

from __future__ import annotations

import base64
import hashlib
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from app.config import ROOT_DIR


KEY_PATH = ROOT_DIR / "data" / "secret.key"


def _load_or_create_key() -> bytes:
    KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
    if KEY_PATH.exists():
        return KEY_PATH.read_bytes().strip()
    # Derive a stable local key file (not committed). Fernet key format.
    raw = base64.urlsafe_b64encode(hashlib.sha256((str(ROOT_DIR) + "|life-agent-local-secret").encode("utf-8")).digest())
    # Better: random key.
    key = Fernet.generate_key()
    KEY_PATH.write_bytes(key)
    return key


def encrypt_text(value: str | None) -> str | None:
    if value is None:
        return None
    f = Fernet(_load_or_create_key())
    return f.encrypt(value.encode("utf-8")).decode("utf-8")


def decrypt_text(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        f = Fernet(_load_or_create_key())
        return f.decrypt(value.encode("utf-8")).decode("utf-8")
    except (InvalidToken, Exception):
        # Backward compat if value was stored unencrypted in dev.
        return value

"""Original resume files on the resume volume, encrypted (AES-256-GCM, app/core/crypto.py).

Each file gets a random name; nothing about the user is in it. The blob is bound to the
user and the name, so a file copied under another name or user does not decrypt. Files
are never served by path: a reader goes through the database row (and its ownership
check) to get the name.
"""

import os
import secrets
import uuid
from pathlib import Path

from app.core.config import get_settings
from app.core.crypto import aad_for, keyring

_TABLE = "resume_files"


def storage_dir() -> Path:
    path = Path(get_settings().resume_storage_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _path(key: str) -> Path:
    # Keys are made here (hex); refuse anything else so a stored value can't escape.
    if not key or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("invalid resume file key")
    return storage_dir() / f"{key}.bin"


def write_file(user_id: uuid.UUID, data: bytes) -> str:
    """Encrypts and stores `data`; returns its key (the random file name)."""
    key = secrets.token_hex(16)
    blob = keyring().encrypt(data, aad_for(_TABLE, user_id, key))
    path = _path(key)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(blob)
    os.replace(tmp, path)
    return key


def read_file(user_id: uuid.UUID, key: str) -> bytes:
    return keyring().decrypt(_path(key).read_bytes(), aad_for(_TABLE, user_id, key))


def delete_file(key: str | None) -> bool:
    """Removes the file if it exists. Idempotent."""
    if not key:
        return False
    try:
        _path(key).unlink()
    except FileNotFoundError:
        return False
    return True

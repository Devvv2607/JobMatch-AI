"""Application-level encryption for personal data at rest: AES-256-GCM (`cryptography`).

Blob layout: b"jm1" | key id (8 bytes) | nonce (12 bytes) | ciphertext + 16-byte tag.

- The key id is the first 8 bytes of SHA-256 of the key, so each ciphertext records which
  key encrypted it, and decryption picks that key from the keyring.
- Associated data binds a ciphertext to its row (for example the table and user id):
  a blob copied into another user's row does not decrypt.
- Keys: PROFILE_ENCRYPTION_KEY (current, encrypts) and PROFILE_ENCRYPTION_PREVIOUS_KEYS
  (comma-separated, decrypt only), each 32 random bytes in base64. Rotation: move the
  old key to the previous list, set a new current key, run `python -m app.ops.reencrypt`,
  then drop the old key. docs/privacy.md has the steps, and the lost-key risk.
- The key is never logged, and errors never include plaintext.
"""

import base64
import binascii
import hashlib
import json
import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import Settings, get_settings
from app.core.errors import AppError

MAGIC = b"jm1"
_KEY_ID_BYTES = 8
_NONCE_BYTES = 12
_HEADER = len(MAGIC) + _KEY_ID_BYTES + _NONCE_BYTES


class EncryptionUnavailableError(AppError):
    """No usable key: the feature that stores personal data is switched off."""

    status_code = 503
    code = "storage_unavailable"


class DecryptionError(Exception):
    """A blob could not be decrypted: unknown key, damaged, or bound to another row.
    Carries no plaintext."""


def parse_key(value: str) -> bytes:
    """32 bytes from standard or URL-safe base64. Raises ValueError otherwise (without
    echoing the value)."""
    text = value.strip()
    padded = text + "=" * (-len(text) % 4)
    for decode in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            raw = decode(padded.encode("ascii"))
        except (binascii.Error, ValueError, UnicodeEncodeError):
            continue
        if len(raw) == 32:
            return raw
    raise ValueError("an encryption key must be 32 random bytes in base64")


def key_id(key: bytes) -> bytes:
    return hashlib.sha256(key).digest()[:_KEY_ID_BYTES]


def new_key() -> str:
    """A fresh key in the form the settings take (for docs and tests)."""
    return base64.b64encode(os.urandom(32)).decode("ascii")


@dataclass(frozen=True)
class Keyring:
    current: bytes
    previous: tuple[bytes, ...] = ()

    @classmethod
    def from_strings(cls, current: str, previous: str = "") -> "Keyring":
        if not current.strip():
            raise EncryptionUnavailableError(
                "Saving profiles is switched off on this server (no encryption key is set)."
            )
        try:
            return cls(
                current=parse_key(current),
                previous=tuple(parse_key(k) for k in previous.split(",") if k.strip()),
            )
        except ValueError as exc:
            raise EncryptionUnavailableError(
                "Saving profiles is switched off on this server (the encryption key is invalid)."
            ) from exc

    @property
    def current_id(self) -> bytes:
        return key_id(self.current)

    def _key_for(self, kid: bytes) -> bytes:
        for key in (self.current, *self.previous):
            if key_id(key) == kid:
                return key
        raise DecryptionError("encrypted with a key this server does not have")

    def encrypt(self, plaintext: bytes, aad: bytes) -> bytes:
        nonce = os.urandom(_NONCE_BYTES)
        sealed = AESGCM(self.current).encrypt(nonce, plaintext, aad)
        return MAGIC + self.current_id + nonce + sealed

    def decrypt(self, blob: bytes, aad: bytes) -> bytes:
        if len(blob) < _HEADER + 16 or not blob.startswith(MAGIC):
            raise DecryptionError("not an encrypted value")
        kid = blob[len(MAGIC) : len(MAGIC) + _KEY_ID_BYTES]
        nonce = blob[len(MAGIC) + _KEY_ID_BYTES : _HEADER]
        try:
            return AESGCM(self._key_for(kid)).decrypt(nonce, blob[_HEADER:], aad)
        except InvalidTag as exc:
            raise DecryptionError("damaged, or stored for another row") from exc

    def is_current(self, blob: bytes) -> bool:
        return blob[len(MAGIC) : len(MAGIC) + _KEY_ID_BYTES] == self.current_id

    def encrypt_json(self, value: Any, aad: bytes) -> bytes:
        return self.encrypt(json.dumps(value, separators=(",", ":")).encode("utf-8"), aad)

    def decrypt_json(self, blob: bytes, aad: bytes) -> Any:
        return json.loads(self.decrypt(blob, aad))


@lru_cache(maxsize=4)
def _keyring(current: str, previous: str) -> Keyring:
    return Keyring.from_strings(current, previous)


def keyring(settings: Settings | None = None) -> Keyring:
    """The keyring for the current settings. Raises EncryptionUnavailableError (503) when
    no valid key is configured."""
    settings = settings or get_settings()
    return _keyring(
        settings.profile_encryption_key.get_secret_value(),
        settings.profile_encryption_previous_keys.get_secret_value(),
    )


def aad_for(table: str, user_id: object, *parts: object) -> bytes:
    """Associated data binding a blob to its table, user and (optionally) row key."""
    return ":".join([table, str(user_id), *(str(p) for p in parts)]).encode("utf-8")

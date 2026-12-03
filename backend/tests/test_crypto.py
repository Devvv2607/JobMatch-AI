"""AES-256-GCM at rest (app/core/crypto.py) and key rotation (app/ops/reencrypt.py)."""

import uuid

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.crypto import (
    DecryptionError,
    EncryptionUnavailableError,
    Keyring,
    keyring,
    new_key,
    parse_key,
)
from app.models import CandidateProfile
from app.ops.reencrypt import reencrypt
from tests.helpers import bearer, register
from tests.test_profile_api import PROFILE


def test_round_trip_and_a_fresh_nonce_each_time() -> None:
    ring = Keyring.from_strings(new_key())
    a = ring.encrypt(b"python, sql", b"t:u")
    b = ring.encrypt(b"python, sql", b"t:u")
    assert a != b
    assert ring.decrypt(a, b"t:u") == ring.decrypt(b, b"t:u") == b"python, sql"
    assert b"python" not in a


def test_a_blob_is_bound_to_its_row() -> None:
    ring = Keyring.from_strings(new_key())
    blob = ring.encrypt(b"secret", b"candidate_profiles:user-a")
    with pytest.raises(DecryptionError):
        ring.decrypt(blob, b"candidate_profiles:user-b")


def test_tampering_is_detected() -> None:
    ring = Keyring.from_strings(new_key())
    blob = bytearray(ring.encrypt(b"secret", b"x"))
    blob[-1] ^= 1
    with pytest.raises(DecryptionError):
        ring.decrypt(bytes(blob), b"x")


def test_previous_keys_decrypt_and_unknown_keys_do_not() -> None:
    old, new = new_key(), new_key()
    blob = Keyring.from_strings(old).encrypt(b"secret", b"x")
    rotated = Keyring.from_strings(new, f" {old} ,")
    assert rotated.decrypt(blob, b"x") == b"secret"
    assert not rotated.is_current(blob)
    with pytest.raises(DecryptionError, match="key this server does not have"):
        Keyring.from_strings(new).decrypt(blob, b"x")


def test_missing_or_invalid_keys_switch_storage_off_without_echoing_the_key() -> None:
    with pytest.raises(EncryptionUnavailableError, match="no encryption key"):
        Keyring.from_strings("  ")
    with pytest.raises(EncryptionUnavailableError, match="invalid") as caught:
        Keyring.from_strings("not-a-key-but-a-secret-looking-string")
    assert "secret-looking" not in str(caught.value)
    with pytest.raises(ValueError, match="32 random bytes"):
        parse_key("c2hvcnQ=")


def test_urlsafe_and_standard_base64_are_both_accepted() -> None:
    raw = bytes(range(250, 256)) * 5 + b"\xfb\xff"
    import base64

    assert parse_key(base64.b64encode(raw).decode()) == raw
    assert parse_key(base64.urlsafe_b64encode(raw).decode().rstrip("=")) == raw


async def test_without_a_key_the_profile_api_answers_503(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import SecretStr

    auth = bearer(await register(client, "nokey@example.com"))
    monkeypatch.setattr(get_settings(), "profile_encryption_key", SecretStr(""))
    response = await client.put("/api/v1/profile", json=PROFILE, headers=auth)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "storage_unavailable"


async def test_rotation_re_encrypts_every_row_under_the_new_key(
    client: httpx.AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import SecretStr

    auth = bearer(await register(client, "rotate@example.com"))
    assert (await client.put("/api/v1/profile", json=PROFILE, headers=auth)).status_code == 200
    mark = {
        "job_id": str(uuid.uuid4()),
        "action": "saved",
        "created_at": "2026-12-01T10:00:00Z",
    }
    await client.post("/api/v1/feedback", json={"items": [mark]}, headers=auth)

    settings = get_settings()
    old = settings.profile_encryption_key.get_secret_value()
    new = new_key()
    monkeypatch.setattr(settings, "profile_encryption_key", SecretStr(new))
    monkeypatch.setattr(settings, "profile_encryption_previous_keys", SecretStr(old))

    out = await reencrypt(session)
    assert (out.profiles, out.feedback, out.already_current) == (1, 1, 0)
    assert (await reencrypt(session)).already_current == 2  # idempotent

    # The old key can go: everything reads with the new one alone.
    monkeypatch.setattr(settings, "profile_encryption_previous_keys", SecretStr(""))
    blob = await session.scalar(select(CandidateProfile.data_encrypted))
    assert blob is not None and keyring().is_current(blob)
    got = await client.get("/api/v1/profile", headers=auth)
    assert (
        got.status_code == 200 and got.json()["profile"]["skills"] == PROFILE["profile"]["skills"]
    )
    marks = await client.get("/api/v1/feedback", headers=auth)
    assert [m["job_id"] for m in marks.json()] == [mark["job_id"]]


async def test_a_profile_under_a_lost_key_is_reported_unreadable_not_leaked(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import SecretStr

    auth = bearer(await register(client, "lost@example.com"))
    await client.put("/api/v1/profile", json=PROFILE, headers=auth)
    monkeypatch.setattr(get_settings(), "profile_encryption_key", SecretStr(new_key()))
    response = await client.get("/api/v1/profile", headers=auth)
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "stored_data_unreadable"
    assert "Python" not in response.text


def test_production_refuses_a_missing_or_malformed_key_without_echoing_it() -> None:
    from pydantic import SecretStr, ValidationError

    from app.core.config import Settings

    def production(key: str, previous: str = "") -> Settings:
        return Settings(
            environment="production",
            jwt_secret="x" * 48,
            cookie_secure=True,
            profile_encryption_key=SecretStr(key),
            profile_encryption_previous_keys=SecretStr(previous),
        )

    for bad in ("", "not-base64-and-not-32-bytes"):
        with pytest.raises(ValidationError) as caught:
            production(bad)
        assert "not-base64" not in str(caught.value)
    good = new_key()
    with pytest.raises(ValidationError):
        production(good, previous="short")
    production(good)

"""Re-encrypt stored personal data under the current key (key rotation).

    docker compose run --rm api python -m app.ops.reencrypt

Steps (docs/privacy.md): put the old key in PROFILE_ENCRYPTION_PREVIOUS_KEYS, set a new
PROFILE_ENCRYPTION_KEY, restart, run this, then remove the old key. Rows already under
the current key are skipped, so it can be re-run. It prints counts only, never data or
keys. `make backup` first: it rewrites rows.
"""

import asyncio
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import Keyring, aad_for, keyring
from app.core.db import SessionLocal
from app.models import CandidateProfile, JobFeedback


@dataclass
class Rotated:
    profiles: int = 0
    feedback: int = 0
    already_current: int = 0


async def reencrypt(session: AsyncSession, ring: Keyring | None = None) -> Rotated:
    """Decrypts each blob with whichever key made it and encrypts it with the current
    key, in one transaction. A blob no configured key can open raises, and nothing is
    committed."""
    ring = ring or keyring()
    out = Rotated()
    for profile in (await session.scalars(select(CandidateProfile).with_for_update())).all():
        if ring.is_current(profile.data_encrypted):
            out.already_current += 1
            continue
        aad = aad_for(CandidateProfile.__tablename__, profile.user_id)
        profile.data_encrypted = ring.encrypt(ring.decrypt(profile.data_encrypted, aad), aad)
        out.profiles += 1
    for mark in (await session.scalars(select(JobFeedback).with_for_update())).all():
        if ring.is_current(mark.data_encrypted):
            out.already_current += 1
            continue
        aad = aad_for(JobFeedback.__tablename__, mark.user_id, mark.job_id)
        mark.data_encrypted = ring.encrypt(ring.decrypt(mark.data_encrypted, aad), aad)
        out.feedback += 1
    await session.commit()
    return out


async def _main() -> None:
    async with SessionLocal() as session:
        out = await reencrypt(session)
    print(
        f"re-encrypted {out.profiles} profiles and {out.feedback} feedback marks; "
        f"{out.already_current} were already under the current key"
    )


if __name__ == "__main__":
    asyncio.run(_main())

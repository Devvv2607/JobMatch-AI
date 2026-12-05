"""Per-user settings (GET/PUT /api/v1/me/settings), encrypted like the profile.

- `parse_provider`: how resumes are parsed (docs/briefs/phase-5c.md §4). No default:
  None until the user chooses, and an upload is refused until then.
  - "groq": Groq, then Ollama on this server. Never Gemini (ADR 0001).
  - "local": Ollama on this server only. Groq is never called.
- `delete_original_after_parse`: delete the uploaded file once its parse is confirmed
  (the text and the profile stay).
"""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import DecryptionError, aad_for, keyring
from app.core.scoping import scoped
from app.models import UserSettings
from app.profile.store import UnreadableDataError

ParseProvider = Literal["groq", "local"]


class UserSettingsDoc(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parse_provider: ParseProvider | None = None
    delete_original_after_parse: bool = False


def _aad(user_id: uuid.UUID) -> bytes:
    return aad_for(UserSettings.__tablename__, user_id)


async def load_settings(session: AsyncSession, user_id: uuid.UUID) -> UserSettingsDoc:
    row = await session.scalar(scoped(UserSettings, user_id))
    if row is None:
        return UserSettingsDoc()
    try:
        return UserSettingsDoc.model_validate(
            keyring().decrypt_json(row.data_encrypted, _aad(user_id))
        )
    except (DecryptionError, ValidationError, ValueError) as exc:
        raise UnreadableDataError(
            "Your settings can't be read on this server. Choose them again."
        ) from exc


async def save_settings(
    session: AsyncSession, user_id: uuid.UUID, doc: UserSettingsDoc
) -> UserSettingsDoc:
    blob = keyring().encrypt_json(doc.model_dump(mode="json"), _aad(user_id))
    await session.execute(
        insert(UserSettings)
        .values(user_id=user_id, data_encrypted=blob)
        .on_conflict_do_update(constraint="uq_user_settings_user_id", set_={"data_encrypted": blob})
    )
    return doc

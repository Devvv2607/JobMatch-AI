"""LLM traces (phase 5c §5.3): masked personal data, a hashed user id, and deletion.

Off by default: no tracer is configured, `tracer()` is the null tracer and nothing leaves
the server. What any tracer receives is already safe to store:
- personal inputs and outputs are replaced by `[personal: N chars]` (`mask`);
- the user is a keyed hash of their id (`user_hash`), never the id or the email, so
  delete-my-data can find their traces without the tracer holding who they are.

A real Langfuse client is not wired yet: Langfuse removed the legacy ingestion and
trace-list endpoints on Cloud on 2026-11-16
(https://langfuse.com/faq/all/deprecated-api-migration), so the client waits for the owner's choice
of transport (docs/decisions/log.md). Tests use a fake (owner decision 7: no live run).
"""

import hashlib
import hmac
import logging
import uuid
from typing import Any, Protocol

from app.core.config import get_settings
from app.core.llm.types import DataClass

logger = logging.getLogger(__name__)


class Tracer(Protocol):
    async def trace(
        self,
        *,
        name: str,
        user: str | None,
        input: str,
        output: str,
        metadata: dict[str, Any],
    ) -> None: ...

    async def delete_user(self, user: str) -> int:
        """Deletes every trace carrying this user hash; returns how many."""
        ...


class NullTracer:
    async def trace(self, **_: Any) -> None:
        return None

    async def delete_user(self, user: str) -> int:
        return 0


_tracer: Tracer = NullTracer()


def tracer() -> Tracer:
    return _tracer


def set_tracer(value: Tracer) -> None:
    """For startup wiring and tests."""
    global _tracer
    _tracer = value


def user_hash(user_id: uuid.UUID) -> str:
    """HMAC-SHA256 of the user id under the server's JWT secret: stable per user, and
    not reversible by anyone holding only the traces."""
    key = get_settings().jwt_secret.encode()
    return hmac.new(key, f"trace-user:{user_id}".encode(), hashlib.sha256).hexdigest()


def mask(data_class: DataClass, text: str) -> str:
    return f"[personal: {len(text)} chars]" if data_class == "personal" else text


async def record(
    *,
    name: str,
    data_class: DataClass,
    user_id: uuid.UUID | None,
    input: str,
    output: str,
    metadata: dict[str, Any],
) -> None:
    """Sends one masked trace. A tracer failure never fails the caller."""
    try:
        await tracer().trace(
            name=name,
            user=user_hash(user_id) if user_id else None,
            input=mask(data_class, input),
            output=mask(data_class, output),
            metadata=metadata,
        )
    except Exception:
        logger.warning("trace not recorded", extra={"trace": name})


async def delete_user_traces(user_id: uuid.UUID) -> int:
    return await tracer().delete_user(user_hash(user_id))

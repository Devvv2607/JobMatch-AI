"""Is "Read it on this server only" possible on this setup? (owner, 2026-12-05)

Until the Ollama pilot runs, most setups have no local model. The choice is then shown
as "Not available on this setup yet" instead of being accepted and quietly giving
rules-only results. Available means: Ollama is enabled, its model wasn't marked missing
at startup, and Ollama answers `GET /models` listing the model right now. The answer is
cached for a minute, so the page doesn't probe Ollama on every load.
"""

import logging
import time

import httpx

from app.core.config import Settings, get_settings
from app.core.errors import ConflictError
from app.core.llm.availability import is_unavailable

logger = logging.getLogger(__name__)

CACHE_SECONDS = 60.0
PROBE_TIMEOUT = 2.0
NOT_AVAILABLE = "Not available on this setup yet."

_cached: tuple[float, bool] | None = None


class LocalUnavailableError(ConflictError):
    code = "local_unavailable"


async def require_local() -> None:
    """Refuses "this server only" while no local model answers."""
    if not await local_available(get_settings()):
        raise LocalUnavailableError(NOT_AVAILABLE)


def reset() -> None:
    global _cached
    _cached = None


async def local_available(settings: Settings, http: httpx.AsyncClient | None = None) -> bool:
    global _cached
    now = time.monotonic()
    if _cached is not None and now - _cached[0] < CACHE_SECONDS:
        return _cached[1]
    value = await _probe(settings, http)
    _cached = (now, value)
    return value


async def _probe(settings: Settings, http: httpx.AsyncClient | None) -> bool:
    if not settings.ollama_enabled or is_unavailable("ollama", settings.ollama_model):
        return False
    url = settings.ollama_base_url.rstrip("/") + "/models"
    try:
        if http is None:
            async with httpx.AsyncClient() as client:
                response = await client.get(url, timeout=PROBE_TIMEOUT)
        else:
            response = await http.get(url, timeout=PROBE_TIMEOUT)
        body = response.json() if response.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        logger.info("local model not reachable")
        return False
    ids = (
        {str(m.get("id", "")) for m in (body.get("data") or []) if isinstance(m, dict)}
        if isinstance(body, dict)
        else set()
    )
    # Ollama lists "llama3.2:latest" for "llama3.2".
    model = settings.ollama_model
    return model in ids or f"{model}:latest" in ids

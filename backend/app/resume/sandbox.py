"""Text extraction in a child process with a memory cap, killed on timeout.

A hostile file can make a parser allocate without bound before any of our own limits
run: pdfminer inflates a FlateDecode stream with a plain `zlib.decompress`, and a
large DOCX part builds a full tree. In a thread, `asyncio.wait_for` would only stop
waiting; the thread would keep going inside the worker. Here the child is capped
(address space and CPU) and killed when the job stops waiting, so the worker and
any ingest beside it keep their memory.
"""

import asyncio
import logging
import multiprocessing
import os
import sys
from multiprocessing.connection import Connection
from typing import Any

from app.resume.errors import ResumeRejected
from app.resume.extract import Extracted
from app.resume.files import FileKind

logger = logging.getLogger(__name__)

# The child's address-space cap. Every fixture and synthetic resume (up to 10 pages)
# parses under it, and a decompression bomb doesn't (tests/test_resume_sandbox.py).
MEMORY_LIMIT_MB = 768
# CPU seconds; the job's own timeout (60 s Groq, 180 s local) usually ends it first.
CPU_LIMIT_SECONDS = 120
_POLL_SECONDS = 0.05


# At most this many extraction children at once in one worker, so concurrent hostile
# uploads can't add up past the container's memory limit (2 x 768 MB < 2 GB).
MAX_CHILDREN = 2
_slots: asyncio.Semaphore | None = None


def _child(conn: Connection, kind: FileKind, data: bytes, memory_mb: int) -> None:
    # One thread for the numeric libraries (numpy comes in through the models):
    # OpenBLAS reserves buffers per thread, and they count against the cap.
    for name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[name] = "1"
    try:
        # Imports before the cap: a failure here is ours, not the file's.
        from app.resume.pipeline import read
    except BaseException as exc:
        conn.send(("error", f"import: {type(exc).__name__}", {}))
        conn.close()
        return
    if sys.platform != "win32":
        import resource

        cap = memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
        resource.setrlimit(resource.RLIMIT_CPU, (CPU_LIMIT_SECONDS, CPU_LIMIT_SECONDS))
    # From here on, a child that dies was killed by the file (memory or CPU cap).
    conn.send(("ready", None, {}))
    try:
        conn.send(("ok", read(kind, data), {}))
    except ResumeRejected as exc:
        conn.send(("rejected", exc.reason, exc.values))
    except MemoryError:
        conn.send(("rejected", "corrupt", {"cause": "memory"}))
    except Exception as exc:
        conn.send(("error", type(exc).__name__, {}))
    finally:
        conn.close()


async def read_isolated(
    kind: FileKind, data: bytes, *, memory_mb: int = MEMORY_LIMIT_MB
) -> Extracted:
    """`pipeline.read` in a capped child process. Raises ResumeRejected; a child that
    dies after its cap is set (out of memory, CPU limit) is a file we couldn't open
    (`corrupt`); one that fails before is our error (RuntimeError: `internal`, which
    the user can retry)."""
    global _slots
    if _slots is None:
        _slots = asyncio.Semaphore(MAX_CHILDREN)
    async with _slots:
        return await _run_child(kind, data, memory_mb)


async def _run_child(kind: FileKind, data: bytes, memory_mb: int) -> Extracted:
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_child, args=(child, kind, data, memory_mb), daemon=True)
    proc.start()
    child.close()
    ready = False
    message: Any = None
    try:
        while message is None:
            if parent.poll():
                try:
                    got = await asyncio.to_thread(parent.recv)
                except EOFError:
                    break
                if got[0] == "ready":
                    ready = True
                else:
                    message = got
            elif not proc.is_alive():
                if parent.poll():
                    continue
                break
            else:
                await asyncio.sleep(_POLL_SECONDS)
    finally:
        if proc.is_alive():
            proc.kill()
        await asyncio.to_thread(proc.join, 5)
        parent.close()
    if message is None:
        if not ready:
            raise RuntimeError(f"resume extraction did not start (exit {proc.exitcode})")
        logger.warning("resume extraction killed by its limits", extra={"exitcode": proc.exitcode})
        raise ResumeRejected("corrupt")
    status, value, extra = message
    if status == "ok":
        return value  # type: ignore[no-any-return]
    if status == "rejected":
        if extra.pop("cause", None) == "memory":
            logger.warning("resume extraction ran out of memory")
        raise ResumeRejected(value, **extra)
    raise RuntimeError(f"resume extraction failed: {value}")

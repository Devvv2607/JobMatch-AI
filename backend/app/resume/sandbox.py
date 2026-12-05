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


def _child(conn: Connection, kind: FileKind, data: bytes, memory_mb: int) -> None:
    if sys.platform != "win32":
        import resource

        cap = memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
        resource.setrlimit(resource.RLIMIT_CPU, (CPU_LIMIT_SECONDS, CPU_LIMIT_SECONDS))
    from app.resume.pipeline import read

    try:
        conn.send(("ok", read(kind, data)))
    except ResumeRejected as exc:
        conn.send(("rejected", exc.reason, exc.values))
    except MemoryError:
        conn.send(("rejected", "corrupt", {}))
    except Exception as exc:
        conn.send(("error", type(exc).__name__, {}))
    finally:
        conn.close()


async def read_isolated(
    kind: FileKind, data: bytes, *, memory_mb: int = MEMORY_LIMIT_MB
) -> Extracted:
    """`pipeline.read` in a capped child process. Raises ResumeRejected; a child that
    dies (out of memory, CPU limit) is a file we couldn't open."""
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_child, args=(child, kind, data, memory_mb), daemon=True)
    proc.start()
    child.close()
    try:
        message: Any = None
        while message is None:
            if parent.poll():
                try:
                    message = await asyncio.to_thread(parent.recv)
                except EOFError:
                    break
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
        logger.warning("resume extraction process died", extra={"exitcode": proc.exitcode})
        raise ResumeRejected("corrupt")
    status, value, *rest = message
    if status == "ok":
        return value  # type: ignore[no-any-return]
    if status == "rejected":
        raise ResumeRejected(value, **rest[0])
    raise RuntimeError(f"resume extraction failed: {value}")

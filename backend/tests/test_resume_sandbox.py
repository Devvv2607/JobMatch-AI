"""Extraction in a capped child process (app/resume/sandbox.py): real files read as
in-process, a decompression bomb is refused without touching the worker, and a job
that stops waiting kills the child."""

import asyncio
import io
import multiprocessing
import sys
import time
import zlib
from pathlib import Path

import pytest

from app.resume import sandbox
from app.resume.errors import ResumeRejected
from app.resume.pipeline import read

FIXTURES = Path(__file__).parent / "fixtures" / "resumes"

linux_only = pytest.mark.skipif(sys.platform == "win32", reason="RLIMIT_AS is Unix only")


def _ten_pages() -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    c = canvas.Canvas(buffer, pagesize=A4)
    for page in range(10):
        c.setFont("Helvetica", 10)
        for i in range(55):
            c.drawString(
                50,
                800 - 14 * i,
                f"Page {page + 1}: built data pipelines in Python and SQL for reporting, line {i}.",
            )
        c.showPage()
    c.save()
    return buffer.getvalue()


def _flate_bomb(inflated_mb: int) -> bytes:
    """A one-page PDF whose content stream inflates to `inflated_mb` MB of spaces."""
    packer = zlib.compressobj(9)
    chunk = b" " * (1024 * 1024)
    stream = b"".join(packer.compress(chunk) for _ in range(inflated_mb)) + packer.flush()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R >>",
        b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % number + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for offset in offsets:
        out.write(b"%010d 00000 n \n" % offset)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (len(objects) + 1))
    out.write(b"startxref\n%d\n%%%%EOF\n" % xref)
    return out.getvalue()


@pytest.mark.parametrize(
    ("name", "kind"),
    [("single.pdf", "pdf"), ("two-column.pdf", "pdf"), ("tables.docx", "docx")],
)
async def test_a_real_file_reads_the_same_in_the_child(name: str, kind: str) -> None:
    data = (FIXTURES / name).read_bytes()
    isolated = await sandbox.read_isolated(kind, data)  # type: ignore[arg-type]
    assert isolated.text == read(kind, data).text  # type: ignore[arg-type]


@linux_only
async def test_ten_full_pages_fit_under_the_memory_cap() -> None:
    extracted = await sandbox.read_isolated("pdf", _ten_pages())
    assert extracted.pages == 10


async def test_a_refusal_keeps_its_reason() -> None:
    data = (FIXTURES / "password.pdf").read_bytes()
    with pytest.raises(ResumeRejected) as caught:
        await sandbox.read_isolated("pdf", data)
    assert caught.value.reason == "encrypted"


@linux_only
async def test_a_flate_bomb_is_refused_and_the_worker_lives() -> None:
    bomb = _flate_bomb(1024)  # 1 GB inflated, about 1 MB on disk
    assert len(bomb) < 5 * 1024 * 1024
    with pytest.raises(ResumeRejected) as caught:
        await sandbox.read_isolated("pdf", bomb)
    assert caught.value.reason == "corrupt"
    assert multiprocessing.active_children() == []


@linux_only
async def test_a_job_that_stops_waiting_kills_the_child() -> None:
    # Large enough that inflating and parsing outlasts the 0.5 s wait.
    bomb = _flate_bomb(400)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(sandbox.read_isolated("pdf", bomb, memory_mb=4096), timeout=0.5)
    assert time.monotonic() - started < 10
    assert multiprocessing.active_children() == []

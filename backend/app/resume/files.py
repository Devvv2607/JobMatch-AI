"""Upload checks, before anything is stored (docs/briefs/phase-5c.md §2.1).

The type comes from the bytes, never the file name or Content-Type:
- PDF: starts with `%PDF-`.
- DOCX: a ZIP archive with `[Content_Types].xml` and `word/document.xml`, no
  `vbaProject.bin` (macros), checked from the ZIP directory before anything is
  decompressed: at most 50 MB unzipped, 2,000 entries, a 100:1 ratio for any entry, and
  no nested archives.
"""

import io
import zipfile
from typing import Literal

from app.core.config import get_settings
from app.resume.errors import ResumeRejected

FileKind = Literal["pdf", "docx"]

ZIP_MAX_TOTAL = 50 * 1024 * 1024
ZIP_MAX_ENTRIES = 2000
ZIP_MAX_RATIO = 100
_ARCHIVE_SUFFIXES = (".zip", ".docx", ".xlsx", ".pptx", ".jar", ".7z", ".rar", ".gz", ".tar")
_ARCHIVE_MAGIC = (b"PK\x03\x04", b"7z\xbc\xaf", b"Rar!", b"\x1f\x8b")


def sniff(data: bytes) -> FileKind:
    """The file's kind from its bytes, after the size limit. Raises ResumeRejected."""
    if len(data) > get_settings().resume_max_bytes:
        raise ResumeRejected("too_big")
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"PK\x03\x04"):
        check_docx(data)
        return "docx"
    raise ResumeRejected("wrong_type")


def check_docx(data: bytes) -> None:
    """The ZIP directory checks. Reads only the directory and, for the nested-archive
    check, the first bytes of each entry (bounded by the ratio check before)."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        entries = archive.infolist()
    except (zipfile.BadZipFile, ValueError, OSError) as exc:
        raise ResumeRejected("corrupt") from exc
    if len(entries) > ZIP_MAX_ENTRIES:
        raise ResumeRejected("zip_limits")
    total = 0
    for entry in entries:
        total += entry.file_size
        if total > ZIP_MAX_TOTAL:
            raise ResumeRejected("zip_limits")
        if entry.file_size > 0 and entry.file_size > ZIP_MAX_RATIO * max(entry.compress_size, 1):
            raise ResumeRejected("zip_limits")
        if entry.flag_bits & 0x1:  # encrypted entry
            raise ResumeRejected("corrupt")
        name = entry.filename.lower()
        if name.endswith("vbaproject.bin"):
            raise ResumeRejected("macros")
        if name.endswith(_ARCHIVE_SUFFIXES):
            raise ResumeRejected("zip_limits")
    names = {e.filename for e in entries}
    if "[Content_Types].xml" not in names or "word/document.xml" not in names:
        raise ResumeRejected("wrong_type")
    for entry in entries:
        if entry.is_dir() or entry.file_size < 4:
            continue
        try:
            with archive.open(entry) as handle:
                head = handle.read(4)
        except (zipfile.BadZipFile, NotImplementedError, OSError, RuntimeError) as exc:
            raise ResumeRejected("corrupt") from exc
        if head.startswith(_ARCHIVE_MAGIC):
            raise ResumeRejected("zip_limits")

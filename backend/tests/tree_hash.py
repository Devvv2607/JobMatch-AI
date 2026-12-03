"""The hash scripts/tree_hash.sh prints, computed in Python (inside the test container).

`make test` mounts backend/app, backend/tests, backend/alembic, backend/pyproject.toml and
backend/alembic.ini into the api image and passes the host's hash as
JOBMATCH_TEST_TREE_HASH; conftest.py stops the run when the
container's files hash differently, so a green local run is always a run of this working
tree, never of the code baked into the image. (Before 2026-12-03 `make test` mounted
no code and tested the image's copy.)"""

import hashlib
from pathlib import Path

DIRS = ("app", "tests", "alembic")
FILES = ("pyproject.toml", "alembic.ini")
ENV = "JOBMATCH_TEST_TREE_HASH"


def blob_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def tree_files(root: Path) -> list[str]:
    """Every regular file under DIRS except bytecode, plus FILES, sorted by UTF-8 bytes:
    the same list scripts/tree_hash.sh builds with find (symlinks are left out)."""
    found = [
        p.relative_to(root).as_posix()
        for d in DIRS
        for p in (root / d).rglob("*")
        if p.is_file()
        and not p.is_symlink()
        and "__pycache__" not in p.parts
        and p.suffix != ".pyc"
    ]
    return sorted([*found, *FILES], key=lambda f: f.encode())


def tree_hash(root: Path) -> str:
    lines = "".join(f"{blob_sha1((root / f).read_bytes())} {f}\n" for f in tree_files(root))
    return blob_sha1(lines.encode())

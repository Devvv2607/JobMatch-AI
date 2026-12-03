"""The hash scripts/tree_hash.sh prints, computed in Python (inside the test container).

`make test` mounts backend/app, backend/tests and backend/alembic into the api image and
passes the host's hash as JOBMATCH_TEST_TREE_HASH; conftest.py stops the run when the
container's files hash differently, so a green local run is always a run of this working
tree, never of the code baked into the image. (Before 2026-12-03 `make test` mounted
nothing and tested the image's code.)"""

import hashlib
from pathlib import Path

DIRS = ("app", "tests", "alembic")
ENV = "JOBMATCH_TEST_TREE_HASH"


def blob_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def tree_files(root: Path) -> list[str]:
    """Every file under DIRS except bytecode: what git does not ignore in these folders."""
    files = (
        p
        for d in DIRS
        for p in (root / d).rglob("*")
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
    )
    return sorted(p.relative_to(root).as_posix() for p in files)


def tree_hash(root: Path) -> str:
    lines = "".join(f"{blob_sha1((root / f).read_bytes())} {f}\n" for f in tree_files(root))
    return blob_sha1(lines.encode())

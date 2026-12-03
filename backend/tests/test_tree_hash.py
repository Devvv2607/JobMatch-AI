import contextlib
import shutil
import subprocess
from pathlib import Path

import pytest

from tests import tree_hash
from tests.conftest import pytest_sessionstart
from tests.helpers import BACKEND_DIR


def _shell_hash(backend: Path) -> str:
    sh = shutil.which("sh")
    assert sh is not None
    return subprocess.run(  # noqa: S603 (a fixed script from this repository)
        [sh, str(backend / "scripts" / "tree_hash.sh")],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.mark.skipif(
    shutil.which("git") is None
    or shutil.which("sh") is None
    or not (BACKEND_DIR.parent / ".git").exists(),
    reason="needs a git checkout with git and sh (CI; not the test container)",
)
def test_shell_and_python_hashes_agree() -> None:
    # The host computes the hash with scripts/tree_hash.sh, the container with
    # tests/tree_hash.py: they must agree on the same files.
    assert _shell_hash(BACKEND_DIR) == tree_hash.tree_hash(BACKEND_DIR)


@pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("sh") is None,
    reason="needs git and sh (CI; not the test container)",
)
def test_hashes_agree_on_ignored_non_ascii_and_symlinked_files(tmp_path: Path) -> None:
    # Review of 2026-12-03: files git ignores and C-quoted non-ASCII names once made the
    # two sides list different files, which would stop `make test` for no reason.
    backend = tmp_path / "backend"
    for name, data in {
        "app/main.py": b"print('hi')\r\n",  # CRLF stays as it is on disk
        "app/café.py": b"x = 1\n",
        "app/__pycache__/main.cpython-312.pyc": b"bytecode",
        "tests/.coverage": b"git would ignore this",
        "tests/Thumbs.db": b"and this",
        "alembic/env.py": b"",
        "pyproject.toml": b"[tool.pytest]\n",
        "alembic.ini": b"[alembic]\n",
    }.items():
        path = backend / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (backend / "scripts").mkdir()
    shutil.copy(BACKEND_DIR / "scripts" / "tree_hash.sh", backend / "scripts")
    with contextlib.suppress(OSError):  # no symlinks on Windows without the privilege
        (backend / "app" / "link.py").symlink_to(backend / "app" / "main.py")
    assert "tests/.coverage" in tree_hash.tree_files(backend)
    assert "app/café.py" in tree_hash.tree_files(backend)
    assert "app/link.py" not in tree_hash.tree_files(backend)
    assert _shell_hash(backend) == tree_hash.tree_hash(backend)


def test_blob_sha1_is_gits() -> None:
    # `printf 'hello\n' | git hash-object --stdin`
    assert tree_hash.blob_sha1(b"hello\n") == "ce013625030ba8dba906f756967f9e9ca394464a"


def test_bytecode_is_not_part_of_the_tree() -> None:
    assert not any(
        "__pycache__" in f or f.endswith(".pyc") for f in tree_hash.tree_files(BACKEND_DIR)
    )
    assert "app/main.py" in tree_hash.tree_files(BACKEND_DIR)


def test_a_different_tree_stops_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.setenv(tree_hash.ENV, "0" * 40)
    with pytest.raises(pytest.exit.Exception, match="differs from the working tree"):
        pytest_sessionstart(None)  # type: ignore[arg-type]


def test_an_empty_host_hash_stops_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.setenv(tree_hash.ENV, "")
    with pytest.raises(pytest.exit.Exception, match=r"tree_hash\.sh failed"):
        pytest_sessionstart(None)  # type: ignore[arg-type]


def test_the_same_tree_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.setenv(tree_hash.ENV, tree_hash.tree_hash(BACKEND_DIR))
    pytest_sessionstart(None)  # type: ignore[arg-type]


def test_runs_without_the_variable_are_not_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(tree_hash.ENV, raising=False)
    pytest_sessionstart(None)  # type: ignore[arg-type]

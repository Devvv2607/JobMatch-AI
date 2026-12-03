import shutil
import subprocess

import pytest

from tests import tree_hash
from tests.conftest import pytest_sessionstart
from tests.helpers import BACKEND_DIR


@pytest.mark.skipif(
    shutil.which("git") is None
    or shutil.which("sh") is None
    or not (BACKEND_DIR.parent / ".git").exists(),
    reason="needs a git checkout with git and sh (CI; not the test container)",
)
def test_shell_and_python_hashes_agree() -> None:
    # The host computes the hash with scripts/tree_hash.sh, the container with
    # tests/tree_hash.py: they must agree on the same files.
    sh = shutil.which("sh")
    assert sh is not None
    printed = subprocess.run(  # noqa: S603 (a fixed script from this repository)
        [sh, str(BACKEND_DIR / "scripts" / "tree_hash.sh")],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert printed == tree_hash.tree_hash(BACKEND_DIR)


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

"""status.py's guard self-check finds Git for Windows' sh when `sh` is not on PATH (a plain
PowerShell), so it does not report a working guard as broken."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import status  # noqa: E402

GIT_VARS = ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "LOCALAPPDATA")


def touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    return path


@pytest.fixture
def no_git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in GIT_VARS:
        monkeypatch.delenv(var, raising=False)


def fake_which(found: dict[str, str]):  # type: ignore[no-untyped-def]
    return lambda name, *a, **k: found.get(name)


def test_sh_on_path_is_used_first(monkeypatch: pytest.MonkeyPatch, no_git_env: None) -> None:
    monkeypatch.setattr(status.shutil, "which", fake_which({"sh": "/usr/bin/sh"}))
    assert status.find_sh() == ("/usr/bin/sh", "PATH")


def test_git_for_windows_sh_next_to_git_on_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_git_env: None
) -> None:
    git = touch(tmp_path / "Git" / "cmd" / "git.exe")
    sh = touch(tmp_path / "Git" / "bin" / "sh.exe")
    monkeypatch.setattr(status.shutil, "which", fake_which({"git": str(git)}))
    found, origin = status.find_sh()
    assert Path(found or "") == sh.resolve()
    assert "Git for Windows" in origin


def test_git_for_windows_sh_in_the_standard_install_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_git_env: None
) -> None:
    sh = touch(tmp_path / "Git" / "usr" / "bin" / "sh.exe")
    monkeypatch.setattr(status.shutil, "which", fake_which({}))
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    found, _ = status.find_sh()
    assert Path(found or "") == sh


def test_no_sh_anywhere_names_the_places_searched(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_git_env: None
) -> None:
    monkeypatch.setattr(status.shutil, "which", fake_which({}))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "pf"))
    found, searched = status.find_sh()
    assert found is None
    assert str(tmp_path / "pf" / "Git" / "bin" / "sh.exe") in searched


def test_the_hook_env_puts_gits_tools_first(tmp_path: Path) -> None:
    git = tmp_path / "Program Files" / "Git"  # no drive colon: ':' splits PATH on Linux
    env = status.hook_env(str(git / "bin" / "sh.exe"))
    first = env["PATH"].split(status.os.pathsep)[:2]
    assert Path(first[0]) == git / "bin"
    assert Path(first[1]) == git / "usr" / "bin"
    assert env["CLAUDE_PROJECT_DIR"] == str(status.ROOT)

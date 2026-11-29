"""Tests for .claude/hooks/guard.py: one allowed and one blocked example (at least) per
rule, plus end-to-end runs through stdin. Run: python -m pytest .claude/hooks -q"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import guard  # noqa: E402

HOOK = Path(__file__).parent / "guard.py"


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        cwd=repo, check=True, capture_output=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "feature")
    (r / ".gitignore").write_text(".env\neval/private/\nbackups/\n")
    (r / "README.md").write_text("x\n")
    git(r, "add", ".gitignore", "README.md")
    git(r, "commit", "-q", "-m", "init")
    return r


def blocked(command: str, repo: Path, cwd: Path | None = None, ps: bool = False) -> str | None:
    reason, _ = guard.evaluate(command, cwd or repo, repo, powershell=ps)
    return reason


# ------------------------------------------------------------------ docker


@pytest.mark.parametrize(
    "cmd",
    [
        "docker compose down",
        "docker compose -f docker-compose.yml down -v",
        "docker-compose down",
        "cd backend && docker compose down",
        "docker system prune -af",
        "docker volume prune",
        "docker builder prune",
        "docker volume rm jobmatch_pgdata",
        "docker compose up -d --remove-orphans",
        "MSYS_NO_PATHCONV=1 docker compose run --rm --remove-orphans api true",
    ],
)
def test_docker_destructive_is_blocked(cmd: str, repo: Path) -> None:
    assert blocked(cmd, repo)


@pytest.mark.parametrize(
    "cmd",
    [
        "docker compose ps -a",
        "docker compose up -d --no-deps worker",
        "docker compose stop worker",
        "docker stop jm-judge-v3-gemini",
        "docker compose logs worker | grep down",
        "docker volume ls",
        "docker compose run --rm api python -m app.cli --cooldown",
    ],
)
def test_docker_safe_is_allowed(cmd: str, repo: Path) -> None:
    assert blocked(cmd, repo) is None


def test_heredoc_text_is_data_not_commands(repo: Path) -> None:
    cmd = "cat >> docs/log.md <<'EOF'\n- never run docker compose down\nrm -rf /\nEOF\necho ok"
    assert blocked(cmd, repo) is None


# ------------------------------------------------------------------ git push


@pytest.mark.parametrize(
    "cmd",
    [
        "git push origin main",
        "git push -u origin main",
        "git push origin HEAD:main",
        "git push origin feature:refs/heads/main",
        "git push --force",
        "git push -f origin feature",
        "git push --force-with-lease origin feature",
        "git push origin +feature",
        "git -C . push origin main",
    ],
)
def test_push_to_main_or_force_is_blocked(cmd: str, repo: Path) -> None:
    assert blocked(cmd, repo)


def test_plain_push_on_main_is_blocked(repo: Path) -> None:
    git(repo, "checkout", "-q", "-b", "main")
    assert blocked("git push", repo)
    assert blocked("git push origin", repo)
    assert blocked("git push origin HEAD", repo)


@pytest.mark.parametrize(
    "cmd", ["git push", "git push -u origin feature", "git push origin feature:feature"]
)
def test_push_of_a_branch_is_allowed(cmd: str, repo: Path) -> None:
    assert blocked(cmd, repo) is None


# ------------------------------------------------------------------ rm -rf


def test_rm_rf_inside_the_tree_is_allowed(repo: Path) -> None:
    (repo / "build").mkdir()
    assert blocked("rm -rf build", repo) is None
    assert blocked("rm -rf ./build/cache node_modules", repo) is None
    assert blocked("rm -r -f build", repo) is None
    assert blocked("rm -f notes.txt", repo) is None  # not recursive
    assert blocked("rm -r build", repo) is None  # not forced


def test_rm_rf_in_the_claude_scratch_space_is_allowed(repo: Path) -> None:
    scratch = Path(tempfile.gettempdir()) / "claude" / "session" / "scratchpad"
    assert blocked(f'rm -rf "{scratch}"', repo) is None


@pytest.mark.parametrize(
    "cmd",
    [
        "rm -rf /",
        "rm -rf ..",
        "rm -fr ../other-project",
        "rm --recursive --force /etc",
        "rm -rf ~/Documents",
        "rm -rf $HOME/x",
        "rm -rf .",  # the repo root itself
    ],
)
def test_rm_rf_outside_the_tree_is_blocked(cmd: str, repo: Path) -> None:
    assert blocked(cmd, repo)


def test_cd_outside_then_rm_rf_is_blocked(repo: Path, tmp_path: Path) -> None:
    assert blocked(f'cd "{tmp_path}" && rm -rf repo2', repo)


def test_powershell_remove_item(repo: Path) -> None:
    assert blocked(r"Remove-Item -Recurse -Force C:\Windows\Temp\x", repo, ps=True)
    assert blocked("Remove-Item -Recurse -Force build", repo, ps=True) is None
    assert blocked(r"Remove-Item C:\Users\x.txt", repo, ps=True) is None  # not recursive


@pytest.mark.skipif(sys.platform != "win32", reason="Git Bash drive paths are Windows-only")
def test_git_bash_drive_paths_are_understood(repo: Path) -> None:
    drive = str(repo.resolve())[0].lower()
    posix = "/" + drive + str(repo.resolve())[2:].replace("\\", "/")
    assert blocked(f'rm -rf "{posix}/build"', repo) is None
    assert blocked("rm -rf /c/Windows/Temp/x", repo)


# ------------------------------------------------------------------ .env reads


@pytest.mark.parametrize(
    "cmd", ["cat .env", "grep GEMINI backend/.env", "Get-Content .env.local", "type .env", "head -3 .env.production"]
)
def test_reading_env_is_blocked(cmd: str, repo: Path) -> None:
    assert blocked(cmd, repo, ps=cmd.startswith(("Get-", "type")))


@pytest.mark.parametrize("cmd", ["cat .env.example", "grep -n KEY .env.example", "ls .env"])
def test_env_example_and_listing_are_allowed(cmd: str, repo: Path) -> None:
    assert blocked(cmd, repo) is None


# ------------------------------------------------------------------ staging forbidden files


@pytest.mark.parametrize(
    "path,bad",
    [
        (".env", True),
        ("backend/.env.local", True),
        (".env.example", False),
        ("eval/private/cowork/batch-05.xlsx", True),
        ("backups/jobmatch-20261128.dump", True),
        ("docs/resume.pdf", True),
        ("frontend/public/cv.docx", True),
        ("backend/tests/fixtures/resumes/fictional-asha.pdf", False),
        ("./eval/report.md", False),
    ],
)
def test_forbidden_path(path: str, bad: bool) -> None:
    assert bool(guard.forbidden_path(path)) is bad


def test_git_add_of_forbidden_files_is_blocked(repo: Path) -> None:
    (repo / ".env").write_text("KEY=x\n")
    (repo / "eval" / "private").mkdir(parents=True)
    (repo / "eval" / "private" / "p.md").write_text("x")
    (repo / "cv.pdf").write_bytes(b"%PDF")
    assert blocked("git add .env", repo)  # named, although ignored
    assert blocked("git add -f eval/private/p.md", repo)
    assert blocked("git add .", repo)  # cv.pdf is not ignored
    assert blocked("git add -A", repo)


def test_git_add_of_normal_files_is_allowed(repo: Path) -> None:
    (repo / ".env").write_text("KEY=x\n")  # ignored, so `git add .` skips it
    (repo / "notes.md").write_text("x")
    assert blocked("git add notes.md", repo) is None
    assert blocked("git add .", repo) is None
    assert blocked("git add .env.example", repo) is None


def test_git_commit_checks_what_is_staged(repo: Path) -> None:
    (repo / "notes.md").write_text("x")
    git(repo, "add", "notes.md")
    assert blocked('git commit -m "notes"', repo) is None
    (repo / "cv.docx").write_bytes(b"PK")
    git(repo, "add", "cv.docx")
    assert blocked('git commit -m "add cv"', repo)


def test_git_commit_all_checks_tracked_changes(repo: Path) -> None:
    (repo / "cv.pdf").write_bytes(b"%PDF")
    git(repo, "add", "cv.pdf")  # staged before this rule, by hand
    git(repo, "commit", "-q", "-m", "x")
    (repo / "cv.pdf").write_bytes(b"%PDF-2")
    assert blocked('git commit -am "update"', repo)
    assert blocked('git commit -m "nothing staged"', repo) is None


# ------------------------------------------------------------------ resource warnings


def test_heavy_command_warns_on_low_ram_or_disk(repo: Path) -> None:
    low = guard.check_resources("docker compose build api", repo, lambda: 1.2, lambda _: 40.0)
    assert low and "RAM 1.2" in low
    disk = guard.check_resources("make ingest", repo, lambda: 6.0, lambda _: 9.5)
    assert disk and "disk 9.5" in disk
    assert guard.check_resources("npx playwright test", repo, lambda: 6.0, lambda _: 40.0) is None


def test_light_command_never_warns(repo: Path) -> None:
    assert guard.check_resources("git status", repo, lambda: 0.5, lambda _: 1.0) is None


# ------------------------------------------------------------------ end to end (stdin -> exit code)


def run_hook(command: str, cwd: Path, tool: str = "Bash") -> subprocess.CompletedProcess[str]:
    payload = {"tool_name": tool, "tool_input": {"command": command}, "cwd": str(cwd)}
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(cwd)}
    return subprocess.run(
        [sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True,
        text=True, env=env, timeout=60, check=False,
    )


def test_end_to_end_block_and_allow(repo: Path) -> None:
    no = run_hook("docker compose down", repo)
    assert no.returncode == 2 and "docker compose stop" in no.stderr
    yes = run_hook("docker compose ps", repo)
    assert yes.returncode == 0 and yes.stderr == ""


def test_other_tools_are_ignored(repo: Path) -> None:
    r = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps({"tool_name": "Read", "tool_input": {"file_path": ".env"}}),
        capture_output=True, text=True, check=False,
    )
    assert r.returncode == 0


@pytest.mark.parametrize(
    "cmd",
    [
        "sleep 1 & rm -rf /",  # background & is a separator
        "bash -c 'git push origin main'",
        "sh -c \"docker compose down\"",
        "(rm -rf /)",
        "make reset",
        "make down",
        "docker compose config",
        "docker compose exec api env",
        "docker compose run --rm api printenv",
        "docker exec jobmatch-api-1 env",
        "python -c \"print(open('.env').read())\"",
        "cd && rm -rf Documents",
        "cd ~ && rm -rf Documents",
        "rm -rf backups",
        "rm -rf eval/private",
        "rm -rf eval",  # contains eval/labels
        "rm -r eval/labels/eval-2026-11-25",  # recursive without -f still checked
        "git clean -fdx",
        "git clean -X -f",
        "docker --context default compose down",
        "docker compose rm -sfv",
        "docker rm -f $(docker ps -aq)",
        "bash <<EOF\nrm -rf /\nEOF",  # heredoc fed to a shell is code
        "echo hi <<X\nrm -rf /",  # unterminated heredoc: checked as commands
        "Remove-Item -Recurse C:\\Users\\Dev\\Documents",
    ],
)
def test_review_probes_are_blocked(cmd: str, repo: Path) -> None:
    ps = cmd.startswith("Remove-Item")
    assert blocked(cmd, repo, ps=ps), cmd


@pytest.mark.parametrize(
    "cmd",
    [
        "git commit -m 'x; cat .env too'",
        'gh pr create --body "never commit secrets; cat .env is blocked now"',
        'echo "done && docker compose down"',
        "git commit -m \"guard: docker compose down and rm -rf / are blocked\"",
        "docker compose config --services",
        "make eval",
        "pytest -q 2>&1 | tail -5",
        "cat file.txt <<<\"EOF\"",
        "git clean -fd",
        "rm -rf eval/reports/tmp",
    ],
)
def test_review_false_positives_are_allowed(cmd: str, repo: Path) -> None:
    assert blocked(cmd, repo) is None, cmd


def test_powershell_here_string_is_data(repo: Path) -> None:
    cmd = "git commit -m @'\nGuard: docker compose down is now blocked; cat .env too\n'@"
    assert blocked(cmd, repo, ps=True) is None


def test_temp_paths_expand_to_the_scratch_space(repo: Path) -> None:
    assert blocked("Remove-Item -Recurse -Force $env:TEMP\\claude\\s\\x", repo, ps=True) is None
    assert blocked("rm -rf $TMPDIR/claude/s/x", repo) is None
    assert blocked("Remove-Item -Recurse -Force $env:TEMP\\other", repo, ps=True)


def test_git_commit_pathspec_without_double_dash(repo: Path) -> None:
    (repo / "cv.pdf").write_bytes(b"%PDF")
    assert blocked("git commit -m x cv.pdf", repo)
    assert blocked("git commit -m x README.md", repo) is None


def test_git_dash_c_runs_the_check_in_that_directory(repo: Path, tmp_path: Path) -> None:
    (repo / "cv.pdf").write_bytes(b"%PDF")
    assert blocked(f'git -C "{repo}" add cv.pdf', tmp_path)


def test_drive_paths_are_absolute_on_every_platform(repo: Path) -> None:
    assert guard.to_path("C:\\Windows\\Temp").is_absolute()
    assert guard.to_path("D:/data").is_absolute()


# ------------------------------------------------------------------ the launcher (run_guard.sh)

LAUNCHER = Path(__file__).parent / "run_guard.sh"
REPO_ROOT = Path(__file__).resolve().parents[2]
SH = shutil.which("sh")
needs_sh = pytest.mark.skipif(SH is None, reason="no POSIX sh")


def launch(project: Path, command: str, path_env: str | None = None) -> subprocess.CompletedProcess[str]:
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(project)}
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(project)}
    if path_env is not None:
        env["PATH"] = path_env
    return subprocess.run(
        [str(SH), str(LAUNCHER)], input=json.dumps(payload), capture_output=True, text=True,
        env=env, timeout=60, check=False,
    )


@needs_sh
@pytest.mark.skipif(
    not any((REPO_ROOT / p).exists() for p in ("backend/.venv/Scripts/python.exe", "backend/.venv/bin/python")),
    reason="no backend venv",
)
def test_launcher_uses_the_venv_and_refuses_the_probe() -> None:
    no = launch(REPO_ROOT, "cat .env.guard-selfcheck")
    assert no.returncode == 2 and "Blocked by .claude/hooks/guard.py" in no.stderr
    yes = launch(REPO_ROOT, "git status --short")
    assert yes.returncode == 0, yes.stderr


@needs_sh
def test_launcher_blocks_when_the_interpreter_is_broken(tmp_path: Path) -> None:
    for rel in ("backend/.venv/Scripts/python.exe", "backend/.venv/bin/python"):
        fake = tmp_path / rel
        fake.parent.mkdir(parents=True, exist_ok=True)
        fake.write_text("#!/bin/sh\nexit 9009\n", newline="\n")  # like the Store stub
        fake.chmod(0o755)
    r = launch(tmp_path, "git status --short")
    assert r.returncode == 2
    assert "interpreter failed" in r.stderr


@needs_sh
def test_launcher_blocks_when_no_python_is_found(tmp_path: Path) -> None:
    r = launch(tmp_path, "git status --short", path_env=str(tmp_path / "empty-bin"))
    assert r.returncode == 2
    assert "no Python found" in r.stderr


def configured_hook() -> tuple[str, str]:
    data = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    entry = data["hooks"]["PreToolUse"][0]
    return entry["matcher"], entry["hooks"][0]["command"]


def test_settings_pin_the_launcher_and_fail_closed() -> None:
    matcher, command = configured_hook()
    assert {"Bash", "PowerShell"} <= set(matcher.split("|"))
    assert "run_guard.sh" in command and "python" not in command  # never PATH's python
    assert command.rstrip().endswith("|| exit 2")  # sh or the launcher missing still blocks


@needs_sh
def test_configured_command_blocks_when_the_launcher_is_missing(tmp_path: Path) -> None:
    _, command = configured_hook()
    r = subprocess.run(
        [str(SH), "-c", command], input="{}", capture_output=True, text=True, timeout=60,
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(tmp_path)}, check=False,
    )
    assert r.returncode == 2


@needs_sh
def test_configured_command_refuses_the_probe() -> None:
    _, command = configured_hook()
    payload = {"tool_name": "Bash", "tool_input": {"command": "cat .env.guard-selfcheck"}, "cwd": str(REPO_ROOT)}
    r = subprocess.run(
        [str(SH), "-c", command], input=json.dumps(payload), capture_output=True, text=True,
        timeout=60, env={**os.environ, "CLAUDE_PROJECT_DIR": str(REPO_ROOT)}, check=False,
    )
    assert r.returncode == 2 and "Blocked by .claude/hooks/guard.py" in r.stderr


def test_bad_input_fails_closed(repo: Path) -> None:
    r = subprocess.run(
        [sys.executable, str(HOOK)], input="{not json", capture_output=True, text=True, check=False
    )
    assert r.returncode == 2 and "guard hook error" in r.stderr


# ------------------------------------------------------------------ worktrees


@pytest.fixture
def worktrees(tmp_path: Path) -> tuple[Path, Path, Path]:
    """The real layout: the main folder plus two sibling worktrees (names with spaces)."""
    main = tmp_path / "Job Match Ai"
    main.mkdir()
    git(main, "init", "-q", "-b", "main")
    (main / "README.md").write_text("x\n")
    git(main, "add", "README.md")
    git(main, "commit", "-q", "-m", "init")
    p5 = tmp_path / "Job Match Ai-p5"
    docs = tmp_path / "Job Match Ai-docs"
    git(main, "worktree", "add", "-q", "-b", "phase-5a-ui", str(p5))
    git(main, "worktree", "add", "-q", "-b", "docs-claims-wording", str(docs))
    for tree in (main, p5, docs):
        (tree / "docs" / "screenshots" / "chrome-cdp").mkdir(parents=True)
        (tree / "eval" / "private").mkdir(parents=True)
    return main, p5, docs


def wt_blocked(command: str, project: Path, cwd: Path) -> str | None:
    reason, _ = guard.evaluate(command, cwd, project)
    return reason


def test_every_worktree_counts_as_inside(worktrees: tuple[Path, Path, Path]) -> None:
    main, p5, _ = worktrees
    roots = guard.worktree_roots(main)
    assert {r.name for r in roots} == {"Job Match Ai", "Job Match Ai-p5", "Job Match Ai-docs"}
    # The same answer from inside a linked worktree.
    assert {r.name for r in guard.worktree_roots(p5)} == {r.name for r in roots}


@pytest.mark.parametrize("tree", ["main", "p5", "docs"])
def test_rm_rf_inside_any_worktree_is_allowed(worktrees: tuple[Path, Path, Path], tree: str) -> None:
    main, p5, docs = worktrees
    where = {"main": main, "p5": p5, "docs": docs}[tree]
    # From that worktree, with a relative path...
    assert wt_blocked("rm -rf docs/screenshots/chrome-cdp", main, where) is None
    # ...and from the main folder, with an absolute path into it.
    assert wt_blocked(f'rm -rf "{where / "docs" / "screenshots" / "chrome-cdp"}"', main, main) is None
    assert wt_blocked(f'Remove-Item -Recurse "{where / "docs" / "screenshots"}"', main, main) is None


@pytest.mark.parametrize("tree", ["main", "p5", "docs"])
def test_a_worktree_root_is_never_deleted(worktrees: tuple[Path, Path, Path], tree: str) -> None:
    main, p5, docs = worktrees
    where = {"main": main, "p5": p5, "docs": docs}[tree]
    reason = wt_blocked(f'rm -rf "{where}"', main, main)
    assert reason and "git worktree remove" in reason


@pytest.mark.parametrize("tree", ["main", "p5", "docs"])
def test_protected_folders_are_protected_in_every_worktree(worktrees: tuple[Path, Path, Path], tree: str) -> None:
    main, p5, docs = worktrees
    where = {"main": main, "p5": p5, "docs": docs}[tree]
    assert wt_blocked("rm -rf eval/private", main, where)
    assert wt_blocked(f'rm -rf "{where / "eval"}"', main, main)


def test_a_sibling_folder_that_is_not_a_worktree_stays_outside(worktrees: tuple[Path, Path, Path]) -> None:
    main, _, _ = worktrees
    stranger = main.parent / "Job Match Ai-old"
    (stranger / "docs").mkdir(parents=True)
    assert wt_blocked(f'rm -rf "{stranger / "docs"}"', main, main)


def test_a_removed_worktree_is_outside_again(worktrees: tuple[Path, Path, Path]) -> None:
    main, _, docs = worktrees
    git(main, "worktree", "remove", "--force", str(docs))
    docs.mkdir()
    (docs / "leftover").mkdir()
    assert wt_blocked(f'rm -rf "{docs / "leftover"}"', main, main)


def test_a_nested_worktree_keeps_its_protected_folders(worktrees: tuple[Path, Path, Path]) -> None:
    main, _, _ = worktrees
    nested = main / ".claude" / "worktrees" / "n1"
    git(main, "worktree", "add", "-q", "-b", "n1", str(nested))
    (nested / "eval" / "private").mkdir(parents=True)
    (nested / "scratch").mkdir()
    assert wt_blocked(f'rm -rf "{nested / "eval" / "private"}"', main, main)
    assert wt_blocked("rm -rf eval/private", main, nested)
    assert wt_blocked("rm -rf scratch", main, nested) is None


def test_a_folder_holding_a_worktree_cannot_be_deleted(worktrees: tuple[Path, Path, Path]) -> None:
    main, _, _ = worktrees
    nested = main / ".claude" / "worktrees" / "n1"
    git(main, "worktree", "add", "-q", "-b", "n1", str(nested))
    for target in (".claude/worktrees", ".claude"):
        reason = wt_blocked(f"rm -rf {target}", main, main)
        assert reason and "git worktree remove" in reason


def test_only_worktrees_inside_or_named_after_the_main_folder_are_trusted(
    worktrees: tuple[Path, Path, Path],
) -> None:
    main, _, _ = worktrees
    # A worktree somewhere else (or a tampered .git/worktrees entry pointing there).
    elsewhere = main.parent / "Unrelated Project"
    git(main, "worktree", "add", "-q", "-b", "elsewhere", str(elsewhere))
    (elsewhere / "stuff").mkdir()
    assert elsewhere not in guard.worktree_roots(main)
    assert wt_blocked(f'rm -rf "{elsewhere / "stuff"}"', main, main)


def test_a_stale_worktree_entry_is_not_trusted(worktrees: tuple[Path, Path, Path]) -> None:
    main, _, docs = worktrees
    # Deleted by hand, not with `git worktree remove`: git still lists it, as prunable.
    shutil.rmtree(docs)
    docs.mkdir()
    (docs / "leftover").mkdir()
    assert docs.resolve() not in guard.worktree_roots(main)
    assert wt_blocked(f'rm -rf "{docs / "leftover"}"', main, main)


def test_when_git_fails_only_the_project_counts(
    worktrees: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    main, p5, _ = worktrees
    monkeypatch.setattr(guard, "run_git", lambda *_a, **_k: [])
    assert guard.worktree_roots(main) == [main.resolve()]
    assert wt_blocked(f'rm -rf "{p5 / "docs"}"', main, main)
    assert wt_blocked("rm -rf docs/screenshots", main, main) is None


def test_the_same_trees_count_from_a_linked_worktree(worktrees: tuple[Path, Path, Path]) -> None:
    main, p5, docs = worktrees
    assert wt_blocked(f'rm -rf "{docs / "docs" / "screenshots"}"', p5, p5) is None
    assert wt_blocked(f'rm -rf "{main / "docs" / "screenshots"}"', p5, p5) is None


def test_a_tampered_linked_worktree_git_file_is_not_trusted(worktrees: tuple[Path, Path, Path]) -> None:
    main, p5, _ = worktrees
    # Another repo somewhere else, which a rewritten p5/.git would make git call "main".
    precious = main.parent / "Precious"
    precious.mkdir()
    git(precious, "init", "-q", "-b", "main")
    (precious / "data").mkdir()
    link = p5 / ".git"
    link.unlink()  # git marks it hidden on Windows, which refuses an overwrite
    link.write_text(f"gitdir: {(precious / '.git').as_posix()}\n")
    roots = guard.worktree_roots(p5)
    assert precious.resolve() not in roots
    assert wt_blocked(f'rm -rf "{precious / "data"}"', p5, p5)


def test_a_tampered_gitdir_entry_outside_the_naming_rule_is_not_trusted(
    worktrees: tuple[Path, Path, Path],
) -> None:
    main, _, docs = worktrees
    other = main.parent / "Somewhere Else"
    (other / "data").mkdir(parents=True)
    # The admin folder git keeps for docs (its name can differ from the folder's).
    admin = Path((docs / ".git").read_text().split("gitdir:", 1)[1].strip())
    (other / ".git").write_text(f"gitdir: {admin.as_posix()}\n")
    gitdir = admin / "gitdir"
    gitdir.chmod(0o644)
    gitdir.write_text(f"{(other / '.git').as_posix()}\n")
    assert other.resolve() not in guard.worktree_roots(main)
    assert wt_blocked(f'rm -rf "{other / "data"}"', main, main)


def test_a_sibling_named_only_main_dash_is_not_trusted(tmp_path: Path) -> None:
    main = tmp_path / "Job Match Ai"
    assert guard.trusted_worktree(tmp_path / "Job Match Ai-p5", main)
    assert not guard.trusted_worktree(tmp_path / "Job Match Ai-", main)
    assert not guard.trusted_worktree(tmp_path / "Job Match Aix", main)


@pytest.mark.parametrize("target", [".git", ".git/worktrees", ".claude/hooks", ".claude"])
def test_the_repository_and_the_guard_cannot_be_deleted(worktrees: tuple[Path, Path, Path], target: str) -> None:
    main, p5, _ = worktrees
    (main / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
    assert wt_blocked(f"rm -rf {target}", main, main)
    # A linked worktree's .git file (its link to the repo) too.
    assert wt_blocked("rm -rf .git", main, p5)

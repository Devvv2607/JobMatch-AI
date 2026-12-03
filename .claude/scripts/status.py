"""Project status in one screen (the /status command). Changes nothing in the repo or the
stack; it does run `git fetch origin main` (network) to compare with main. Stdlib only.

PowerShell:  python .claude\\scripts\\status.py
Git Bash:    python .claude/scripts/status.py

Shows: a guard self-check first (the hook launcher must refuse one harmless probe and
allow a normal command; exit code 1 if it does not), then the branch and how it stands against origin/main, running containers, judge label
counts, free RAM and disk (with the CLAUDE.md thresholds), the latest CI run for this
branch, and the last ingest run (with its boards that returned HTTP 404: gone, or day N
of the 3-day streak). Any part that cannot be read says so and the rest still
prints.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".claude" / "hooks"))
from guard import DISK_WARN_GB, RAM_WARN_GB, free_disk_gb, free_ram_gb  # noqa: E402


def sh(*cmd: str, timeout: int = 30) -> tuple[int, str]:
    try:
        r = subprocess.run(
            list(cmd), cwd=ROOT, capture_output=True, text=True, timeout=timeout, check=False,
            encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, f"{type(exc).__name__}: {exc}"
    return r.returncode, (r.stdout or r.stderr).strip()


def section(title: str) -> None:
    print(f"\n== {title}")


SETTINGS = ROOT / ".claude" / "settings.json"
PROBE_BLOCK = "cat .env.guard-selfcheck"  # harmless: the file does not exist
PROBE_ALLOW = "git status --short"


def hook_entry() -> tuple[str | None, str]:
    """(the PreToolUse hook command for Bash and PowerShell in .claude/settings.json, or
    None; what is wrong with it, or "")."""
    try:
        data = json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"cannot read {SETTINGS.name}: {exc}"
    for entry in (data.get("hooks") or {}).get("PreToolUse") or []:
        tools = set(str(entry.get("matcher", "")).split("|"))
        for hook in entry.get("hooks") or []:
            command = str(hook.get("command", ""))
            if "run_guard.sh" in command:
                if not {"Bash", "PowerShell"} <= tools:
                    return command, f"matcher {entry.get('matcher')!r} misses Bash or PowerShell"
                return command, ""
    return None, "no PreToolUse hook runs .claude/hooks/run_guard.sh"


def guard_interpreter() -> str:
    """Which interpreter run_guard.sh picks (the same order and test as the launcher)."""
    import os
    for py in (ROOT / "backend/.venv/Scripts/python.exe", ROOT / "backend/.venv/bin/python"):
        if py.exists() and os.access(py, os.X_OK):
            return str(py.relative_to(ROOT))
    return "py -3" if shutil.which("py") else "none (every command would be blocked)"


def find_sh() -> tuple[str | None, str]:
    """(the `sh` to run the hook with, where it came from). PATH first, as Claude Code finds
    it. A plain PowerShell usually lacks Git's tools on PATH although Claude Code runs its
    hooks through Git Bash: then Git for Windows' own sh.exe, found next to git.exe on PATH
    or in the standard install folders. (None, the places searched) if there is none."""
    if found := shutil.which("sh"):
        return found, "PATH"
    roots: list[Path] = []
    if git := shutil.which("git"):
        exe = Path(git).resolve()
        roots += [exe.parent.parent, exe.parent.parent.parent]  # <Git>/cmd, <Git>/mingw64/bin
    for var, sub in (
        ("ProgramFiles", "Git"),
        ("ProgramW6432", "Git"),
        ("ProgramFiles(x86)", "Git"),
        ("LOCALAPPDATA", "Programs/Git"),
    ):
        if base := os.environ.get(var):
            roots.append(Path(base) / sub)
    searched: list[str] = []
    for root in roots:
        for rel in ("bin/sh.exe", "usr/bin/sh.exe"):
            candidate = root / rel
            if str(candidate) in searched:
                continue
            searched.append(str(candidate))
            if candidate.is_file():
                return str(candidate), "Git for Windows (not on PATH)"
    return None, "; ".join(searched) or "no Git for Windows install folder known"


def run_hook(shell: str, hook_command: str, command: str, origin: str = "PATH") -> tuple[int, str]:
    """Run the hook command string exactly as configured, with a tool call on stdin."""
    import os

    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(ROOT)})
    try:
        r = subprocess.run(
            [shell, "-c", hook_command], input=payload, capture_output=True, text=True,
            timeout=60, env=hook_env(shell, origin), check=False,
            encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, f"{type(exc).__name__}: {exc}"
    return r.returncode, r.stderr.strip()


def hook_env(shell: str, origin: str = "PATH") -> dict[str, str]:
    """The hook's environment. An sh from PATH runs with PATH as it is (as Claude Code
    runs it). With an sh found outside PATH, its folder and Git's usr/bin go first on PATH
    so the launcher's tools (dirname, ...) resolve as in Git Bash."""
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(ROOT)}
    if origin == "PATH":
        return env
    folder = Path(shell).parent
    git_root = folder.parent.parent if folder.name == "bin" and folder.parent.name == "usr" else folder.parent
    extra = [str(folder), str(git_root / "usr" / "bin")]
    env["PATH"] = os.pathsep.join([*extra, env.get("PATH", "")])
    return env


def guard_selfcheck() -> bool:
    """The hook as Claude Code runs it: the configured command, with `sh` from PATH as the
    hook runner finds it (or Git for Windows' sh.exe, see find_sh); a harmless probe must
    be refused and a normal command allowed. Returns False if the guard is not working."""
    section("Guard self-check")
    hook_command, problem = hook_entry()
    if hook_command is None or problem:
        print(f"FAIL: {problem}")
        print("GUARD NOT WORKING: stop and fix it before running anything else.")
        return False
    shell, origin = find_sh()
    if shell is None:
        print("FAIL: no `sh`: not on PATH, and no Git for Windows sh.exe in " + origin)
        print("GUARD NOT WORKING: stop and fix it before running anything else.")
        return False
    print(f"hook: {hook_command}")
    print(f"sh: {shell} (from {origin})")
    print(f"interpreter: {guard_interpreter()}")
    code_b, err_b = run_hook(shell, hook_command, PROBE_BLOCK, origin)
    code_a, err_a = run_hook(shell, hook_command, PROBE_ALLOW, origin)
    ok_b = code_b == 2 and "Blocked by .claude/hooks/guard.py" in err_b
    ok_a = code_a == 0
    print(f"probe `{PROBE_BLOCK}`: {'refused (ok)' if ok_b else f'NOT REFUSED (exit {code_b}): {err_b[:200]}'}")
    print(f"probe `{PROBE_ALLOW}`: {'allowed (ok)' if ok_a else f'NOT ALLOWED (exit {code_a}): {err_a[:200]}'}")
    if not (ok_b and ok_a):
        print("GUARD NOT WORKING: stop and fix it before running anything else.")
    else:
        print(f"guard OK (via {shell})")
    return ok_b and ok_a


def git_state() -> None:
    section("Git")
    _, branch = sh("git", "rev-parse", "--abbrev-ref", "HEAD")
    _, dirty = sh("git", "status", "--porcelain")
    sh("git", "fetch", "-q", "origin", "main")
    _, counts = sh("git", "rev-list", "--left-right", "--count", "origin/main...HEAD")
    behind, ahead = (counts.split() + ["?", "?"])[:2]
    print(f"branch {branch}: {ahead} ahead / {behind} behind origin/main; "
          f"{len(dirty.splitlines()) if dirty else 0} uncommitted changes")


def containers() -> None:
    section("Containers (running)")
    code, out = sh("docker", "ps", "--format", "{{.Names}}\t{{.Status}}")
    print(out if code == 0 and out else ("none" if code == 0 else f"docker not reachable: {out[:200]}"))


def labels() -> None:
    section("Judge labels (records per file)")
    found = False
    for f in sorted((ROOT / "eval" / "labels").glob("*/judge*.jsonl")):
        if "sample" in f.name:
            continue
        with f.open("rb") as fh:
            n = sum(1 for line in fh if line.strip())
        print(f"{f.parent.name}/{f.name}: {n}")
        found = True
    if not found:
        print("no label files")


def resources() -> None:
    section("Resources")
    ram, disk = free_ram_gb(), free_disk_gb(ROOT)
    ram_s = "?" if ram is None else f"{ram:.1f} GB" + ("  LOW" if ram < RAM_WARN_GB else "")
    disk_s = "?" if disk is None else f"{disk:.1f} GB" + ("  STOP: under 15 GB" if disk < DISK_WARN_GB else "")
    print(f"free RAM {ram_s} (warn under {RAM_WARN_GB:.0f} GB); free disk C: {disk_s}")


def ci() -> None:
    section("Latest CI run (this branch, else main)")
    _, branch = sh("git", "rev-parse", "--abbrev-ref", "HEAD")
    for b in dict.fromkeys((branch, "main")):
        code, out = sh(
            "gh", "run", "list", "--branch", b, "--limit", "1",
            "--json", "status,conclusion,displayTitle,createdAt,headSha,url",
        )
        if code != 0:
            print(f"gh not available: {out[:200]}")
            return
        runs = json.loads(out or "[]")
        if runs:
            r = runs[0]
            print(f"{b}: {r['conclusion'] or r['status']} | {r['displayTitle'][:70]} | "
                  f"{r['headSha'][:7]} | {r['createdAt']}\n  {r['url']}")
            return
    print("no runs found")


def ingest() -> None:
    section("Last ingest run")
    q = (
        "select max(started_at), max(finished_at), "
        "string_agg(source || ':' || status, ' ' order by source) "
        "from ingest_runs where run_id = (select run_id from ingest_runs order by started_at desc limit 1)"
    )
    code, out = sh("docker", "exec", "jobmatch-db-1", "psql", "-U", "jobmatch", "-d", "jobmatch", "-Atc", q)
    if code != 0:
        print(f"database not reachable: {out[:200]}")
        return
    started, finished, statuses = (out.split("|") + ["", "", ""])[:3]
    print(f"started {started}, finished {finished or 'not finished'}\n  {statuses}")
    boards_not_found()
    # Same rule as /readyz (app/api/health.py). The threshold comes from this shell's
    # INGEST_STALE_ALERT_HOURS when set (the script never reads .env), else the default 26.
    try:
        hours = float(os.environ.get("INGEST_STALE_ALERT_HOURS") or 26)
    except ValueError:
        hours = 26.0
    q = (
        "select max(finished_at), "
        f"coalesce(extract(epoch from now() - max(finished_at)) / 3600 > {hours}, true) "
        "from ingest_runs where status in ('succeeded', 'partial')"
    )
    code, out = sh("docker", "exec", "jobmatch-db-1", "psql", "-U", "jobmatch", "-d", "jobmatch", "-Atc", q)
    if code == 0:
        last, stale = (out.split("|") + ["", ""])[:2]
        verdict = f"INGEST STALE (no successful ingest for over {hours:g} h)" if stale == "t" else "ok"
        print(f"  last successful ingest: {last or 'never'} -> {verdict}")


BOARD_NOT_FOUND = "board not found (HTTP 404)"  # backend/app/ingest/sources/base.py
GONE_AFTER_DAYS = 3  # GONE_AFTER_NOT_FOUND_DAYS in backend/app/ingest/runner.py (keep in step)


def describe_not_found(rows: str) -> list[str]:
    """Lines for psql rows `source:board|gone|not_found_days|expired` (empty fields as '')."""
    gone, pending = [], []
    for line in rows.splitlines():
        board, is_gone, days, expired = (line.split("|") + ["", "", "", ""])[:4]
        if is_gone == "true":
            gone.append(f"{board} ({expired or 0} jobs expired this run)")
        elif days in ("", "?"):
            pending.append(f"{board} (no day count yet)")
        else:
            pending.append(f"{board} (day {days} of {GONE_AFTER_DAYS})")
    lines = []
    if gone:
        lines.append(
            f"  BOARDS GONE (HTTP 404 on {GONE_AFTER_DAYS}+ dates; fix or remove the config entry): "
            + ", ".join(gone)
        )
    if pending:
        lines.append("  boards returning HTTP 404: " + ", ".join(pending))
    return lines


def boards_not_found() -> None:
    """The last run's boards that returned HTTP 404: gone ones (jobs expired; fix or
    remove the config entry) and ones on their way (day N of the streak)."""
    q = (
        "select r.source || ':' || (f->>'board'), coalesce(f->>'gone', ''), "
        "coalesce(f->>'not_found_days', '?'), coalesce(f->>'expired', '') "
        "from ingest_runs r cross join jsonb_array_elements(r.failures) f "
        "where r.run_id = (select run_id from ingest_runs order by started_at desc limit 1) "
        f"and f->>'error' = '{BOARD_NOT_FOUND}' order by 1"
    )
    code, out = sh("docker", "exec", "jobmatch-db-1", "psql", "-U", "jobmatch", "-d", "jobmatch", "-Atc", q)
    if code != 0 or not out:
        return
    for line in describe_not_found(out):
        print(line)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(f"JobMatch status ({ROOT})")
    try:
        guard_ok = guard_selfcheck()
    except Exception as exc:  # report, never hide, a broken self-check
        print(f"  (guard self-check failed: {type(exc).__name__}: {exc})")
        guard_ok = False
    for part in (git_state, containers, labels, resources, ci, ingest):
        try:
            part()
        except Exception as exc:  # one broken part must not hide the rest
            print(f"  ({part.__name__} failed: {type(exc).__name__}: {exc})")
    return 0 if guard_ok else 1


if __name__ == "__main__":
    sys.exit(main())

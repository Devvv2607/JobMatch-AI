"""The quota-aware judge loop's decisions (app/eval/until_done.py)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.eval.until_done import FAILURE_RETRY, GROQ_RETRY, decide

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)  # 04:00 Pacific


def test_done_only_on_the_judges_zero_left_line() -> None:
    assert decide("JudgeRun(...)\n0 pairs left\n", NOW) == ("done", 0.0)
    assert decide("30 pairs left\n", NOW)[0] == "unexpected end"
    assert decide("STOPPED: groq daily quota reached; 30 pairs left. Resume", NOW)[0] != "done"


def test_gemini_waits_until_midnight_pacific_plus_a_minute() -> None:
    what, wait = decide("STOPPED: gemini daily request budget reached; 398 pairs left", NOW)
    assert what == "gemini daily cap"
    assert wait == 20 * 3600 + 60  # 04:00 -> 00:00 Pacific, + 60 s


def test_groq_quota_and_failures_retry_later() -> None:
    assert decide("STOPPED: groq daily quota reached; 30 pairs left", NOW) == (
        "groq daily quota",
        GROQ_RETRY,
    )
    assert decide("STOPPED after consecutive failures (x); 5 pairs left", NOW) == (
        "consecutive failures",
        FAILURE_RETRY,
    )


def test_out_file_and_last_line_check(tmp_path: Path) -> None:
    from app.eval import EVAL_DIR
    from app.eval.until_done import last_line_ok, out_file

    args = ["--set", "s1", "--provider", "groq", "--out", "judge-x.jsonl"]
    assert out_file(args) == EVAL_DIR / "labels" / "s1" / "judge-x.jsonl"
    assert out_file(["--set", "s1"]) == EVAL_DIR / "labels" / "s1" / "judge.jsonl"
    path = tmp_path / "judge.jsonl"
    assert last_line_ok(path)  # absent
    path.write_text('{"pair_id": "a"}\n{"pair_id": "b"}\n')
    assert last_line_ok(path)
    path.write_text('{"pair_id": "a"}\n{"pair_id": "b", "lab')
    assert not last_line_ok(path)
    path.write_text('{"pair_id": "a"}\n{"pair_id": "b", "lab\n')
    assert not last_line_ok(path)


class FakeClock:
    """Wall clock that sleep() advances; jump() is a laptop sleep (time passes, no poll)."""

    def __init__(self, start: datetime) -> None:
        self.t = start
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += timedelta(seconds=seconds)
        if len(self.sleeps) == 3:  # the VM pauses for 10 hours mid-wait
            self.t += timedelta(hours=10)


def test_wait_polls_the_wall_clock_so_a_laptop_sleep_cannot_delay_the_resume(
    tmp_path: Path,
) -> None:
    from app.eval.until_done import POLL, wait_until

    clock = FakeClock(NOW)
    resume_at = NOW + timedelta(hours=12)
    log_path = tmp_path / "run.log"
    wait_until(resume_at, log_path, now=clock.now, sleep=clock.sleep)
    assert clock.t >= resume_at
    assert clock.t - resume_at <= timedelta(seconds=POLL)  # resumed within one poll
    assert max(clock.sleeps) <= POLL  # never one long sleep
    # After the 10 h jump only ~2 h of polling remain, not another 12 h.
    assert len(clock.sleeps) < 2 * 3600 / POLL + 10


def test_wait_logs_an_hourly_heartbeat(tmp_path: Path) -> None:
    from app.eval.until_done import wait_until

    class Steady(FakeClock):
        def sleep(self, seconds: float) -> None:
            self.sleeps.append(seconds)
            self.t += timedelta(seconds=seconds)

    clock = Steady(NOW)
    log_path = tmp_path / "run.log"
    wait_until(NOW + timedelta(hours=3, minutes=10), log_path, now=clock.now, sleep=clock.sleep)
    beats = [line for line in log_path.read_text().splitlines() if "heartbeat" in line]
    assert len(beats) == 3
    assert "resume at 2026-11-27T15:10:00+00:00" in beats[0]


def test_wait_returns_at_once_when_the_time_has_passed(tmp_path: Path) -> None:
    from app.eval.until_done import wait_until

    clock = FakeClock(NOW)
    wait_until(NOW - timedelta(minutes=1), tmp_path / "run.log", now=clock.now, sleep=clock.sleep)
    assert clock.sleeps == []


# --- rounds are supervised too (2026-12-08: a resume round ran two days with no log line)


class FakeChild:
    """A round that writes a line every `every` checks, for `checks` checks, then exits
    0; or never exits if `checks` is None. Each sleep is one check of awake time."""

    def __init__(self, log_path: Path, every: int | None, checks: int | None) -> None:
        self.log_path, self.every, self.checks = log_path, every, checks
        self.seen = 0
        self.stopped = False

    def tick(self) -> None:
        self.seen += 1
        if self.every and self.seen % self.every == 0:
            with self.log_path.open("a") as f:
                f.write("p01-pdf_single: json first\n")

    def poll(self) -> int | None:
        if self.stopped:
            return -15
        return 0 if self.checks is not None and self.seen >= self.checks else None

    def terminate(self) -> None:
        self.stopped = True

    def kill(self) -> None:
        self.stopped = True

    def wait(self, timeout: float | None = None) -> int:
        return -15


def run_round(
    tmp_path: Path, child_every: int | None, checks: int | None, pause_at: int | None = None
) -> tuple[int | None, list[str], FakeChild]:
    from app.eval import until_done as u

    log_path = tmp_path / "run.log"
    log_path.write_text("")
    child = FakeChild(log_path, child_every, checks)
    clock = {"t": datetime(2026, 12, 5, 16, 22, tzinfo=UTC)}

    def sleep(seconds: float) -> None:
        clock["t"] += timedelta(seconds=seconds)
        if pause_at is not None and child.seen == pause_at:
            clock["t"] += timedelta(hours=40)  # the laptop sleeps; the VM is paused
        child.tick()

    code = u.supervise(child, log_path, None, now=lambda: clock["t"], sleep=sleep)
    return code, log_path.read_text().splitlines(), child


def test_a_round_that_writes_is_left_alone_across_a_long_vm_pause(tmp_path: Path) -> None:
    code, lines, child = run_round(tmp_path, child_every=2, checks=40, pause_at=10)
    assert code == 0 and not child.stopped
    beats = [line for line in lines if "heartbeat: round running" in line]
    assert beats, "an hourly heartbeat while the round runs"
    # The first heartbeat after the pause shows the wall-clock age, pause included.
    assert any(int(b.split("running ")[1].split(" min")[0]) > 40 * 60 for b in beats)
    assert not any("stalled" in line for line in lines)


def test_a_silent_round_is_stopped_after_thirty_awake_minutes(tmp_path: Path) -> None:
    from app.eval import until_done as u

    code, lines, child = run_round(tmp_path, child_every=None, checks=None, pause_at=2)
    assert code is None and child.stopped
    assert child.seen == u.STALL_CHECKS  # the 40 h pause didn't count: awake checks did
    assert any("stalled: no output for 30 min of awake time" in line for line in lines)


def test_a_round_that_only_writes_its_output_file_is_not_stalled(tmp_path: Path) -> None:
    """A judge logging at WARNING writes no log lines, only its output file."""
    from app.eval import until_done as u

    log_path, out = tmp_path / "run.log", tmp_path / "judge.jsonl"
    log_path.write_text("")
    child = FakeChild(out, every=2, checks=u.STALL_CHECKS * 3)  # writes to the output file
    clock = {"t": datetime(2026, 12, 8, 6, 0, tzinfo=UTC)}

    def sleep(seconds: float) -> None:
        clock["t"] += timedelta(seconds=seconds)
        child.tick()

    assert u.supervise(child, log_path, out, now=lambda: clock["t"], sleep=sleep) == 0
    assert not child.stopped

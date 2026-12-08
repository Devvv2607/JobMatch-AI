"""The Groq resume eval runner (app/eval/resume_llm_eval.py), with a scripted provider:
no quota. It records one line per document, stops at the daily cap without writing the
document, refuses a model mismatch and resumes where it stopped."""

import json
from pathlib import Path
from typing import Any

import pytest

from app.core.config import get_settings
from app.core.llm.types import Completion, Message, ProviderError
from app.eval import resume_llm_eval as ev
from app.eval import until_done
from app.eval.resume_eval import HELD_OUT_SEED
from app.eval.synthetic_resumes import build


class Scripted:
    name, model = "groq", "openai/gpt-oss-120b"

    def __init__(self, cap_after: int | None = None) -> None:
        self.calls = 0
        self.cap_after = cap_after

    async def complete(self, messages: list[Message], **_: Any) -> Completion:
        self.calls += 1
        if self.cap_after is not None and self.calls > self.cap_after:
            raise ProviderError("tokens per day", retryable=False, status=429, daily_cap=True)
        user = next(m["content"] for m in messages if m["role"] == "user")
        # Quote the first job line the resume shows, as a model would.
        line = next(
            (ln for ln in user.splitlines() if "Engineer" in ln or "Analyst" in ln), ""
        ).strip()
        title = line.split(",")[0].strip()
        return Completion(
            text=json.dumps({"jobs": [{"title": {"value": title, "quote": title}}]}),
            prompt_tokens=100,
            completion_tokens=20,
        )


@pytest.fixture
def scripted(monkeypatch: pytest.MonkeyPatch) -> dict[str, Scripted]:
    holder: dict[str, Scripted] = {"p": Scripted()}
    monkeypatch.setattr(ev, "groq_provider", lambda *_: holder["p"])
    monkeypatch.setattr(ev, "documents", lambda: build(seed=HELD_OUT_SEED)[:3])
    return holder


async def test_two_documents_are_scored_and_recorded(
    scripted: dict[str, Scripted], tmp_path: Path
) -> None:
    out = tmp_path / "groq.jsonl"
    assert await ev.run(out, limit=2, pace=0) == 0
    rows = ev.done_lines(out)
    assert [r["model"] for r in rows] == [get_settings().groq_model] * 2
    assert all(r["llm"]["json"] == "first" for r in rows)
    assert all(r["result"]["leaked"] == [] for r in rows)
    assert all(r["result"]["titles_truth"] for r in rows)
    summary = ev.report(out)
    assert summary["documents_done"] == 2 and summary["json"]["first"] == 2
    assert summary["overall"]["titles_employers"] is not None
    # Resumes where it stopped: only the third document is left.
    assert await ev.run(out, limit=None, pace=0) == 0
    assert len(ev.done_lines(out)) == 3


async def test_the_daily_cap_stops_cleanly_without_writing_the_document(
    scripted: dict[str, Scripted], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scripted["p"] = Scripted(cap_after=1)
    out = tmp_path / "groq.jsonl"
    await ev.run(out, limit=None, pace=0)
    printed = capsys.readouterr().out
    assert "STOPPED: groq daily quota" in printed
    assert len(ev.done_lines(out)) == 1
    assert until_done.decide(printed, until_done.utc_now())[0] == "groq daily quota"


async def test_a_different_model_is_refused(scripted: dict[str, Scripted], tmp_path: Path) -> None:
    out = tmp_path / "groq.jsonl"
    out.write_text(json.dumps({"doc_id": "x", "model": "openai/gpt-oss-20b"}) + "\n")
    assert await ev.run(out, limit=1, pace=0) == 2


def test_until_done_sees_the_runner_finish() -> None:
    assert until_done.decide("3 done\n0 documents left\n", until_done.utc_now())[0] == "done"


async def test_a_document_refused_before_any_call_neither_crashes_run_nor_report(
    scripted: dict[str, Scripted],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    failure = [d for d in build(seed=HELD_OUT_SEED) if d.truth.group == "failure"][:1]
    monkeypatch.setattr(ev, "documents", lambda: [*failure, *build(seed=HELD_OUT_SEED)[:1]])
    out = tmp_path / "groq.jsonl"
    assert await ev.run(out, limit=None, pace=0) == 0
    assert "refused" in capsys.readouterr().out
    rows = ev.done_lines(out)
    assert len(rows) == 2 and rows[0]["llm"] is None
    summary = ev.report(out)
    assert summary["json"]["first"] == 1

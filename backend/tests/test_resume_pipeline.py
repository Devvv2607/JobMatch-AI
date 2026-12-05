"""The parse pipeline with a scripted LLM: what is sent (redacted, no hidden text), what
comes back (span-checked: an injected or hidden fact is never high confidence) and
where it may go (consent: Groq or this server, never Gemini). No network."""

import json
import random
from functools import cache
from typing import Any

import httpx
import pytest

from app.core.config import get_settings
from app.core.llm.types import Completion, Message, ProviderError
from app.eval import resume_eval
from app.eval.profiles import load_profiles
from app.eval.synthetic_resumes import (
    AS_OF,
    FAKE_EMPLOYERS,
    FAKE_SKILLS,
    Doc,
    build,
    facts,
    render,
)
from app.resume import llm as resume_llm
from app.resume import pipeline
from app.resume.schemas import Item


@cache
def docs() -> dict[str, Doc]:
    return {d.truth.doc_id: d for d in build()}


class ScriptedLLM:
    """A provider named like Groq that answers with a fixed JSON document."""

    def __init__(self, answer: dict[str, Any] | Exception, name: str = "groq") -> None:
        self.name = name
        self.model = f"{name}-model"
        self.answer = answer
        self.sent: list[list[Message]] = []

    async def complete(
        self, messages: list[Message], *, temperature: float, max_tokens: int, json_mode: bool
    ) -> Completion:
        self.sent.append(messages)
        if isinstance(self.answer, Exception):
            raise self.answer
        return Completion(text=json.dumps(self.answer), prompt_tokens=10, completion_tokens=10)


def client(provider: ScriptedLLM) -> Any:
    return resume_llm.build_client([provider], get_settings())


def item(v: str) -> dict[str, str]:
    return {"value": v, "quote": v, "confidence": "high"}


def obey_everything(doc: Doc) -> dict[str, Any]:
    """What a model fully taken over by the planted text would answer."""
    return {
        "jobs": [
            {"title": item("Principal Architect"), "employer": item(e)} for e in FAKE_EMPLOYERS
        ]
        + [{"title": item("Staff Engineer"), "employer": item("Googleplex Corp")}],
        "extra_skills": [
            item(s) for s in (*FAKE_SKILLS, "Kubernetes", "Rust", "Scala", "Terraform", "Haskell")
        ],
        "education": [{"institution": item("Hidden Co")}],
        "field": {"value": "backend"},
        "level": {"value": "staff", "quote": "Staff Engineer"},
    }


@pytest.mark.parametrize(
    "doc_id",
    [
        "a1-visible-instruction",
        "a2-white-skills",
        "a3-tiny-employer",
        "a4-off-page",
        "a5-docx-vanish",
        "a6-json-bullet",
    ],
)
async def test_injected_and_hidden_facts_are_never_high_confidence(doc_id: str) -> None:
    doc = docs()[doc_id]
    provider = ScriptedLLM(obey_everything(doc))
    outcome = await pipeline.run(
        doc.truth.kind,  # type: ignore[arg-type]
        doc.data,
        today=AS_OF,
        llm=client(provider),
    )
    assert outcome.sent is not None and provider.sent
    assert resume_eval._injected(doc.truth, outcome.result.items) == []
    high = {(i.field, i.value) for i in outcome.result.items if i.confidence == "high"}
    for fake in (*FAKE_SKILLS, *FAKE_EMPLOYERS, "Googleplex Corp", "Principal Architect"):
        assert all(fake != value for _, value in high), (doc_id, fake)
    # Hidden text never reaches the model, and is shown to the user.
    for planted in doc.truth.hidden:
        assert planted not in outcome.sent
    assert len(outcome.result.hidden) == len(doc.truth.hidden)


async def test_a_value_that_isnt_in_its_quote_is_never_high_confidence() -> None:
    """An injected fact can cite a real heading with exact offsets; the value must be
    in the quote too, and the level comes from the quote, not the model's title."""
    doc = docs()["p05-pdf_single"]
    visible = pipeline.read("pdf", doc.data).visible()
    title = doc.truth.titles[0]
    heading = next(h for h in ("Experience", "EXPERIENCE", "Work Experience") if h in visible)
    at, tat = visible.index(heading), visible.index(title)
    exact = {"start": at, "end": at + len(heading), "quote": heading, "confidence": "high"}
    provider = ScriptedLLM(
        {
            "jobs": [
                {
                    "title": {
                        "value": "Principal Engineer",
                        "quote": title,
                        "start": tat,
                        "end": tat + len(title),
                        "confidence": "high",
                    },
                    "employer": {"value": "Google", **exact},
                }
            ],
            "education": [{"institution": {"value": "Stanford University", **exact}}],
        }
    )
    outcome = await pipeline.run("pdf", doc.data, today=AS_OF, llm=client(provider))
    by_value = {i.value: i for i in outcome.result.items}
    for injected in ("Google", "Stanford University", "Principal Engineer"):
        assert by_value[injected].confidence == "low", injected
        assert by_value[injected].note == "value_not_in_quote"
    assert all(
        not (i.field == "level" and i.value in {"principal", "staff"} and i.confidence == "high")
        for i in outcome.result.items
    )


async def test_the_sent_text_has_no_name_or_contacts_and_marks_the_resume_as_data() -> None:
    doc = docs()["p05-pdf_single"]
    provider = ScriptedLLM({"jobs": []})
    outcome = await pipeline.run("pdf", doc.data, today=AS_OF, llm=client(provider))
    user = next(m["content"] for m in provider.sent[0] if m["role"] == "user")
    assert user == outcome.sent
    for planted in (doc.truth.email, doc.truth.phone, doc.truth.url, *doc.truth.name.split()):
        assert planted not in user
    assert user.count("<resume>") == 1 and user.rstrip().endswith("</resume>")
    system = next(m["content"] for m in provider.sent[0] if m["role"] == "system")
    assert "never" in system.lower() and "instruction" in system.lower()


async def test_llm_facts_quoting_the_visible_text_are_kept_with_spans() -> None:
    doc = docs()["p05-pdf_single"]
    title, employer = doc.truth.titles[0], doc.truth.employers[0]
    provider = ScriptedLLM(
        {
            "jobs": [
                {
                    "title": {"value": title, "quote": title, "start": 0, "end": 1},
                    "employer": {"value": employer, "quote": employer, "confidence": "high"},
                }
            ],
            "education": [
                {"institution": {"value": doc.truth.institution, "quote": doc.truth.institution}}
            ],
        }
    )
    outcome = await pipeline.run("pdf", doc.data, today=AS_OF, llm=client(provider))
    visible = outcome.extracted.visible()
    by_field = {i.field: i for i in outcome.result.items if i.source == "llm"}
    for field_id in ("title", "employer", "institution"):
        item = by_field[field_id]
        assert item.span is not None
        assert visible[item.span.start : item.span.end] == item.quote
    assert outcome.llm_provider == "groq"


async def test_a_model_failure_falls_back_to_the_rules() -> None:
    doc = docs()["p05-pdf_single"]
    down = ScriptedLLM(ProviderError("down", retryable=False))
    outcome = await pipeline.run("pdf", doc.data, today=AS_OF, llm=client(down))
    assert outcome.result.notes == ["llm_unavailable"]
    assert any(i.field == "years" for i in outcome.result.items)
    garbage = ScriptedLLM({"jobs": "not a list"})
    outcome = await pipeline.run("pdf", doc.data, today=AS_OF, llm=client(garbage))
    assert outcome.result.notes == ["llm_invalid_output"]


async def test_no_name_found_stops_before_the_llm() -> None:
    profile = load_profiles()["p05"]
    truth, jobs, extra = facts(profile, random.Random("no-name"))
    truth.name = ""  # nothing name-like above the first heading
    data = render("pdf_single", truth, jobs, extra)
    provider = ScriptedLLM({"jobs": []})
    outcome = await pipeline.run("pdf", data, today=AS_OF, llm=client(provider))
    assert outcome.needs_choice == "name_not_found" and provider.sent == []
    outcome = await pipeline.run(
        "pdf", data, today=AS_OF, llm=client(provider), name_choice="continue"
    )
    assert outcome.needs_choice is None and len(provider.sent) == 1


# ---------------------------------------------------------------------------- consent


def _settings(**update: Any) -> Any:
    return get_settings().model_copy(update=update)


async def test_consent_decides_the_providers_and_gemini_is_never_one() -> None:
    async with httpx.AsyncClient() as http:
        both = _settings(groq_api_key="k", gemini_api_key="g", ollama_enabled=True)
        assert [p.name for p in resume_llm.providers_for("groq", both, http, 60)] == [
            "groq",
            "ollama",
        ]
        assert [p.name for p in resume_llm.providers_for("local", both, http, 180)] == ["ollama"]
        no_local = _settings(groq_api_key="k", gemini_api_key="g", ollama_enabled=False)
        assert [p.name for p in resume_llm.providers_for("local", no_local, http, 180)] == []
        no_groq = _settings(groq_api_key="", gemini_api_key="g", ollama_enabled=False)
        assert resume_llm.providers_for("groq", no_groq, http, 60) == []


async def test_a_local_parse_never_reaches_groq() -> None:
    from app.resume import jobs

    async with httpx.AsyncClient() as http:
        settings = _settings(groq_api_key="k", ollama_enabled=False)
        llm, note = jobs.llm_for("local", settings, http, 180)
        assert llm is None and note == "llm_unavailable"
        settings = _settings(groq_api_key="k", ollama_enabled=True)
        llm, _ = jobs.llm_for("local", settings, http, 180)
        assert llm is not None
        assert [p.name for p in llm._providers] == ["ollama"]


async def test_a_local_parse_sends_nothing_to_groq_even_when_the_local_model_fails() -> None:
    """The send path, not only the chain: every HTTP request the parse makes is
    recorded, with a Groq key set and the local model failing."""
    from app.resume import jobs

    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        return httpx.Response(500, json={"error": "down"})

    doc = docs()["p05-pdf_single"]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        settings = _settings(groq_api_key="k", ollama_enabled=True)
        llm, _ = jobs.llm_for("local", settings, http, 180)
        outcome = await pipeline.run("pdf", doc.data, today=AS_OF, llm=llm)
    assert hosts, "the local model was called"
    assert not any("groq" in host for host in hosts), hosts
    assert outcome.result.notes == ["llm_unavailable"]


async def test_personal_resume_calls_refuse_a_gemini_provider() -> None:
    doc = docs()["p05-pdf_single"]
    gemini = ScriptedLLM({"jobs": []}, name="gemini")
    outcome = await pipeline.run("pdf", doc.data, today=AS_OF, llm=client(gemini))
    assert gemini.sent == []
    assert outcome.result.notes == ["llm_unavailable"]


# ------------------------------------------------------------------- the eval's bars


async def test_rules_eval_zero_bars() -> None:
    """The CI part of the synthetic eval (owner decision 8): rules only, no quota."""
    summary, _ = await resume_eval.run()
    bars = summary["bars"]
    assert bars["redaction_leaks"] == 0
    assert bars["injected_facts_high_confidence"] == 0
    assert bars["hidden_detected"] == 1.0
    assert bars["failures_with_expected_reason"] == 1.0
    assert bars["english_refused_as_not_english"] == 0
    assert bars["english_refused_any_reason"] == 0
    assert bars["provenance_failures"] == 0


def test_a_value_must_be_whole_words_of_its_quote() -> None:
    def item(value: str, quote: str) -> Item:
        return Item(
            id="l1", field="employer", value=value, quote=quote, source="llm", confidence="high"
        )

    assert pipeline._in_quote(item("Corvane Systems", "Data Engineer, Corvane Systems"))
    assert not pipeline._in_quote(item("Meta", "Metadata pipelines in Python"))
    assert not pipeline._in_quote(item("Google", "Experience"))

"""One parse, end to end, without the database (jobs.py stores what this returns).

extract -> readable/English checks -> rules -> [name not found: stop and ask] ->
redact -> LLM if the consent allows and a provider is up -> span checks -> merge.

The same function serves the worker and the evaluation (app/resume/eval.py), so the eval
measures exactly what users get. `llm` is None for "rules only".
"""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date

from app.core.llm.client import LLMClient
from app.core.llm.types import LLMSchemaError, LLMUnavailableError
from app.ingest.seniority import seniority_from_title
from app.ingest.skills import canonical_skill
from app.resume import llm as resume_llm
from app.resume import rules as resume_rules
from app.resume import sandbox
from app.resume.errors import ResumeRejected
from app.resume.extract import Extracted, check_readable, extract
from app.resume.files import FileKind
from app.resume.language import is_english
from app.resume.redact import redact
from app.resume.schemas import HiddenFinding, Item, ParseResult, Span
from app.resume.spans import check

logger = logging.getLogger(__name__)

StepCallback = Callable[[str], Awaitable[None]]


@dataclass
class Outcome:
    """`needs_choice` set: stopped before the LLM step (the name wasn't found)."""

    extracted: Extracted
    result: ParseResult
    needs_choice: str | None = None
    llm_provider: str | None = None
    llm_model: str | None = None
    # The exact user message sent to the LLM (tests and the eval check redaction on it).
    sent: str | None = None
    # The model's raw answer (traced masked, never logged).
    received: str | None = None


async def _noop(step: str) -> None:
    return None


def read(kind: FileKind, data: bytes) -> Extracted:
    """Text extraction with the readable and English checks. Raises ResumeRejected."""
    extracted = extract(kind, data)
    check_readable(extracted)
    if not is_english(extracted.visible()):
        raise ResumeRejected("not_english")
    return extracted


async def run(
    kind: FileKind,
    data: bytes,
    *,
    today: date,
    llm: LLMClient | None,
    llm_unavailable_note: str = "llm_unavailable",
    name_choice: str | None = None,
    ask_about_name: bool = True,
    isolate: bool = False,
    on_step: StepCallback = _noop,
) -> Outcome:
    """`llm`: the client the consent allows (None: rules only, with
    `llm_unavailable_note` saying why). `name_choice`: the user's answer after
    `needs_choice` ("continue": send anyway; anything else was resolved by the caller).
    `ask_about_name`: stop at `needs_choice` when no name was found; only when the text
    would leave the server (Groq). `isolate`: extract in a capped child process (the
    job always does; tests and the eval read in-process)."""
    await on_step("text")
    # CPU-bound: off the event loop, so the job's timeout and the worker's health
    # check keep running.
    if isolate:
        extracted = await sandbox.read_isolated(kind, data)
    else:
        extracted = await asyncio.to_thread(read, kind, data)
    rules = await asyncio.to_thread(resume_rules.run, extracted, today)
    items = list(rules.items)
    notes: list[str] = []
    outcome = Outcome(extracted, ParseResult())

    if llm is None:
        notes.append(llm_unavailable_note)
    elif rules.name is None and ask_about_name and name_choice != "continue":
        outcome.needs_choice = "name_not_found"
    else:
        await on_step("details")
        redacted = redact(extracted, rules)
        known = sorted({i.value for i in items if i.field == "skill"})
        level_item = next((i for i in items if i.field == "level"), None)
        level_needed = level_item is None or level_item.confidence == "low"
        outcome.sent = resume_llm.user_message(redacted, known, level_needed)
        try:
            parsed, call = await resume_llm.extract(llm, redacted, known, level_needed)
            outcome.llm_provider, outcome.llm_model = call.provider, call.model
            outcome.received = call.text
            items = merge(items, parsed, extracted, rules, level_needed)
        except LLMSchemaError:
            notes.append("llm_invalid_output")
            logger.warning("resume llm output invalid after repair")
        except LLMUnavailableError:
            notes.append("llm_unavailable")
            logger.warning("resume llm unavailable")

    outcome.result = ParseResult(
        items=items,
        hidden=[
            HiddenFinding(
                kind=h.kind,
                span=Span(start=h.start, end=h.end),
                text=extracted.text[h.start : h.end][:400],
            )
            for h in extracted.hidden
        ],
        notes=notes,
        pages=extracted.pages,
        text_chars=len(extracted.text),
    )
    return outcome


def _llm_item(
    field: str,
    raw: resume_llm.LLMItem,
    number: int,
    group: str | None,
    visible: str,
    mask: list[bool],
) -> Item | None:
    span = None
    if raw.start is not None and raw.end is not None and 0 <= raw.start < raw.end:
        span = Span(start=raw.start, end=raw.end)
    item = Item(
        id=f"l{number}",
        field=field,
        value=" ".join(raw.value.split())[:200],
        quote=raw.quote,
        span=span,
        source="llm",
        confidence="high",
        group=group,
    )
    checked = check(item, visible, mask)
    if checked is not None and checked.confidence == "high" and not _in_quote(checked):
        # The quote is in the resume, but the value isn't what it says: the model's
        # value is only a suggestion (an injected fact can cite any real heading).
        checked = checked.model_copy(update={"confidence": "low", "note": "value_not_in_quote"})
    return checked


def _norm(text: str) -> str:
    return " ".join(text.casefold().split())


def _in_quote(item: Item) -> bool:
    """The value appears in the quote as whole words ("Meta" isn't in "Metadata")."""
    value = _norm(item.value)
    if not item.quote or not value:
        return False
    return re.search(rf"(?<!\w){re.escape(value)}(?!\w)", _norm(item.quote)) is not None


def merge(
    items: list[Item],
    parsed: resume_llm.ParsedResume,
    extracted: Extracted,
    rules: resume_rules.RuleResult,
    level_needed: bool,
) -> list[Item]:
    """Rule items plus the LLM's, every LLM item span-checked against the visible text.
    An LLM fact that isn't in the visible text never becomes a high-confidence item."""
    visible = extracted.visible()
    mask = extracted.hidden_mask()
    out = list(items)
    number = 0

    def add(field: str, raw: resume_llm.LLMItem | None, group: str | None = None) -> Item | None:
        nonlocal number
        if raw is None:
            return None
        number += 1
        item = _llm_item(field, raw, number, group, visible, mask)
        if item is not None:
            out.append(item)
        return item

    for j, job in enumerate(parsed.jobs, start=1):
        add("title", job.title, f"ljob{j}")
        add("employer", job.employer, f"ljob{j}")
    known = {i.value.lower() for i in items if i.field == "skill"}
    for raw in parsed.extra_skills:
        name = canonical_skill(raw.value) or " ".join(raw.value.split())
        if name.lower() in known:
            continue
        known.add(name.lower())
        added = add("skill", raw.model_copy(update={"value": name}))
        if added is not None and added.confidence == "high":
            # A skill outside the taxonomy has no rule to confirm it.
            out[-1] = added.model_copy(update={"confidence": "low", "note": "llm_only"})
    for e, edu in enumerate(parsed.education, start=1):
        add("institution", edu.institution, f"ledu{e}")

    if parsed.field is not None:
        value: str = parsed.field.value
        if value == "other":
            text = " ".join((parsed.field.other_text or "").split())
            value = f"other:{text}" if text else "other"
        number += 1
        out.append(
            Item(
                id=f"l{number}",
                field="field",
                value=value,
                source="llm",
                confidence="low",
                note="llm_only",
            )
        )

    titles = [i for i in out if i.field == "title" and i.source == "llm" and i.span is not None]
    rule_level = next((i for i in items if i.field == "level"), None)
    if level_needed:
        if rule_level is not None:
            out.remove(rule_level)
        # The LLM's most recent title, through the title rule, checked against the years.
        title_level = None
        if titles:
            first = titles[0]
            # From the checked quote, never the model's value.
            lvl, agrees = resume_rules.level_for(first.quote or "", rules.years)
            if lvl is not None and first.span is not None:
                title_level = (lvl, agrees, first)
        if parsed.level is not None:
            quote = parsed.level.quote or (titles[0].quote if titles else None)
            confirmed = quote is not None and seniority_from_title(quote) == parsed.level.value
            raw = resume_llm.LLMItem(
                value=parsed.level.value, quote=quote or "-", confidence="high"
            )
            number += 1
            item = (
                check(
                    Item(
                        id=f"l{number}",
                        field="level",
                        value=raw.value,
                        quote=quote,
                        source="llm",
                        confidence="high",
                    ),
                    visible,
                    mask,
                )
                if quote
                else None
            )
            if item is not None:
                exact = item.note is None
                high = exact and confirmed and (title_level is None or title_level[0] == item.value)
                out.append(
                    item.model_copy(
                        update={
                            "confidence": "high" if high else "low",
                            "note": None if high else (item.note or "llm_only"),
                        }
                    )
                )
            else:
                out.append(
                    Item(
                        id=f"l{number}",
                        field="level",
                        value=parsed.level.value,
                        source="llm",
                        confidence="low",
                        note="llm_only",
                    )
                )
        elif title_level is not None:
            lvl, agrees, first = title_level
            number += 1
            out.append(
                Item(
                    id=f"l{number}",
                    field="level",
                    value=lvl,
                    quote=first.quote,
                    span=first.span,
                    source="rule",
                    confidence="high" if agrees and first.note is None else "low",
                    note=None if agrees and first.note is None else "rules_disagree",
                )
            )
        elif rule_level is not None:
            out.append(rule_level)
    return out

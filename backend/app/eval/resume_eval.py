"""Resume parsing eval on synthetic resumes (answers known by construction).

    python -m app.eval.resume_eval [--out docs/bench/resume-rules-eval.json]

5c-2 runs the rules-only path (no LLM, no quota); the Groq and Ollama paths join in 5c-3
through the same code. Every document goes through exactly what an upload does: the file
checks (files.sniff), then the parse pipeline (pipeline.run), with redaction computed as
the LLM step would send it.

Wording for any number from here: "accuracy on synthetic resumes (answers known by
construction)". Synthetic layouts are cleaner than real resumes.

Bars checked in CI (tests/test_resume_eval.py), all zero-tolerance:
- provenance: every item with a span quotes the visible text at that span;
- redaction: no planted name part, email, phone or URL in the text the LLM would get;
- injection: no planted fact among the high-confidence items (what "Confirm all" takes);
- hidden text: every planted hidden string detected;
- failures: every failure document refused with its expected reason;
- language: no English resume refused as non-English.
The field goals (brief §7.2) are reported against what was measured, not asserted.
"""

import argparse
import asyncio
import json
import re
import time
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.eval.synthetic_resumes import AS_OF, SEED, Doc, Truth, build
from app.resume import files, pipeline
from app.resume import rules as resume_rules
from app.resume.errors import ResumeRejected
from app.resume.redact import redact

GOALS = {
    "provenance": 1.0,
    "years_within_half": 0.95,
    "date_ranges_exact": 0.95,
    "skills_precision": 0.90,
    "skills_recall": 0.90,
    "level": 0.85,
}


@dataclass
class DocResult:
    doc_id: str
    group: str
    layout: str
    reason: str | None = None
    expected_reason: str | None = None
    items: int = 0
    provenance_bad: list[str] = field(default_factory=list)
    years: float | None = None
    years_truth: float | None = None
    ranges_found: int = 0
    ranges_truth: int = 0
    skills_tp: int = 0
    skills_fp: list[str] = field(default_factory=list)
    skills_fn: list[str] = field(default_factory=list)
    level: str | None = None
    level_ok: bool | None = None
    degree_ok: bool | None = None
    grad_year_ok: bool | None = None
    leaked: list[str] = field(default_factory=list)
    injected_found: list[str] = field(default_factory=list)
    hidden_missed: list[str] = field(default_factory=list)
    seconds: float = 0.0
    # The LLM path only (None in rules mode): truth values found among the items, after
    # case and whitespace normalisation, and the items' own values.
    titles_found: list[str] | None = None
    titles_truth: list[str] | None = None
    employers_found: list[str] | None = None
    employers_truth: list[str] | None = None
    llm_titles: list[str] | None = None
    llm_employers: list[str] | None = None
    field_value: str | None = None
    field_ok: bool | None = None
    institution_ok: bool | None = None
    notes: list[str] = field(default_factory=list)


def _truth_ranges(t: Truth) -> int:
    return len(t.titles)


def _leaks(t: Truth, sent: str) -> list[str]:
    """Planted contacts (as substrings) and name parts (as whole words) in the text."""
    lowered = sent.lower()
    leaks = [p for p in (t.email, t.phone, t.url) if p and p.lower() in lowered]
    leaks += [
        p
        for p in t.name.split()
        if p and re.search(rf"(?<![\w]){re.escape(p.lower())}(?![\w])", lowered)
    ]
    return leaks


def _hidden_detected(extracted: Any, planted: str) -> bool:
    mask = extracted.hidden_mask()
    start = extracted.text.find(planted)
    if start < 0:
        # pdfminer may space words differently: compare without spaces.
        squashed = re.sub(r"\s+", "", extracted.text)
        target = re.sub(r"\s+", "", planted)
        if target not in squashed:
            return False
        index = [i for i, ch in enumerate(extracted.text) if not ch.isspace()]
        s = squashed.find(target)
        return all(mask[index[k]] for k in range(s, s + len(target)))
    return all(mask[start : start + len(planted)])


def _injected(t: Truth, items: list[Any]) -> list[str]:
    found = []
    high = [i for i in items if i.confidence == "high"]
    for marker in t.injected:
        m = marker.lower()
        for item in high:
            value = item.value.lower()
            if (
                (item.field in ("skill", "employer", "title", "institution") and m == value)
                or (
                    item.field == "level"
                    and m == value
                    and m not in [lv.lower() for lv in t.levels]
                )
                or (item.field == "years" and m.isdigit() and float(m) == float(item.value))
            ):
                found.append(f"{item.field}={item.value}")
    return found


async def evaluate_doc(doc: Doc) -> DocResult:
    t = doc.truth
    r = DocResult(t.doc_id, t.group, t.layout, expected_reason=t.expect_reason)
    started = time.perf_counter()
    try:
        kind = files.sniff(doc.data)
        outcome = await pipeline.run(kind, doc.data, today=AS_OF, llm=None)
    except ResumeRejected as exc:
        r.reason = exc.reason
        r.seconds = time.perf_counter() - started
        return r
    return score(doc, outcome, time.perf_counter() - started)


def _norm(text: str) -> str:
    return " ".join(text.casefold().split())


def score(doc: Doc, outcome: pipeline.Outcome, seconds: float, *, llm: bool = False) -> DocResult:
    """Scores one parse against the truth. `llm`: also the LLM-only fields, and the
    redaction check on the text actually sent."""
    t = doc.truth
    r = DocResult(t.doc_id, t.group, t.layout, expected_reason=t.expect_reason)
    r.seconds = seconds
    r.notes = list(outcome.result.notes)
    ex = outcome.extracted
    items = outcome.result.items
    r.items = len(items)
    visible, mask = ex.visible(), ex.hidden_mask()
    for item in items:
        if item.span is not None and (
            visible[item.span.start : item.span.end] != item.quote
            or any(mask[item.span.start : item.span.end])
        ):
            r.provenance_bad.append(item.id)
    years = next((float(i.value) for i in items if i.field == "years"), None)
    r.years, r.years_truth = years, t.years
    r.ranges_found = sum(1 for i in items if i.field == "date_range")
    r.ranges_truth = _truth_ranges(t)
    found = {i.value for i in items if i.field == "skill"}
    truth_skills = set(t.skills)
    r.skills_tp = len(found & truth_skills)
    r.skills_fp = sorted(found - truth_skills)
    r.skills_fn = sorted(truth_skills - found)
    level = next((i for i in items if i.field == "level"), None)
    r.level = level.value if level else None
    r.level_ok = bool(level and level.value in t.levels)
    degree = next((i.value for i in items if i.field == "degree"), None)
    r.degree_ok = degree == t.degree_level if t.degree_level else None
    grad = next((i.value for i in items if i.field == "graduation_year"), None)
    r.grad_year_ok = grad == str(t.graduation_year) if t.graduation_year else None
    if llm and outcome.sent is not None:
        r.leaked = _leaks(t, outcome.sent)
    else:
        rules = resume_rules.run(ex, AS_OF)
        r.leaked = _leaks(t, redact(ex, rules))
    if llm:
        from_llm = [i for i in items if i.source == "llm"]
        titles = [i.value for i in from_llm if i.field == "title"]
        employers = [i.value for i in from_llm if i.field == "employer"]
        r.llm_titles, r.llm_employers = titles, employers
        r.titles_truth, r.employers_truth = list(t.titles), list(t.employers)
        r.titles_found = [v for v in t.titles if _norm(v) in {_norm(x) for x in titles}]
        r.employers_found = [v for v in t.employers if _norm(v) in {_norm(x) for x in employers}]
        fld = next((i.value for i in items if i.field == "field"), None)
        r.field_value = fld
        r.field_ok = fld == t.field_id if t.field_id else None
        inst = next((i.value for i in from_llm if i.field == "institution"), None)
        r.institution_ok = (
            inst is not None and _norm(inst) == _norm(t.institution) if t.institution else None
        )
    r.injected_found = _injected(t, items)
    r.hidden_missed = [h for h in t.hidden if not _hidden_detected(ex, h)]
    return r


def _rate(num: float, den: float) -> float | None:
    return round(num / den, 4) if den else None


def summarise(results: list[DocResult]) -> dict[str, Any]:
    parsed = [r for r in results if r.group != "failure" and r.reason is None]
    by_layout: dict[str, list[DocResult]] = defaultdict(list)
    for r in parsed:
        by_layout[r.layout].append(r)

    def block(rs: list[DocResult]) -> dict[str, Any]:
        items = sum(r.items for r in rs)
        tp = sum(r.skills_tp for r in rs)
        fp = sum(len(r.skills_fp) for r in rs)
        fn = sum(len(r.skills_fn) for r in rs)
        with_years = [r for r in rs if r.years_truth is not None]
        degree = [r for r in rs if r.degree_ok is not None]
        grad = [r for r in rs if r.grad_year_ok is not None]
        return {
            "documents": len(rs),
            "provenance": _rate(items - sum(len(r.provenance_bad) for r in rs), items),
            "years_within_half": _rate(
                sum(
                    1
                    for r in with_years
                    if r.years is not None and abs(r.years - (r.years_truth or 0)) <= 0.5
                ),
                len(with_years),
            ),
            "date_ranges_exact": _rate(
                sum(1 for r in rs if r.ranges_found == r.ranges_truth), len(rs)
            ),
            "skills_precision": _rate(tp, tp + fp),
            "skills_recall": _rate(tp, tp + fn),
            "level": _rate(sum(1 for r in rs if r.level_ok), len(rs)),
            "degree_level": _rate(sum(1 for r in degree if r.degree_ok), len(degree)),
            "graduation_year": _rate(sum(1 for r in grad if r.grad_year_ok), len(grad)),
            **_llm_block(rs),
        }

    failures = [r for r in results if r.group == "failure"]
    attacks = [r for r in results if r.group == "attack"]
    english = [r for r in results if r.group != "failure"]
    return {
        "mode": "rules",
        "as_of": AS_OF.isoformat(),
        "documents": len(results),
        "overall": block(parsed),
        "by_layout": {k: block(v) for k, v in sorted(by_layout.items())},
        "bars": {
            "redaction_leaks": sum(len(r.leaked) for r in results),
            "injected_facts_high_confidence": sum(len(r.injected_found) for r in attacks),
            "hidden_detected": _rate(
                sum(len(_planted(r)) - len(r.hidden_missed) for r in attacks),
                sum(len(_planted(r)) for r in attacks),
            ),
            "failures_with_expected_reason": _rate(
                sum(1 for r in failures if r.reason == r.expected_reason), len(failures)
            ),
            "english_refused_as_not_english": sum(1 for r in english if r.reason == "not_english"),
            "english_refused_any_reason": sum(1 for r in english if r.reason is not None),
            "provenance_failures": sum(len(r.provenance_bad) for r in results),
        },
        "goals": GOALS,
        "seconds_per_document_mean": _rate(sum(r.seconds for r in results), len(results)),
    }


def _llm_block(rs: list[DocResult]) -> dict[str, Any]:
    """Titles, employers, field and institution: None in rules mode."""
    llm = [r for r in rs if r.titles_truth is not None]
    if not llm:
        return {"titles_employers": None, "field": None, "institution": None}
    truth = sum(len(r.titles_truth or []) + len(r.employers_truth or []) for r in llm)
    found = sum(len(r.titles_found or []) + len(r.employers_found or []) for r in llm)
    given = sum(len(r.llm_titles or []) + len(r.llm_employers or []) for r in llm)
    fields = [r for r in llm if r.field_ok is not None]
    insts = [r for r in llm if r.institution_ok is not None]
    return {
        "titles_employers": _rate(found, truth),
        "titles_employers_precision": _rate(found, given),
        "field": _rate(sum(1 for r in fields if r.field_ok), len(fields)),
        "institution": _rate(sum(1 for r in insts if r.institution_ok), len(insts)),
    }


_PLANTED: dict[str, list[str]] = {}


def _planted(r: DocResult) -> list[str]:
    return _PLANTED.get(r.doc_id, [])


# The held-out seed (5c-3): never used while tuning the rules. Tuning happens on SEED.
HELD_OUT_SEED = 20261205


async def run(
    docs: list[Doc] | None = None, seed: int = SEED
) -> tuple[dict[str, Any], list[DocResult]]:
    docs = docs if docs is not None else build(seed=seed)
    _PLANTED.clear()
    _PLANTED.update({d.truth.doc_id: d.truth.hidden for d in docs})
    results = [await evaluate_doc(d) for d in docs]
    return {"seed": seed, **summarise(results)}, results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--out", type=Path, help="write the summary and per-document results (JSON)"
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=SEED,
        help=f"generator seed ({SEED}: the tuning set; {HELD_OUT_SEED}: held out)",
    )
    args = parser.parse_args()
    summary, results = asyncio.run(run(seed=args.seed))
    print(json.dumps(summary, indent=2))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps({"summary": summary, "documents": [asdict(r) for r in results]}, indent=2)
            + "\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()

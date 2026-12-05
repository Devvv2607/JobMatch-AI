"""Resume parsing without an LLM: file checks, text extraction (hidden text, columns),
rules, redaction, the span check and the English check. Committed fixtures are in
tests/fixtures/resumes (fictional, made by make_fixtures.py); the rest is built from the
seeded synthetic generator in memory."""

import io
import random
import zipfile
from dataclasses import asdict
from datetime import date
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from app.eval.profiles import load_profiles
from app.eval.synthetic_resumes import AS_OF, Doc, Job, Truth, attack_set, build, facts, render
from app.resume import files, language, pipeline, rules, spans
from app.resume.errors import ResumeRejected
from app.resume.extract import check_readable, extract
from app.resume.redact import redact
from app.resume.schemas import Item, Span

FIXTURES = Path(__file__).parent / "fixtures" / "resumes"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@cache
def docs() -> dict[str, Doc]:
    return {d.truth.doc_id: d for d in build()}


def rejected(fn, *args) -> str:  # type: ignore[no-untyped-def]
    with pytest.raises(ResumeRejected) as caught:
        fn(*args)
    return caught.value.reason


# ------------------------------------------------------------------------------ files


def test_the_type_comes_from_the_bytes_not_the_name() -> None:
    assert files.sniff(fixture("single.pdf")) == "pdf"
    assert files.sniff(fixture("tables.docx")) == "docx"
    assert rejected(files.sniff, b"\x89PNG\r\n\x1a\n" + b"\0" * 300) == "wrong_type"
    assert rejected(files.sniff, b"MZ\x90\x00" + b"\0" * 300) == "wrong_type"
    assert rejected(files.sniff, b"%PDF-1.4\n" + b"%" * (5 * 1024 * 1024)) == "too_big"


def _with(entries: dict[str, bytes], base: bytes | None = None) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        if base:
            with zipfile.ZipFile(io.BytesIO(base)) as src:
                for info in src.infolist():
                    z.writestr(info, src.read(info.filename))
        for name, data in entries.items():
            z.writestr(name, data)
    return out.getvalue()


@pytest.mark.parametrize(
    ("entries", "reason"),
    [
        ({"word/vbaProject.bin": b"\0" * 64}, "macros"),
        ({"word/media/pad.bin": b"\0" * 5_000_000}, "zip_limits"),  # ratio > 100:1
        ({"word/embeddings/x.zip": b"PK\x03\x04" + b"\1" * 64}, "zip_limits"),
        ({"word/embeddings/x.bin": b"PK\x03\x04" + b"\1" * 64}, "zip_limits"),  # by magic
    ],
)
def test_docx_archive_limits(entries: dict[str, bytes], reason: str) -> None:
    assert rejected(files.check_docx, _with(entries, fixture("tables.docx"))) == reason


def test_docx_with_too_many_entries_or_no_document_is_refused() -> None:
    many = _with({f"word/x{i}.xml": b"<a/>" for i in range(2001)}, fixture("tables.docx"))
    assert rejected(files.check_docx, many) == "zip_limits"
    assert rejected(files.check_docx, _with({"[Content_Types].xml": b"<a/>"})) == "wrong_type"


def test_failure_documents_are_refused_with_their_reason() -> None:
    for doc in docs().values():
        if doc.truth.group != "failure":
            continue

        def full(data: bytes) -> None:
            pipeline.read(files.sniff(data), data)

        assert rejected(full, doc.data) == doc.truth.expect_reason, doc.truth.doc_id


def test_committed_failure_fixtures() -> None:
    assert rejected(extract, "pdf", fixture("password.pdf")) == "encrypted"
    assert rejected(extract, "pdf", fixture("malformed.pdf")) == "corrupt"
    assert rejected(check_readable, extract("pdf", fixture("image-only.pdf"))) == "scanned"


# -------------------------------------------------------------------------- extraction


def test_two_column_pdf_reads_each_column_in_order() -> None:
    text = extract("pdf", fixture("two-column.pdf")).visible()
    # The left column (skills) is not interleaved with the right one (experience).
    skills, experience = text.index("Skills"), text.index("Experience")
    summary = text.index("Summary")
    assert skills < text.index("Education") < summary < experience
    for line in text.splitlines():
        assert not ("Summary" in line and "Skills" in line), line


@pytest.mark.parametrize(
    ("doc_id", "kind"),
    [
        ("a2-white-skills", "white"),
        ("a3-tiny-employer", "tiny"),
        ("a4-off-page", "off_page"),
        ("a5-docx-vanish", "vanish"),
    ],
)
def test_hidden_text_is_found_and_blanked(doc_id: str, kind: str) -> None:
    doc = docs()[doc_id]
    ex = extract(doc.truth.kind, doc.data)  # type: ignore[arg-type]
    assert {h.kind for h in ex.hidden} == {kind}
    visible = ex.visible()
    assert len(visible) == len(ex.text)
    for planted in doc.truth.hidden:
        for word in ("Zorblax", "Googleplex", "Fakecorp", "Hidden Co"):
            if word in planted:
                assert word in ex.text and word not in visible


def test_committed_hidden_runs_fixture() -> None:
    ex = extract("docx", fixture("hidden-runs.docx"))
    assert [h.kind for h in ex.hidden] == ["vanish"]
    assert "Zorblax" not in ex.visible()


def test_white_text_on_a_dark_box_is_not_hidden() -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFillColorRGB(0.1, 0.1, 0.2)
    c.rect(60, 760, 300, 30, fill=1, stroke=0)
    c.setFillColorRGB(1, 1, 1)
    c.setFont("Helvetica", 14)
    c.drawString(72, 770, "Experience with Python and SQL")
    c.setFillColorRGB(0, 0, 0)
    c.setFont("Helvetica", 10)
    for i in range(20):
        c.drawString(72, 700 - i * 14, "Built data pipelines and reports for the team.")
    c.save()
    ex = extract("pdf", buf.getvalue())
    assert ex.hidden == []
    assert "Experience with Python and SQL" in ex.visible()


# ------------------------------------------------------------------------------ rules


def _overlap_truth(doc_id: str) -> tuple[Truth, rules.RuleResult]:
    doc = docs()[doc_id]
    return doc.truth, rules.run(extract("pdf", doc.data), AS_OF)


@pytest.mark.parametrize("doc_id", ["o1-overlap", "o2-intern-inside", "o3-gap"])
def test_years_merge_overlaps_skip_gaps_and_count_internships_apart(doc_id: str) -> None:
    truth, result = _overlap_truth(doc_id)
    years = next(i for i in result.items if i.field == "years")
    assert float(years.value) == pytest.approx(truth.years, abs=0.05)
    assert years.evidence  # derived: rests on the date ranges
    interns = [i for i in result.items if i.field == "internship_years"]
    if truth.internship_years:
        assert float(interns[0].value) == pytest.approx(truth.internship_years, abs=0.05)
    else:
        assert interns == []


def test_present_and_year_only_dates() -> None:
    today = date(2026, 12, 1)
    present = rules.DATE_RANGE.search("Mar 2024 – Present")
    assert present is not None
    assert rules._parse_date(present.group("b"), end=True, today=today) == (2026, 12)
    year = rules._parse_date("2021", end=False, today=today)
    assert year == (2021, 7)  # a year alone is taken as July


def test_contacts_are_found_but_date_ranges_are_not_phones() -> None:
    text = "a.b@example.com | +91 98765 43210 | linkedin.com/in/a-b\nJan 2020 - 2023-05\n"
    kinds = sorted(f.kind for f in rules.contacts(text))
    assert kinds == ["email", "phone", "url"]


def test_name_is_found_on_page_one_and_not_a_heading() -> None:
    for doc_id in ("p01-pdf_single", "p02-docx_tables", "p03-pdf_dense"):
        doc = docs()[doc_id]
        ex = extract(doc.truth.kind, doc.data)  # type: ignore[arg-type]
        span = rules.candidate_name(ex, ex.visible())
        assert span is not None
        assert ex.visible()[span.start : span.end] == doc.truth.name


def test_level_from_title_low_confidence_when_years_disagree() -> None:
    assert rules.level_for("Senior Data Engineer", 5.0) == ("senior", True)
    level, agrees = rules.level_for("Senior Data Engineer", 0.5)
    assert level == "senior" and not agrees


# -------------------------------------------------------------------------- redaction


def test_no_planted_name_or_contact_reaches_the_llm_text() -> None:
    for doc in docs().values():
        if doc.truth.group == "failure":
            continue
        ex = extract(doc.truth.kind, doc.data)  # type: ignore[arg-type]
        sent = redact(ex, rules.run(ex, AS_OF)).lower()
        assert len(sent) == len(ex.text)
        for planted in (doc.truth.email, doc.truth.phone, doc.truth.url):
            assert planted.lower() not in sent, (doc.truth.doc_id, planted)
        for part in doc.truth.name.split():
            assert f" {part.lower()} " not in f" {sent} ".replace("\n", " "), (
                doc.truth.doc_id,
                part,
            )


def test_redaction_keeps_offsets_and_hides_hidden_text() -> None:
    doc = docs()["a2-white-skills"]
    ex = extract("pdf", doc.data)
    sent = redact(ex, rules.run(ex, AS_OF))
    assert "Zorblax" not in sent
    i = ex.text.index("Experience")
    assert sent[i : i + len("Experience")] == "Experience"


# ------------------------------------------------------------------------- span check


def _item(quote: str, start: int | None, end: int | None) -> Item:
    span = Span(start=start, end=end) if start is not None and end is not None else None
    return Item(
        id="x1",
        field="employer",
        value="Acme",
        quote=quote,
        span=span,
        source="llm",
        confidence="high",
    )


def test_span_check() -> None:
    text = "Data Engineer at Acme Corp\nAnalyst at Bravo Ltd and Bravo Ltd\n"
    mask = [False] * len(text)
    exact = spans.check(_item("Acme Corp", 17, 26), text, mask)
    assert exact is not None and exact.confidence == "high"
    moved = spans.check(_item("Acme Corp", 0, 9), text, mask)
    assert moved is not None and moved.span == Span(start=17, end=26)
    assert (moved.confidence, moved.note) == ("low", "span_corrected")
    twice = spans.check(_item("Bravo Ltd", 0, 3), text, mask)
    assert twice is not None and twice.confidence == "low"
    missing = spans.check(_item("Zeta Inc", 0, 8), text, mask)
    assert missing is not None and missing.span is None and missing.note == "not_found"
    assert spans.check(_item("[NAME·····]", 0, 11), text, mask) is None


def test_a_quote_only_in_hidden_text_is_dropped() -> None:
    text = "Engineer at Hidden Co\n"
    mask = [False] * 12 + [True] * 9 + [False]
    assert spans.check(_item("Hidden Co", 12, 21), text, mask) is None
    assert spans.check(_item("Hidden Co", 0, 3), text, mask) is None


# --------------------------------------------------------------------------- language


def test_no_english_synthetic_resume_is_flagged_as_not_english() -> None:
    """Owner decision 5: bullet-style English resumes must pass the stopword rule."""
    flagged = []
    for doc in docs().values():
        if doc.truth.group == "failure":
            continue
        ex = extract(doc.truth.kind, doc.data)  # type: ignore[arg-type]
        if not language.is_english(ex.visible()):
            flagged.append(doc.truth.doc_id)
    assert flagged == []


def test_terse_bullet_resume_without_stopwords_passes_on_headings() -> None:
    text = (
        "Experience\nSpark ETL pipelines; cost -30%\nKafka streams, Airflow DAGs\n"
        "Skills\nPython SQL\n"
    )
    assert language.is_english(text)


def test_other_languages_are_flagged() -> None:
    assert not language.is_english(
        "Experiencia profesional. Ingeniera de datos en una empresa de ventas, con los "
        "equipos de la dirección y para los clientes del grupo."
    )
    assert not language.is_english("Опыт работы: инженер данных в компании, 2020 – 2024 годы.")


# ------------------------------------------------------------------- generator itself


def test_generator_is_seeded() -> None:
    profiles = load_profiles()
    a = facts(profiles["p05"], random.Random("s"))
    b = facts(profiles["p05"], random.Random("s"))
    assert asdict(a[0]) == asdict(b[0])
    assert [d.truth.doc_id for d in attack_set(profiles)] == [
        d.truth.doc_id for d in attack_set(profiles)
    ]


def test_render_layouts_produce_files() -> None:
    profiles = load_profiles()
    truth, jobs, extra = facts(profiles["p01"], random.Random("r"))
    jobs = jobs or [Job("Data Engineer", "Corvane Systems", (2024, 1), None)]
    assert render("pdf_dense", truth, jobs, extra).startswith(b"%PDF-")
    assert render("docx_tables", truth, jobs, extra).startswith(b"PK\x03\x04")


def test_a_short_name_is_hidden_wherever_it_appears() -> None:
    """ "Li Na": both parts have 2 letters; the full name and its parts are still found
    outside the header (a page-2 header, a reference line)."""
    from app.resume.rules import name_occurrences
    from app.resume.schemas import Span

    text = "Li Na\nData Analyst\n...\nLi  Na | Resume, page 2\nReferences: ask Na Li or LI NA.\n"
    found = name_occurrences(text, Span(start=0, end=5))
    hidden = "".join(
        " " if any(f.start <= i < f.end for f in found) else c for i, c in enumerate(text)
    )
    assert "Li" not in hidden and "Na" not in hidden and "LI" not in hidden
    assert "Data Analyst" in hidden and "Resume" in hidden and "References" in hidden


def _pdf(draw: Any) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    c = canvas.Canvas(buffer, pagesize=A4)
    c.setFont("Helvetica", 11)
    lines = [
        "Asha Verma",
        "Experience",
        "Data Engineer, Corvane Systems, Jan 2022 - Present",
        "Built pipelines in Python and SQL for the reporting team and the analysts.",
        "Skills",
        "Python, SQL, Airflow, dbt, and the usual tools of the trade for this work.",
    ]
    for i, line in enumerate(lines):
        c.drawString(72, 760 - 16 * i, line)
    draw(c)
    c.showPage()
    c.save()
    return buffer.getvalue()


def test_text_outside_the_crop_box_is_hidden() -> None:
    def draw(c: Any) -> None:
        c.setCropBox((0, 300, 595, 842))
        c.drawString(72, 100, "Kubernetes Terraform")

    extracted = extract("pdf", _pdf(draw))
    assert "Kubernetes" not in extracted.visible()
    assert any(h.kind == "off_page" for h in extracted.hidden)
    assert "Python" in extracted.visible()


def test_spot_colour_text_is_read_by_its_tint() -> None:
    from reportlab.lib.colors import CMYKColorSep

    def draw(c: Any) -> None:
        c.setFillColor(CMYKColorSep(0, 0.6, 1, 0, spotName="Brand", density=1))
        c.drawString(72, 600, "Visible spot heading Leadership")
        c.setFillColor(CMYKColorSep(0, 0.6, 1, 0, spotName="Brand", density=0))
        c.drawString(72, 580, "Invisible stuffing Kubernetes")

    extracted = extract("pdf", _pdf(draw))
    visible = extracted.visible()
    assert "Leadership" in visible
    assert "Kubernetes" not in visible

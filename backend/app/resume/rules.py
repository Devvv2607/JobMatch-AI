"""Deterministic extraction (docs/briefs/phase-5c.md §1.3). Every rule records the span
it matched in the canonical text. Rules read only the visible text (hidden text is
blanked with spaces of the same length, so offsets agree).

- Contacts (email, phone, URLs) and the candidate's name: found only to redact them
  before any LLM call (redact.py). Never stored as profile fields.
- Sections, date ranges, total years (overlaps counted once; internships separately),
  taxonomy skills, degrees with graduation year, and a suggested level from the most
  recent title checked against the years.
"""

import re
from dataclasses import dataclass, field
from datetime import date

from app.ingest.seniority import seniority_from_title
from app.ingest.skills import taxonomy
from app.resume.extract import Extracted, Line
from app.resume.schemas import Item, Span
from app.retrieval.scoring import EXPECTED_YEARS

# ----------------------------------------------------------------------------- contacts

EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
URL = re.compile(
    r"(?:https?://|www\.)[^\s<>\"']+"
    r"|\b(?:linkedin\.com|github\.com|gitlab\.com|behance\.net|medium\.com|kaggle\.com)/[^\s<>\"']*",
    re.I,
)
# 8-15 digits with the usual separators, optionally with a country code.
PHONE = re.compile(
    r"(?<![\w/.])(?:\+\d{1,3}[\s.\-]?)?(?:\(?\d{2,5}\)?[\s.\-]?){2,5}\d{2,5}(?![\w/])"
)


@dataclass(frozen=True)
class Found:
    kind: str
    start: int
    end: int


def contacts(text: str) -> list[Found]:
    found = [Found("email", m.start(), m.end()) for m in EMAIL.finditer(text)]
    found += [Found("url", m.start(), m.end()) for m in URL.finditer(text)]
    for m in PHONE.finditer(text):
        digits = sum(ch.isdigit() for ch in m.group())
        span = text[m.start() : m.end()]
        # A date range ("2019 - 2021", "03/2020 - 08/2023") is not a phone number.
        if (
            8 <= digits <= 15
            and not DATE_RANGE.search(span)
            and not YEAR_ONLY_LINE.fullmatch(span.strip())
        ):
            found.append(Found("phone", m.start(), m.end()))
    return _merge(found)


def _merge(found: list[Found]) -> list[Found]:
    out: list[Found] = []
    for f in sorted(found, key=lambda f: (f.start, -f.end)):
        if out and f.start < out[-1].end:
            if f.end > out[-1].end:
                out[-1] = Found(out[-1].kind, out[-1].start, f.end)
            continue
        out.append(f)
    return out


# ------------------------------------------------------------------------------- name

_NAME_WORD = re.compile(r"[A-Z][a-zA-Z'\-]*\.?|[A-Z]\.")
# Words that make a heading line a tagline or a title, not a name.
_NOT_NAME = {
    "resume",
    "curriculum",
    "vitae",
    "cv",
    "profile",
    "summary",
    "engineer",
    "developer",
    "scientist",
    "analyst",
    "manager",
    "senior",
    "junior",
    "lead",
    "data",
    "software",
    "intern",
    "student",
    "consultant",
    "architect",
    "designer",
    "contact",
    "experience",
    "education",
    "skills",
    "objective",
    "machine",
    "learning",
    "product",
    "backend",
    "frontend",
    "full",
    "stack",
    "and",
    "of",
    "the",
    "at",
    "for",
    "with",
    "in",
}


def candidate_name(extracted: Extracted, text: str) -> Span | None:
    """The candidate's name: 2-4 capitalised words with no digits on one of the first
    lines of page 1 (before the first section heading), preferring a DOCX Title/heading
    style or the largest font. None if nothing looks like a name."""
    candidates: list[tuple[float, int, Line]] = []
    for index, line in enumerate(extracted.lines[:8]):
        if line.page != 1:
            break
        raw = text[line.start : line.end]
        stripped = raw.strip()
        if not stripped or heading_kind(stripped):
            if candidates or heading_kind(stripped):
                break
            continue
        # A name line may carry contacts after a separator ("Asha Verma | asha@...").
        head = re.split(r"\s*[|•·,]\s*|\s{3,}", stripped)[0]
        words = head.split()
        if not 2 <= len(words) <= 4 or any(ch.isdigit() for ch in head) or "@" in head:
            continue
        if not all(_NAME_WORD.fullmatch(w) for w in words):
            continue
        if any(w.lower().strip(".") in _NOT_NAME for w in words):
            continue
        styled = 2.0 if (line.style or "").lower().startswith(("title", "heading")) else 0.0
        candidates.append((styled + line.size / 100, -index, line))
    if not candidates:
        return None
    line = max(candidates)[2]
    raw = text[line.start : line.end]
    head = re.split(r"\s*[|•·,]\s*|\s{3,}", raw.strip())[0]
    offset = line.start + raw.index(head)
    return Span(start=offset, end=offset + len(head))


def name_occurrences(text: str, name: Span) -> list[Found]:
    """Every place the full name, or a part of it, appears as a whole word. Parts of 3+
    letters are searched alone; 2-letter parts too when the name has no longer part
    ("Li Na"), since otherwise only the full name would be."""
    words = [p.strip(".") for p in text[name.start : name.end].split()]
    words = [w for w in words if w]
    longest = max((len(w) for w in words), default=0)
    parts = {w for w in words if len(w) >= 3 or (longest < 3 and len(w) >= 2)}
    found = [Found("name", name.start, name.end)]
    if words:
        full = r"\s+".join(re.escape(w) for w in words)
        for m in re.finditer(rf"(?<![\w]){full}(?![\w])", text, re.I):
            found.append(Found("name", m.start(), m.end()))
    for part in parts:
        for m in re.finditer(rf"(?<![\w]){re.escape(part)}(?![\w])", text, re.I):
            found.append(Found("name", m.start(), m.end()))
    return _merge(found)


# --------------------------------------------------------------------------- sections

SECTION_HEADINGS: dict[str, tuple[str, ...]] = {
    "experience": (
        "experience",
        "work experience",
        "professional experience",
        "employment",
        "employment history",
        "work history",
        "career history",
        "relevant experience",
        "industry experience",
        "internships",
        "internship",
        "experience & internships",
    ),
    "education": (
        "education",
        "academic background",
        "academics",
        "qualifications",
        "education & certifications",
    ),
    "skills": (
        "skills",
        "technical skills",
        "core skills",
        "key skills",
        "skills & tools",
        "technologies",
        "tech stack",
        "competencies",
        "tools",
        "tools & technologies",
    ),
    "projects": (
        "projects",
        "personal projects",
        "selected projects",
        "key projects",
        "academic projects",
    ),
    "summary": ("summary", "profile", "professional summary", "about me", "objective", "about"),
    "certifications": ("certifications", "certificates", "licenses", "courses"),
    "other": (
        "awards",
        "publications",
        "languages",
        "interests",
        "volunteering",
        "achievements",
        "activities",
        "contact",
        "links",
    ),
}
_HEADING_INDEX = {h: kind for kind, hs in SECTION_HEADINGS.items() for h in hs}


def heading_kind(line_text: str) -> str | None:
    key = re.sub(r"[:\s]+$", "", line_text.strip()).lower()
    key = re.sub(r"\s+", " ", key.replace(" and ", " & "))
    return _HEADING_INDEX.get(key)


@dataclass(frozen=True)
class Section:
    kind: str
    start: int  # end of the heading line
    end: int


def sections(extracted: Extracted, text: str) -> list[Section]:
    marks = [
        (kind, line.start, line.end)
        for line in extracted.lines
        if (kind := heading_kind(text[line.start : line.end]))
    ]
    out = []
    for i, (kind, _start, end) in enumerate(marks):
        stop = marks[i + 1][1] if i + 1 < len(marks) else len(text)
        out.append(Section(kind, end, stop))
    return out


def section_at(found: list[Section], offset: int) -> str | None:
    for s in found:
        if s.start <= offset < s.end:
            return s.kind
    return None


# ------------------------------------------------------------------------------ dates

_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
)
_YEAR = r"(?:19[5-9]\d|20[0-4]\d)"
_DATE = rf"(?:{_MONTH}\s*,?\s*'?{_YEAR}|(?:0?[1-9]|1[0-2])\s*[/.\-]\s*{_YEAR}|{_YEAR})"
_NOW = r"(?:present|current|now|today|ongoing|till date|to date)"
DATE_RANGE = re.compile(
    rf"(?P<a>{_DATE})\s*(?:[-–—~]|to|until|till)\s*(?P<b>{_DATE}|{_NOW})(?![\d])",
    re.I,
)
YEAR_ONLY_LINE = re.compile(rf"{_YEAR}\s*[-–—]\s*{_YEAR}")


def _parse_date(value: str, *, end: bool, today: date) -> tuple[int, int] | None:
    """(year, month). A year alone is taken as mid-year (July), for start and end alike,
    so "2019-2021" is two years."""
    v = value.strip().lower().rstrip(".")
    if re.fullmatch(_NOW, v):
        return (today.year, today.month)
    if m := re.match(rf"({_MONTH})\s*,?\s*'?({_YEAR})", v):
        return (int(m.group(2)), _MONTHS[m.group(1).rstrip(".")[:3]])
    if m := re.match(rf"(\d{{1,2}})\s*[/.\-]\s*({_YEAR})", v):
        return (int(m.group(2)), int(m.group(1)))
    if m := re.fullmatch(_YEAR, v):
        return (int(m.group()), 7)
    return None


@dataclass(frozen=True)
class DateRange:
    start: int
    end: int
    begin: tuple[int, int]
    finish: tuple[int, int]
    internship: bool = False

    @property
    def months(self) -> int:
        return max(0, (self.finish[0] * 12 + self.finish[1]) - (self.begin[0] * 12 + self.begin[1]))


_INTERN = re.compile(r"\b(?:intern|internship|trainee|apprentice(?:ship)?)\b", re.I)
_EDUCATION_WORDS = re.compile(
    r"\b(?:university|college|institute|school|academy|iit|nit|bits|b\.?\s?tech|m\.?\s?tech|"
    r"bachelor|master|degree|b\.?sc|m\.?sc|mba|ph\.?d|diploma|cgpa|gpa)\b",
    re.I,
)


def _line_bounds(text: str, offset: int) -> tuple[int, int]:
    start = text.rfind("\n", 0, offset) + 1
    end = text.find("\n", offset)
    return start, len(text) if end < 0 else end


def _context(text: str, start: int, end: int, lines: int = 1) -> str:
    """The match's line plus `lines` lines before and after."""
    a, b = _line_bounds(text, start)
    for _ in range(lines):
        if a > 0:
            a = _line_bounds(text, a - 1)[0]
        if b < len(text):
            b = _line_bounds(text, b + 1)[1]
    return text[a:b]


def entry_text(text: str, start: int, end: int) -> str:
    """A job entry's header: the date's own line, plus the line before when the date's
    line has no job-title word (title and dates on separate lines)."""
    a, b = _line_bounds(text, start)
    own = text[a:start] + " " + text[end:b]
    if _TITLE_WORDS.search(own) or a == 0:
        return own
    pa, pb = _line_bounds(text, a - 1)
    return text[pa:pb] + "\n" + own


def date_ranges(text: str, today: date) -> list[DateRange]:
    out: list[DateRange] = []
    for m in DATE_RANGE.finditer(text):
        a = _parse_date(m.group("a"), end=False, today=today)
        b = _parse_date(m.group("b"), end=True, today=today)
        if a is None or b is None or b < a:
            continue
        entry = entry_text(text, m.start(), m.end())
        out.append(DateRange(m.start(), m.end(), a, b, internship=bool(_INTERN.search(entry))))
    return out


def merged_months(ranges: list[DateRange]) -> int:
    """Total months covered, overlapping periods counted once."""
    spans = sorted((r.begin[0] * 12 + r.begin[1], r.finish[0] * 12 + r.finish[1]) for r in ranges)
    total, cur_a, cur_b = 0, None, None
    for a, b in spans:
        if cur_b is None or a > cur_b:
            if cur_b is not None and cur_a is not None:
                total += cur_b - cur_a
            cur_a, cur_b = a, b
        else:
            cur_b = max(cur_b, b)
    if cur_a is not None and cur_b is not None:
        total += cur_b - cur_a
    return total


def experience_ranges(text: str, found: list[Section], today: date) -> list[DateRange]:
    """Date ranges of jobs: those in an experience section; with no experience heading,
    every range that isn't in an education/projects section or next to education words."""
    ranges = date_ranges(text, today)
    if any(s.kind == "experience" for s in found):
        return [r for r in ranges if section_at(found, r.start) == "experience"]
    return [
        r
        for r in ranges
        if section_at(found, r.start) not in ("education", "projects", "certifications")
        and not _EDUCATION_WORDS.search(_context(text, r.start, r.end, lines=0))
    ]


# ----------------------------------------------------------------------------- skills


def skill_items(text: str) -> list[tuple[str, int, int]]:
    """(canonical skill, start, end) of each taxonomy skill's first mention."""
    out = []
    for skill in taxonomy():
        if m := skill.pattern.search(text):
            out.append((skill.name, m.start(), m.end()))
    return sorted(out, key=lambda t: t[1])


# ----------------------------------------------------------------------------- degree

DEGREE = re.compile(
    r"\b(?:B\.?\s?Tech|M\.?\s?Tech|B\.\s?E\.|M\.\s?E\.|B\.?\s?Sc|M\.?\s?Sc|B\.\s?S\.|M\.\s?S\.|"
    r"B\.\s?A\.|M\.\s?A\.|MBA|PGDM|Ph\.?\s?D|MCA|BCA|B\.?\s?Com|M\.?\s?Com|"
    r"Bachelor(?:'s)?(?: of [A-Z][\w&]*(?: (?:of |in |and |& )?[A-Z][\w&]*)*| degree)?|"
    r"Master(?:'s)?(?: of [A-Z][\w&]*(?: (?:of |in |and |& )?[A-Z][\w&]*)*| degree)?|"
    r"Doctor of Philosophy|Diploma(?: in [A-Z][\w&]*(?: [A-Z][\w&]*)*)?)(?![\w])"
)


def degree_level(value: str) -> str:
    v = value.lower().replace(" ", "").replace(".", "")
    if v.startswith(("phd", "doctor")):
        return "doctorate"
    if v.startswith(("m", "pgdm")):
        return "master"
    if v.startswith("diploma"):
        return "diploma"
    return "bachelor"


_GRAD_YEAR = re.compile(rf"(?<!\d)({_YEAR})(?!\d)")


# ------------------------------------------------------------------------------ level

_TITLE_WORDS = re.compile(
    r"\b(?:engineer|developer|scientist|analyst|manager|lead|architect|intern|consultant|"
    r"designer|specialist|administrator|researcher|director|head of|officer|sde|swe|"
    r"programmer|associate|trainee)\b",
    re.I,
)


def title_near(text: str, r: DateRange) -> str | None:
    """A rough title for a job entry (rules only): the part of its header with a
    job-title word, without the dates. The LLM gives the real title; this only feeds the
    suggested level."""
    for line in entry_text(text, r.start, r.end).split("\n")[::-1]:
        for part in re.split(r"\s*[|,•·@]\s*|\s{2,}|\s+at\s+|\s+[-–—]\s+", line):
            if _TITLE_WORDS.search(part) and len(part.strip()) <= 80:
                return part.strip()
    return None


def level_for(title: str | None, years: float | None) -> tuple[str | None, bool]:
    """(level, agrees): the title rule's level, and whether the years fit its band."""
    if title is None:
        return None, False
    level = seniority_from_title(title)
    if years is None:
        return level, False
    low, high = EXPECTED_YEARS.get(level, (0, 60))
    return level, low - 0.5 <= years <= high + 0.5


# ---------------------------------------------------------------------------- results


@dataclass
class RuleResult:
    items: list[Item] = field(default_factory=list)
    contacts: list[Found] = field(default_factory=list)
    name: Span | None = None
    sections: list[Section] = field(default_factory=list)
    ranges: list[DateRange] = field(default_factory=list)
    recent_title: str | None = None
    years: float | None = None


def run(extracted: Extracted, today: date) -> RuleResult:
    text = extracted.visible()
    result = RuleResult()
    result.contacts = contacts(text)
    result.name = candidate_name(extracted, text)
    result.sections = sections(extracted, text)
    counter = 0

    def add(**kwargs: object) -> None:
        nonlocal counter
        counter += 1
        result.items.append(Item(id=f"r{counter}", source="rule", **kwargs))

    def quoted(
        field_name: str, value: str, start: int, end: int, confidence: str = "high", **extra: object
    ) -> None:
        add(
            field=field_name,
            value=value,
            quote=text[start:end],
            span=Span(start=start, end=end),
            confidence=confidence,
            **extra,
        )

    ranges = experience_ranges(text, result.sections, today)
    result.ranges = ranges
    for i, r in enumerate(ranges, start=1):
        quoted(
            "date_range",
            f"{r.begin[0]:04d}-{r.begin[1]:02d} to {r.finish[0]:04d}-{r.finish[1]:02d}",
            r.start,
            r.end,
            group=f"job{i}",
        )
    jobs = [r for r in ranges if not r.internship]
    interns = [r for r in ranges if r.internship]
    if ranges:
        years = round(merged_months(jobs) / 12, 1)
        result.years = years
        add(
            field="years",
            value=f"{years:g}",
            evidence=[Span(start=r.start, end=r.end) for r in jobs][:40],
            confidence="high",
        )
        if interns:
            add(
                field="internship_years",
                value=f"{round(merged_months(interns) / 12, 1):g}",
                evidence=[Span(start=r.start, end=r.end) for r in interns][:40],
                confidence="high",
            )

    for name, start, end in skill_items(text):
        quoted("skill", name, start, end)

    for i, m in enumerate(DEGREE.finditer(text), start=1):
        if section_at(result.sections, m.start()) not in (
            None,
            "education",
            "summary",
            "certifications",
        ):
            continue
        group = f"edu{i}"
        quoted("degree", degree_level(m.group()), m.start(), m.end(), group=group)
        # The year is on the degree's line or up to two lines below (institution, then
        # dates), never past a heading or the next degree.
        a, _ = _line_bounds(text, m.start())
        _, b = _line_bounds(text, m.end())
        for _ in range(2):
            if b >= len(text):
                break
            na, nb = _line_bounds(text, b + 1)
            following = text[na:nb]
            if heading_kind(following) or DEGREE.search(following):
                break
            b = nb
        years_found = list(_GRAD_YEAR.finditer(text, a, b))
        if years_found:
            y = years_found[-1]
            quoted("graduation_year", y.group(1), y.start(1), y.end(1), group=group)

    if ranges:
        recent = max(ranges, key=lambda r: (r.finish, r.begin))
        title = title_near(text, recent)
        result.recent_title = title
        level, agrees = level_for(title, result.years)
        if level is not None and title is not None:
            pos = text.find(title, _context_start(text, recent))
            if pos >= 0:
                quoted(
                    "level",
                    level,
                    pos,
                    pos + len(title),
                    confidence="high" if agrees else "low",
                    note=None if agrees else "rules_disagree",
                )
    return result


def _context_start(text: str, r: DateRange) -> int:
    a, _ = _line_bounds(text, r.start)
    return _line_bounds(text, a - 1)[0] if a > 0 else 0

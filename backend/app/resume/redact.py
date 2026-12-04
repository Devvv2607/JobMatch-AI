"""Redaction before any LLM call (docs/briefs/phase-5c.md §1.4).

The candidate's name (every occurrence of it or its parts), emails, phones and URLs, and
all hidden text, are replaced by placeholders of the same length (`[NAME···]`), so
offsets in the LLM's answer still point at the right place in the stored text. Newlines
inside a replaced span are kept, so the line structure is unchanged.
"""

from app.resume.extract import Extracted
from app.resume.rules import Found, RuleResult, name_occurrences


def _placeholder(kind: str, original: str) -> str:
    label = kind.upper()
    n = len(original)
    fits = n >= len(label) + 2
    body = f"[{label}" + "·" * (n - len(label) - 2) + "]" if fits else "·" * n
    return "".join("\n" if o == "\n" else b for o, b in zip(original, body, strict=True))


def redaction_spans(extracted: Extracted, rules: RuleResult) -> list[Found]:
    text = extracted.visible()
    spans = list(rules.contacts)
    if rules.name is not None:
        spans += name_occurrences(text, rules.name)
    spans += [Found("hidden", h.start, h.end) for h in extracted.hidden]
    return spans


def redact(extracted: Extracted, rules: RuleResult) -> str:
    """The visible text with name, contacts and hidden text replaced (same length)."""
    chars = list(extracted.visible())
    for span in sorted(redaction_spans(extracted, rules), key=lambda s: s.start):
        piece = "".join(chars[span.start : span.end])
        chars[span.start : span.end] = list(_placeholder(span.kind, piece))
    out = "".join(chars)
    assert len(out) == len(extracted.text)  # offsets must not move  # noqa: S101
    return out

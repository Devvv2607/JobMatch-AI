"""The span check, done in code (docs/briefs/phase-5c.md §3): the model's word is not
enough.

An item is kept as-is only if `text[start:end] == quote` in the visible text and the
span overlaps no hidden text. If the offsets are wrong but the quote appears exactly
once in the visible text, the span is corrected to that place (low confidence).
Otherwise the item is "couldn't find this in your resume": no span, low confidence, and
it starts unconfirmed. An item whose quote lands in redacted or hidden text is dropped:
a placeholder is never a fact.
"""

from app.resume.schemas import Item, Span


def _overlaps(start: int, end: int, mask: list[bool]) -> bool:
    return any(mask[start:end])


def check(item: Item, visible: str, hidden_mask: list[bool]) -> Item | None:
    quote = item.quote or ""
    if not quote.strip():
        return item.model_copy(
            update={"span": None, "quote": None, "confidence": "low", "note": "not_found"}
        )
    if "[" in quote and "·" in quote:
        return None  # a redaction placeholder
    span = item.span
    if (
        span is not None
        and span.end <= len(visible)
        and visible[span.start : span.end] == quote
        and not _overlaps(span.start, span.end, hidden_mask)
    ):
        return item
    first = visible.find(quote)
    if first >= 0 and visible.find(quote, first + 1) < 0:
        if _overlaps(first, first + len(quote), hidden_mask):
            return None
        return item.model_copy(
            update={
                "span": Span(start=first, end=first + len(quote)),
                "confidence": "low",
                "note": "span_corrected",
            }
        )
    if first >= 0:
        # Several places: take the first visible one, but the user checks it.
        for start in _all(visible, quote):
            if not _overlaps(start, start + len(quote), hidden_mask):
                return item.model_copy(
                    update={
                        "span": Span(start=start, end=start + len(quote)),
                        "confidence": "low",
                        "note": "span_corrected",
                    }
                )
        return None
    return item.model_copy(
        update={"span": None, "quote": None, "confidence": "low", "note": "not_found"}
    )


def _all(text: str, quote: str) -> list[int]:
    out, i = [], text.find(quote)
    while i >= 0:
        out.append(i)
        i = text.find(quote, i + 1)
    return out

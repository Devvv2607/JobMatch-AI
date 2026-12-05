"""Text extraction with offsets and hidden-text detection (docs/briefs/phase-5c.md §1.2,
§2.2). Local and free: pdfminer.six (MIT) for PDF, defusedxml over the DOCX XML.

Output: one canonical text string (it never changes after this), the lines it is made of
(page, font size, DOCX style), and the hidden-text spans. Hidden text stays in the
canonical text, so offsets are stable; `Extracted.visible()` blanks it with spaces of the
same length, and only that view reaches the rules and the LLM.

Hidden text:

| Signal | PDF | DOCX |
|---|---|---|
| white | fill luminance >= 0.9, no dark fill under it | colour luminance >= 0.9, no dark shading |
| tiny | font size < 4 pt | `w:sz` < 8 half-points |
| off_page | character box outside the page | n/a |
| invisible / vanish | render mode 3 or 7 (pdfminer: hooked below) | `w:vanish` |

PDF reading order: characters become words and lines; a vertical gutter that most lines
respect splits a page into columns, each read top to bottom (a two-column resume must not
interleave). Lines that cross the gutter (a full-width header) are read where they are.
"""

import io
import logging
import re
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from defusedxml import ElementTree as DefusedET
from defusedxml.common import DefusedXmlException
from pdfminer.converter import PDFPageAggregator
from pdfminer.layout import LTChar, LTContainer, LTCurve, LTItem, LTPage
from pdfminer.pdfdocument import PDFDocument, PDFEncryptionError, PDFPasswordIncorrect
from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage
from pdfminer.pdfparser import PDFParser, PDFSyntaxError
from pdfminer.psparser import PSException

from app.core.config import get_settings
from app.resume.errors import ResumeRejected
from app.resume.files import FileKind

# pdfminer logs every token it reads at DEBUG: resume text. Never below WARNING.
for _name in ("pdfminer", "pdfplumber"):
    logging.getLogger(_name).setLevel(logging.WARNING)

WHITE_LUMINANCE = 0.9
DARK_FILL_LUMINANCE = 0.5
TINY_PDF_POINTS = 4.0
TINY_DOCX_HALF_POINTS = 8
# Too little text to be a real text layer.
MIN_TEXT_CHARS = 200
EMPTY_PAGE_CHARS = 20


@dataclass(frozen=True)
class Line:
    start: int
    end: int
    page: int
    size: float = 0.0
    # DOCX paragraph style id ("Title", "Heading1"), or None.
    style: str | None = None
    bold: bool = False


@dataclass(frozen=True)
class HiddenSpan:
    kind: str
    start: int
    end: int


@dataclass
class Extracted:
    kind: FileKind
    text: str
    lines: list[Line]
    hidden: list[HiddenSpan]
    pages: int
    # Non-space characters on each page (PDF), for the scan check.
    page_chars: list[int] = field(default_factory=list)

    def visible(self) -> str:
        """The text with hidden characters replaced by spaces (newlines kept)."""
        if not self.hidden:
            return self.text
        chars = list(self.text)
        for span in self.hidden:
            for i in range(span.start, span.end):
                if chars[i] != "\n":
                    chars[i] = " "
        return "".join(chars)

    def hidden_mask(self) -> list[bool]:
        mask = [False] * len(self.text)
        for span in self.hidden:
            for i in range(span.start, span.end):
                mask[i] = True
        return mask


def luminance(rgb: tuple[float, float, float]) -> float:
    r, g, b = rgb
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


# ---------------------------------------------------------------------------- builder


class _Builder:
    """Accumulates the canonical text, a hidden kind per character, and lines."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.kinds: list[str | None] = []
        self.lines: list[Line] = []
        self.length = 0

    def add(self, text: str, kind: str | None) -> None:
        self.parts.append(text)
        self.kinds.extend([kind] * len(text))
        self.length += len(text)

    def newline(self, count: int = 1) -> None:
        if self.length == 0:
            return
        self.add("\n" * count, None)

    def line(self, start: int, page: int, size: float, style: str | None, bold: bool) -> None:
        if self.length > start:
            self.lines.append(Line(start, self.length, page, size, style, bold))

    def build(self, kind: FileKind, pages: int, page_chars: list[int]) -> Extracted:
        text = "".join(self.parts)
        # A space between two hidden characters of the same kind is hidden too, so a
        # hidden phrase is one span.
        kinds = list(self.kinds)
        for i in range(1, len(text) - 1):
            if (
                text[i] == " "
                and kinds[i] is None
                and kinds[i - 1]
                and kinds[i - 1] == kinds[i + 1]
            ):
                kinds[i] = kinds[i - 1]
        hidden: list[HiddenSpan] = []
        i = 0
        while i < len(kinds):
            if kinds[i] is None:
                i += 1
                continue
            j = i
            while j < len(kinds) and kinds[j] == kinds[i]:
                j += 1
            hidden.append(HiddenSpan(str(kinds[i]), i, j))
            i = j
        return Extracted(kind, text, self.lines, hidden, pages, page_chars)


# -------------------------------------------------------------------------------- PDF


class _Device(PDFPageAggregator):
    """pdfminer's aggregator, with each LTChar tagged with the text render mode (pdfminer
    keeps it in the text state and drops it from the character)."""

    _render_mode = 0

    def render_string(self, textstate: Any, seq: Any, ncs: Any, graphicstate: Any) -> None:
        self._render_mode = int(getattr(textstate, "render", 0) or 0)
        super().render_string(textstate, seq, ncs, graphicstate)

    def render_char(self, *args: Any, **kwargs: Any) -> float:
        adv = super().render_char(*args, **kwargs)
        objs = getattr(self.cur_item, "_objs", None)
        if objs and isinstance(objs[-1], LTChar):
            objs[-1].render_mode = self._render_mode  # type: ignore[attr-defined]
        return float(adv)


def _rgb(color: Any) -> tuple[float, float, float]:
    """A pdfminer colour as RGB in 0..1. Unknown (patterns, None): black."""
    try:
        values = [float(v) for v in (color if isinstance(color, (list, tuple)) else [color])]
    except (TypeError, ValueError):
        return (0.0, 0.0, 0.0)
    values = [min(max(v, 0.0), 1.0) for v in values]
    if len(values) == 1:
        return (values[0],) * 3
    if len(values) == 3:
        return (values[0], values[1], values[2])
    if len(values) == 4:
        c, m, y, k = values
        return ((1 - c) * (1 - k), (1 - m) * (1 - k), (1 - y) * (1 - k))
    return (0.0, 0.0, 0.0)


def _is_white(state: Any) -> bool:
    """Whether a character's fill colour is white (paper). Read through its colour
    space: a spot colour (Separation, DeviceN) is a tint, where 0 is no ink; an
    indexed or pattern colour is unknown, and unknown is never white, so real text
    in an unusual colour isn't hidden from the reader by mistake."""
    color: Any = getattr(state, "ncolor", None)
    space = str(getattr(getattr(state, "ncs", None), "name", "") or "")
    if space in ("Separation", "DeviceN"):
        try:
            tints = [float(v) for v in (color if isinstance(color, (list, tuple)) else [color])]
        except (TypeError, ValueError):
            return False
        return bool(tints) and max(tints) <= 1 - WHITE_LUMINANCE
    if space in ("Indexed", "Pattern"):
        return False
    return luminance(_rgb(color)) >= WHITE_LUMINANCE


@dataclass
class _Char:
    text: str
    x0: float
    x1: float
    top: float
    bottom: float
    size: float
    bold: bool
    kind: str | None

    @property
    def center(self) -> float:
        return (self.top + self.bottom) / 2


@dataclass
class _Word:
    chars: list[_Char]

    @property
    def x0(self) -> float:
        return min(c.x0 for c in self.chars)

    @property
    def x1(self) -> float:
        return max(c.x1 for c in self.chars)

    @property
    def top(self) -> float:
        return min(c.top for c in self.chars)

    @property
    def size(self) -> float:
        return max(c.size for c in self.chars)


def _walk(item: LTItem) -> Iterator[LTItem]:
    yield item
    if isinstance(item, LTContainer):
        for child in item:
            yield from _walk(child)


def _crop_box(page: PDFPage) -> tuple[float, float, float, float] | None:
    """The CropBox (what a reader shows) in layout coordinates, which start at the
    MediaBox's corner. None for a rotated page or a box we can't read: the whole
    MediaBox is used then."""
    try:
        if int(page.rotate or 0) % 360 != 0:
            return None
        mx0, my0 = float(page.mediabox[0]), float(page.mediabox[1])
        cx0, cy0, cx1, cy1 = (float(v) for v in page.cropbox)
    except (TypeError, ValueError, IndexError, AttributeError):
        return None
    return (min(cx0, cx1) - mx0, min(cy0, cy1) - my0, max(cx0, cx1) - mx0, max(cy0, cy1) - my0)


def _page_chars(
    layout: LTPage, box: tuple[float, float, float, float] | None = None
) -> list[_Char]:
    width, height = layout.width, layout.height
    bx0, by0, bx1, by1 = box or (0.0, 0.0, width, height)
    dark_fills: list[tuple[float, float, float, float]] = []
    raw: list[LTChar] = []
    for item in _walk(layout):
        if isinstance(item, LTChar):
            raw.append(item)
        elif (
            isinstance(item, LTCurve)
            and item.fill
            and luminance(_rgb(item.non_stroking_color)) < DARK_FILL_LUMINANCE
        ):
            dark_fills.append((item.x0, item.y0, item.x1, item.y1))
    chars: list[_Char] = []
    for ch in raw:
        text = ch.get_text()
        if not text or not text.strip():
            continue
        size = float(ch.size)
        kind: str | None = None
        render = getattr(ch, "render_mode", 0)
        if ch.x1 <= bx0 or ch.x0 >= bx1 or ch.y1 <= by0 or ch.y0 >= by1:
            kind = "off_page"
        elif render in (3, 7):
            kind = "invisible"
        elif size < TINY_PDF_POINTS:
            kind = "tiny"
        else:
            if _is_white(ch.graphicstate):
                cx, cy = (ch.x0 + ch.x1) / 2, (ch.y0 + ch.y1) / 2
                on_dark = any(x0 <= cx <= x1 and y0 <= cy <= y1 for x0, y0, x1, y1 in dark_fills)
                if not on_dark:
                    kind = "white"
        fontname = str(ch.fontname or "").lower()
        chars.append(
            _Char(
                text=text,
                x0=float(ch.x0),
                x1=float(ch.x1),
                top=float(height - ch.y1),
                bottom=float(height - ch.y0),
                size=size,
                bold="bold" in fontname or "black" in fontname,
                kind=kind,
            )
        )
    return chars


def _bands(chars: list[_Char]) -> list[list[_Char]]:
    """Characters grouped into horizontal bands (text lines across the whole page)."""
    bands: list[list[_Char]] = []
    for ch in sorted(chars, key=lambda c: (c.center, c.x0)):
        if bands:
            last = bands[-1]
            ref = sum(c.center for c in last) / len(last)
            if abs(ch.center - ref) <= 0.45 * max(ch.size, max(c.size for c in last)):
                last.append(ch)
                continue
        bands.append([ch])
    return [sorted(b, key=lambda c: c.x0) for b in bands]


def _words(band: list[_Char]) -> list[_Word]:
    words: list[_Word] = []
    for ch in band:
        if words:
            prev = words[-1].chars[-1]
            gap = ch.x0 - prev.x1
            same_kind = (prev.kind is None) == (ch.kind is None)
            if gap < 0.2 * max(ch.size, prev.size) and same_kind:
                words[-1].chars.append(ch)
                continue
        words.append(_Word([ch]))
    return words


def _gutter(lines: list[list[_Word]], width: float) -> float | None:
    """The x of a column gutter most lines respect, or None (one column).

    Candidates are vertical strips in the middle 15-85% of the page crossed by at most
    15% of the lines, tried widest first; a strip's gutter is the centre of its emptiest
    part. It counts as a column split only if each side holds at least 15% of the page's
    characters and has words in at least a quarter of the lines: right-aligned dates
    beside single-column text are not a column."""
    if len(lines) < 6 or width <= 0:
        return None
    step = 2.0
    bins = int(width / step) + 1
    cover = [0] * bins
    for line in lines:
        for word in line:
            for b in range(max(int(word.x0 / step), 0), min(int(word.x1 / step) + 1, bins)):
                cover[b] += 1
    lo, hi = int(0.15 * bins), int(0.85 * bins)
    limit = max(1, int(0.15 * len(lines)))
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for b in range(lo, hi + 1):
        low = b < hi and cover[b] <= limit
        if low and start is None:
            start = b
        elif not low and start is not None:
            if (b - start) * step >= 8:
                runs.append((start, b))
            start = None
    total_chars = sum(len(c.text) for line in lines for w in line for c in w.chars) or 1
    for a, b in sorted(runs, key=lambda r: r[0] - r[1]):  # widest first
        x = _strip_centre(cover, a, b) * step
        if _splits(lines, x, limit, total_chars):
            return x
    return None


def _strip_centre(cover: list[int], a: int, b: int) -> float:
    """The middle of the longest stretch at the strip's lowest coverage."""
    least = min(cover[a:b])
    best_len, best_mid, k = 0, (a + b) / 2, a
    while k < b:
        if cover[k] != least:
            k += 1
            continue
        m = k
        while m < b and cover[m] == least:
            m += 1
        if m - k > best_len:
            best_len, best_mid = m - k, (k + m) / 2
        k = m
    return best_mid


def _splits(lines: list[list[_Word]], x: float, limit: int, total_chars: int) -> bool:
    """Few lines cross x, and both sides hold real text (not just right-aligned dates)."""
    crossing = [line for line in lines if any(w.x0 < x < w.x1 for w in line)]
    if len(crossing) > limit:
        return False
    rest = [line for line in lines if not any(w.x0 < x < w.x1 for w in line)]
    left_lines = sum(1 for line in rest if any(w.x1 <= x for w in line))
    right_lines = sum(1 for line in rest if any(w.x0 >= x for w in line))
    left_chars = sum(len(c.text) for line in rest for w in line if w.x1 <= x for c in w.chars)
    right_chars = sum(len(c.text) for line in rest for w in line if w.x0 >= x for c in w.chars)
    return (
        left_lines >= len(lines) / 4
        and right_lines >= len(lines) / 4
        and min(left_chars, right_chars) >= 0.15 * total_chars
    )


def _emit_line(out: _Builder, words: list[_Word], page: int) -> None:
    start = out.length
    size = max(w.size for w in words)
    bold = all(c.bold for w in words for c in w.chars)
    for i, word in enumerate(words):
        if i:
            prev = words[i - 1]
            kind = None
            if prev.chars[-1].kind and prev.chars[-1].kind == word.chars[0].kind:
                kind = prev.chars[-1].kind
            out.add(" ", kind)
        for ch in word.chars:
            out.add(ch.text, ch.kind)
    out.line(start, page, size, None, bold)
    out.newline()


def _read_pdf_page(
    out: _Builder, layout: LTPage, page: int, box: tuple[float, float, float, float] | None = None
) -> int:
    chars = _page_chars(layout, box)
    lines = [_words(band) for band in _bands(chars)]
    lines = [line for line in lines if line]
    x = _gutter(lines, float(layout.width))
    if x is None:
        for line in lines:
            _emit_line(out, line, page)
    else:
        # Full-width lines split the page into blocks; inside a block, the left column
        # is read before the right one.
        block: list[list[_Word]] = []

        def flush() -> None:
            for left in (True, False):
                for line in block:
                    part = [w for w in line if (w.x1 <= x if left else w.x0 >= x)]
                    if part:
                        _emit_line(out, part, page)
            block.clear()

        for line in lines:
            if any(w.x0 < x < w.x1 for w in line):
                flush()
                _emit_line(out, line, page)
            else:
                block.append(line)
        flush()
    return sum(len(c.text) for c in chars if c.kind is None)


def extract_pdf(data: bytes) -> Extracted:
    settings = get_settings()
    try:
        parser = PDFParser(io.BytesIO(data))
        document = PDFDocument(parser, password="")
        if document.encryption is not None:
            raise ResumeRejected("encrypted")
        pages = list(PDFPage.create_pages(document))
    except (PDFPasswordIncorrect, PDFEncryptionError) as exc:
        raise ResumeRejected("encrypted") from exc
    except ResumeRejected:
        raise
    except (PDFSyntaxError, PSException, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ResumeRejected("corrupt") from exc
    except Exception as exc:  # pdfminer raises many internal types on damaged files
        raise ResumeRejected("corrupt") from exc
    if len(pages) > settings.resume_max_pages:
        raise ResumeRejected("too_many_pages", pages=len(pages), limit=settings.resume_max_pages)
    manager = PDFResourceManager()
    device = _Device(manager, laparams=None)
    interpreter = PDFPageInterpreter(manager, device)
    out = _Builder()
    page_chars: list[int] = []
    for number, page in enumerate(pages, start=1):
        try:
            interpreter.process_page(page)
        except Exception as exc:  # damaged content stream
            raise ResumeRejected("corrupt") from exc
        layout = device.get_result()
        if number > 1:
            out.newline()
        page_chars.append(_read_pdf_page(out, layout, number, _crop_box(page)))
        _check_length(out)
    return out.build("pdf", len(pages), page_chars)


def _check_length(out: _Builder) -> None:
    if out.length > get_settings().resume_max_chars:
        raise ResumeRejected("too_long")


# ------------------------------------------------------------------------------- DOCX

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _val(element: Any, name: str) -> str | None:
    child = element.find(W + name) if element is not None else None
    if child is None:
        return None
    value = child.get(W + "val")
    return str(value) if value is not None else None


def _on(element: Any, name: str) -> bool | None:
    """A toggle property (w:vanish, w:b): None when absent."""
    child = element.find(W + name) if element is not None else None
    if child is None:
        return None
    value = child.get(W + "val")
    return value not in ("0", "false", "off")


@dataclass
class _RunProps:
    vanish: bool = False
    color: str | None = None
    size: int | None = None  # half-points
    bold: bool = False
    shading: str | None = None

    def merged(self, rpr: Any) -> "_RunProps":
        if rpr is None:
            return self
        out = _RunProps(self.vanish, self.color, self.size, self.bold, self.shading)
        if (v := _on(rpr, "vanish")) is not None:
            out.vanish = v
        if (c := _val(rpr, "color")) is not None:
            out.color = c
        if (s := _val(rpr, "sz")) is not None and s.isdigit():
            out.size = int(s)
        if (b := _on(rpr, "b")) is not None:
            out.bold = b
        shd = rpr.find(W + "shd")
        if shd is not None and shd.get(W + "fill"):
            out.shading = shd.get(W + "fill")
        if (h := _val(rpr, "highlight")) is not None and h != "none":
            out.shading = {"black": "000000", "darkBlue": "000080", "darkGray": "808080"}.get(
                h, out.shading
            )
        return out


def _hex_luminance(value: str | None) -> float | None:
    if not value or value.lower() == "auto" or not re.fullmatch(r"[0-9A-Fa-f]{6}", value):
        return None
    r, g, b = (int(value[i : i + 2], 16) / 255 for i in (0, 2, 4))
    return luminance((r, g, b))


class _Styles:
    def __init__(self, root: Any | None) -> None:
        self.styles: dict[str, Any] = {}
        self.default = _RunProps()
        if root is None:
            return
        defaults = root.find(f"{W}docDefaults/{W}rPrDefault/{W}rPr")
        self.default = _RunProps().merged(defaults)
        for style in root.findall(W + "style"):
            sid = style.get(W + "styleId")
            if sid:
                self.styles[sid] = style

    def props(self, style_id: str | None, base: _RunProps, depth: int = 0) -> _RunProps:
        style = self.styles.get(style_id or "")
        if style is None or depth > 10:
            return base
        parent = _val(style, "basedOn")
        inherited = self.props(parent, base, depth + 1) if parent else base
        return inherited.merged(style.find(W + "rPr"))


def _xml(archive: zipfile.ZipFile, name: str) -> Any | None:
    try:
        raw = archive.read(name)
    except KeyError:
        return None
    try:
        return DefusedET.fromstring(raw)
    except (DefusedXmlException, DefusedET.ParseError) as exc:
        raise ResumeRejected("corrupt") from exc


def _docx_kind(props: _RunProps, cell_fill: str | None, para_fill: str | None) -> str | None:
    if props.vanish:
        return "vanish"
    if props.size is not None and props.size < TINY_DOCX_HALF_POINTS:
        return "tiny"
    lum = _hex_luminance(props.color)
    if lum is not None and lum >= WHITE_LUMINANCE:
        for fill in (props.shading, para_fill, cell_fill):
            fill_lum = _hex_luminance(fill)
            if fill_lum is not None and fill_lum < DARK_FILL_LUMINANCE:
                return None
        return "white"
    return None


def _paragraph(
    out: _Builder,
    p: Any,
    parents: dict[Any, Any],
    styles: _Styles,
    cell_fill: str | None,
) -> None:
    ppr = p.find(W + "pPr")
    pstyle = _val(ppr, "pStyle")
    para_props = styles.props(pstyle, styles.default).merged(
        ppr.find(W + "rPr") if ppr is not None else None
    )
    para_shd = ppr.find(W + "shd") if ppr is not None else None
    para_fill = para_shd.get(W + "fill") if para_shd is not None else None
    start = out.length
    max_size = 0.0
    bolds: list[bool] = []
    for run in p.iter(W + "r"):
        # Only this paragraph's own runs (a text box inside it has its own paragraphs),
        # and never deleted text.
        node, skip = parents.get(run), False
        while node is not None and node is not p:
            if node.tag in (W + "p", W + "del"):
                skip = True
                break
            node = parents.get(node)
        if skip:
            continue
        rpr = run.find(W + "rPr")
        props = styles.props(_val(rpr, "rStyle"), styles.props(pstyle, styles.default)).merged(rpr)
        if props.size is None and para_props.size is not None:
            props.size = para_props.size
        kind = _docx_kind(props, cell_fill, para_fill)
        for child in run:
            if child.tag == W + "t" and child.text:
                out.add(child.text, kind)
                if kind is None and child.text.strip():
                    bolds.append(props.bold)
            elif child.tag == W + "tab":
                out.add(" ", kind)
            elif child.tag in (W + "br", W + "cr"):
                out.add("\n", None)
        if props.size:
            max_size = max(max_size, props.size / 2)
    if out.length > start:
        out.line(start, 1, max_size, pstyle, bool(bolds) and all(bolds))
        out.newline()


def _body(out: _Builder, root: Any, styles: _Styles) -> None:
    parents = {child: parent for parent in root.iter() for child in parent}
    for p in root.iter(W + "p"):
        # A paragraph inside a text box is read when reached, like any other.
        cell_fill = None
        node = parents.get(p)
        while node is not None:
            if node.tag == W + "tc":
                tcpr = node.find(W + "tcPr")
                shd = tcpr.find(W + "shd") if tcpr is not None else None
                cell_fill = shd.get(W + "fill") if shd is not None else None
                break
            node = parents.get(node)
        _paragraph(out, p, parents, styles, cell_fill)
        _check_length(out)


def extract_docx(data: bytes) -> Extracted:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        document = _xml(archive, "word/document.xml")
        styles = _Styles(_xml(archive, "word/styles.xml"))
        headers = sorted(n for n in archive.namelist() if re.fullmatch(r"word/header\d*\.xml", n))
        header_roots = [_xml(archive, name) for name in headers]
    except ResumeRejected:
        raise
    except (zipfile.BadZipFile, zlib.error, OSError, ValueError, RuntimeError) as exc:
        raise ResumeRejected("corrupt") from exc
    if document is None:
        raise ResumeRejected("wrong_type")
    out = _Builder()
    for root in header_roots:
        if root is not None:
            _body(out, root, styles)
    _body(out, document, styles)
    visible = sum(
        1
        for ch, k in zip("".join(out.parts), out.kinds, strict=True)
        if k is None and not ch.isspace()
    )
    return out.build("docx", 1, [visible])


def extract(kind: FileKind, data: bytes) -> Extracted:
    return extract_pdf(data) if kind == "pdf" else extract_docx(data)


def check_readable(extracted: Extracted) -> None:
    """Refuses text that is too little to be a text layer (a scan)."""
    visible = sum(extracted.page_chars)
    if extracted.kind == "pdf":
        empty = sum(1 for n in extracted.page_chars if n < EMPTY_PAGE_CHARS)
        if visible < MIN_TEXT_CHARS or (extracted.pages > 1 and empty * 2 > extracted.pages):
            raise ResumeRejected("scanned")
    elif visible < MIN_TEXT_CHARS:
        raise ResumeRejected("empty")

"""Text extraction for PDF, DOCX, Markdown and plain text.

The goal is a small, predictable block model:

    {"text": str, "kind": "heading"|"paragraph"|"bullet"|"caption"|"table",
     "level": int, "emphasis": [str, ...]}

PDF extraction is heuristic by necessity: pypdf gives text, not layout. Page
numbers and running headers/footers are removed by frequency, hyphenated line
breaks are rejoined, and paragraph lines are merged.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

from .log import get_logger

log = get_logger("readaloud.extract")

_NUMBERED_SECTION = re.compile(r"^\s*(\d{1,2}(?:\.\d{1,3})+)[.)]?\s+(\S.*)$")
_NUMBERED_CHAPTER = re.compile(r"^\s*(\d{1,2})[.)]?\s+(\S.*)$")
_KEYWORD_HEADING = re.compile(
    r"^\s*(chapter|part|section|unit|appendix|lecture|module)\s+([IVXLCDM]+|\d+)\b", re.I
)
_TOC_ENTRY = re.compile(
    r"^\s*(?:\d{1,2}(?:\.\d{1,3})*|part\s+[IVXLCDM]+|chapter\s+\d+|appendix\s+[A-Z])"
    r"\b.{0,90}\s+\d{1,4}\s*$",
    re.I,
)
_PAGE_NUMBER = re.compile(
    r"^\s*(?:page\s*)?[-–—]?\s*\d{1,4}\s*[-–—]?\s*$|^\s*\d{1,4}\s*(?:of|/)\s*\d{1,4}\s*$",
    re.I,
)
_CAPTION = re.compile(r"^\s*(fig(?:ure)?\.?|table|chart|exhibit|source)\s*[\d.:]", re.I)
_BULLET = re.compile(r"^\s*(?:[•●▪◦‣·*+\-–—]|\(?\d{1,2}[.)]|[a-zA-Z][.)])\s+")
_REF_HEADING = re.compile(r"^\s*(references|bibliography|works cited|further reading|literature cited)\s*$", re.I)
_NOTES_HEADING = re.compile(r"^\s*(notes|footnotes|endnotes)\s*$", re.I)
_SENTENCE_END = re.compile(r"[.!?][\"'”’\)]?\s*$")
_STRUCTURAL = re.compile(
    r"^\s*(summary|introduction|conclusion|conclusions|exercises?|further reading|notes|"
    r"references|bibliography|appendix|glossary|index|preface|foreword|"
    r"acknowledgements|acknowledgments|contents)\b",
    re.I,
)
# Words a heading never ends on. A wrapped prose line almost always does.
_WEAK_ENDINGS = {
    "and", "of", "to", "for", "the", "in", "with", "a", "an", "on", "by",
    "from", "as", "that", "which", "is", "are", "was", "were", "be", "or",
    "at", "into", "than", "then", "but", "not", "it", "its", "this", "these",
    "their", "our", "your", "we", "you", "they", "can", "may", "will", "would",
}


def _normalize_line(line: str) -> str:
    line = line.replace("\u00ad", "")
    line = re.sub(r"\s+", " ", line).strip()
    return line


def _header_key(line: str) -> str:
    """Digit-insensitive identity so page 12's header matches page 13's."""
    return re.sub(r"\d+", "#", line.lower()).strip()


def _dehyphenate(lines: list[str]) -> list[str]:
    out: list[str] = []
    for line in lines:
        if out and re.search(r"[A-Za-z]-$", out[-1]) and re.match(r"^[a-z]", line):
            out[-1] = out[-1][:-1] + line
        else:
            out.append(line)
    return out


def _title_ish(text: str, *, min_ratio: float = 0.75) -> bool:
    """True when a phrase looks like a title rather than a sentence or numbers."""
    words = [w for w in re.split(r"\s+", text.strip()) if w]
    if not words or len(words) > 12:
        return False
    if text.rstrip().endswith((".", ",", ";", "!", "?")):
        return False
    # Must actually contain words: matrix rows like "0 2" or "0.0 0.0 1.0"
    # are all digits and would otherwise look perfectly capitalised.
    if not re.search(r"[A-Za-z]{2}", text):
        return False
    capitalised = sum(1 for w in words if w[0].isupper())
    return capitalised / len(words) >= min_ratio


def _all_caps_heading(line: str) -> bool:
    """A real all-caps heading, not a stray symbol or a one-letter matrix name."""
    letters = [c for c in line if c.isalpha()]
    if len(letters) < 4:
        return False
    if any(c.islower() for c in letters):
        return False
    if len(line) < 8 or len(line) > 70:
        return False
    if len(line.split()) < 2:
        return False
    # Maths fragments such as "A + B :=" or "AB =" are not headings.
    return not re.search(r"[=+<>^_/\\|{}:]", line)


def _looks_like_heading(
    line: str, prev_line: str | None, next_line: str | None, *, pdf: bool
) -> tuple[bool, int]:
    """Decide whether a physical line is a heading, not a wrapped prose line.

    PDFs give no font information, so a short capitalised line is not enough:
    in a 400-page book that misreads hundreds of paragraph openings, equation
    fragments and table-of-contents rows as headings. Only numbered, keyword,
    structural or genuinely all-caps lines are trusted, plus an unnumbered line
    that stands alone between blank lines.
    """
    if not line or len(line) > 110:
        return False, 0
    if _SENTENCE_END.search(line) and not line.endswith(":"):
        return False, 0

    section = _NUMBERED_SECTION.match(line)
    if section and len(line) <= 90 and _title_ish(section.group(2)):
        return True, min(section.group(1).count(".") + 1, 4)

    chapter = _NUMBERED_CHAPTER.match(line)
    if chapter and len(line) <= 70 and _title_ish(chapter.group(2), min_ratio=0.8):
        return True, 1

    keyword = _KEYWORD_HEADING.match(line)
    if keyword and len(line) <= 70:
        # "Chapter 10" or "Part I Is about Mathematics" — but not a wrapped
        # body line that merely begins with the word "Section".
        rest = line[keyword.end():].strip()
        if not rest or _title_ish(rest, min_ratio=0.6):
            return True, 1

    if _STRUCTURAL.match(line) and len(line) <= 45 and len(line.split()) <= 5:
        return True, 2

    if _all_caps_heading(line):
        return True, 2

    words = line.split()
    if not words or _BULLET.match(line):
        return False, 0
    if not line[0].isupper() or line.endswith((",", ";", ":")):
        return False, 0

    if pdf:
        # An unnumbered heading stands alone: blank above and below.
        if (
            1 <= len(words) <= 8
            and words[-1].lower().strip(".,;:") not in _WEAK_ENDINGS
            and (prev_line is None or not prev_line.strip())
            and (next_line is None or not next_line.strip())
        ):
            return True, 2
        return False, 0

    if 2 <= len(words) <= 10 and next_line is not None and len(next_line) > 60:
        return True, 2
    return False, 0


def _strip_trailing_page(text: str) -> str:
    """Drop a table-of-contents page number: "2 Linear Algebra 17" -> "2 Linear Algebra"."""
    words = text.split()
    if len(words) >= 3 and re.fullmatch(r"\d{1,4}", words[-1]) and re.search(r"[A-Za-z]", words[-2]):
        return " ".join(words[:-1])
    return text


def _toc_lines(lines: list[str]) -> set[int]:
    """Indices belonging to a table of contents, so it is never read aloud.

    A TOC row is a numbered or keyword row ending in a page number. Three or
    more in a row (blank lines allowed) is a contents list, not body text.
    """
    skip: set[int] = set()
    i = 0
    total = len(lines)
    while i < total:
        if not _TOC_ENTRY.match(_normalize_line(lines[i])):
            i += 1
            continue
        run: list[int] = []
        j = i
        while j < total:
            text = _normalize_line(lines[j])
            if not text:
                j += 1
                continue
            if not _TOC_ENTRY.match(text):
                break
            run.append(j)
            j += 1
        if len(run) >= 3:
            skip.update(run)
        i = max(j, i + 1)
    return skip


def _line_blocks(lines: list[str], *, pdf: bool) -> list[dict[str, Any]]:
    """Convert physical lines into paragraph/heading/bullet blocks."""
    blocks: list[dict[str, Any]] = []
    para: list[str] = []

    def flush() -> None:
        if not para:
            return
        text = " ".join(para).strip()
        if text:
            kind = "table" if pdf and re.search(r"\S {3,}\S", text) else "paragraph"
            blocks.append({"text": text, "kind": kind, "level": 0, "emphasis": []})
        para.clear()

    i = 0
    skip_toc = _toc_lines(lines) if pdf else set()
    while i < len(lines):
        if i in skip_toc:
            i += 1
            continue
        raw = lines[i]
        line = _normalize_line(raw)
        if not line:
            flush()
            i += 1
            continue
        if _PAGE_NUMBER.match(line):
            i += 1
            continue
        if _CAPTION.match(line) and len(line) < 240:
            flush()
            blocks.append({"text": line, "kind": "caption", "level": 0, "emphasis": []})
            i += 1
            continue
        if _REF_HEADING.match(line) or _NOTES_HEADING.match(line):
            flush()
            blocks.append({"text": line, "kind": "heading", "level": 1, "emphasis": []})
            i += 1
            continue
        prev = _normalize_line(lines[i - 1]) if i > 0 else None
        nxt = _normalize_line(lines[i + 1]) if i + 1 < len(lines) else None
        is_heading, level = _looks_like_heading(line, prev, nxt, pdf=pdf)
        if is_heading:
            flush()
            heading = _strip_trailing_page(line) if pdf else line
            if blocks and blocks[-1]["kind"] == "heading" and blocks[-1]["text"] == heading:
                i += 1
                continue
            blocks.append({"text": heading, "kind": "heading", "level": level, "emphasis": []})
            i += 1
            continue
        if _BULLET.match(line):
            flush()
            text = _BULLET.sub("", line, count=1).strip()
            # A wrapped bullet continues on the following non-empty line.
            j = i + 1
            while j < len(lines):
                follow = _normalize_line(lines[j])
                if not follow or _BULLET.match(follow) or _CAPTION.match(follow):
                    break
                lookahead = _normalize_line(lines[j + 1]) if j + 1 < len(lines) else None
                if _looks_like_heading(follow, text[-80:], lookahead, pdf=pdf)[0]:
                    break
                if follow.endswith("-") and re.match(r"^[a-z]", _normalize_line(lines[j + 1]) if j + 1 < len(lines) else "x"):
                    text = text[:-1] + follow
                else:
                    text = f"{text} {follow}"
                j += 1
            blocks.append({"text": text.strip(), "kind": "bullet", "level": 0, "emphasis": []})
            i = j
            continue
        para.append(line)
        # A paragraph ends when the line looks complete and the next line is
        # blank or a heading; otherwise it is a wrapped line.
        i += 1
    flush()
    return blocks


def _pdf_blocks(path: Path) -> list[dict[str, Any]]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    pages: list[list[str]] = []
    for page in reader.pages:
        try:
            text = page.extract_text() or ""
        except Exception as exc:  # pragma: no cover - depends on PDF
            log.warning("PDF page extraction failed: %s", exc)
            text = ""
        pages.append(text.splitlines())

    if not pages:
        return []

    # Running headers/footers: first 2 + last 2 lines repeated on many pages.
    counts: Counter[str] = Counter()
    for lines in pages:
        cleaned = [_normalize_line(x) for x in lines if _normalize_line(x)]
        candidates = cleaned[:2] + cleaned[-2:]
        for key in {_header_key(x) for x in candidates if len(x) < 120}:
            counts[key] += 1
    threshold = max(3, int(len(pages) * 0.35))
    repeated = {key for key, count in counts.items() if count >= threshold}

    all_lines: list[str] = []
    for lines in pages:
        kept: list[str] = []
        cleaned = [_normalize_line(x) for x in lines]
        nonempty = [idx for idx, val in enumerate(cleaned) if val]
        head = set(nonempty[:2])
        tail = set(nonempty[-2:])
        for idx, line in enumerate(cleaned):
            if not line:
                kept.append("")
                continue
            if idx in head or idx in tail:
                if _header_key(line) in repeated or _PAGE_NUMBER.match(line):
                    continue
            if _PAGE_NUMBER.match(line):
                continue
            kept.append(line)
        all_lines.extend(kept)
        all_lines.append("")

    # Running heads like "26 Linear Algebra" survive the filter above because
    # the title changes from chapter to chapter. They are always digit-prefixed
    # and their digit-stripped form repeats on many pages; a real heading such
    # as "2 Linear Algebra" has a different key ("# linear algebra"), so it is
    # kept.
    numbered_repeats: Counter[str] = Counter(
        _header_key(line)
        for line in all_lines
        if line and re.match(r"^\d{1,3}\s+\S", line)
    )
    all_lines = [
        line
        for line in all_lines
        if not (
            line
            and re.match(r"^\d{1,3}\s+\S", line)
            and numbered_repeats[_header_key(line)] >= 4
        )
    ]
    return _line_blocks(_dehyphenate(all_lines), pdf=True)


def _docx_blocks(path: Path) -> list[dict[str, Any]]:
    import docx

    document = docx.Document(str(path))
    blocks: list[dict[str, Any]] = []
    for para in document.paragraphs:
        text = (para.text or "").strip()
        if not text:
            continue
        style = (para.style.name or "").lower()
        emphasis: list[str] = []
        for run in para.runs:
            if (run.bold or run.italic) and run.text.strip():
                emphasis.append(run.text.strip())
        if style.startswith("heading"):
            match = re.search(r"(\d+)", style)
            blocks.append(
                {
                    "text": text,
                    "kind": "heading",
                    "level": int(match.group(1)) if match else 2,
                    "emphasis": [],
                }
            )
        elif style.startswith("list") or _BULLET.match(text):
            blocks.append(
                {
                    "text": _BULLET.sub("", text, count=1) if _BULLET.match(text) else text,
                    "kind": "bullet",
                    "level": 0,
                    "emphasis": emphasis,
                }
            )
        elif _CAPTION.match(text):
            blocks.append({"text": text, "kind": "caption", "level": 0, "emphasis": []})
        else:
            blocks.append({"text": text, "kind": "paragraph", "level": 0, "emphasis": emphasis})
    return blocks


def _markdown_emphasis(text: str) -> tuple[str, list[str]]:
    terms: list[str] = []
    for pattern in (r"\*\*(.+?)\*\*", r"__(.+?)__", r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"(?<!_)_(?!_)(.+?)(?<!_)_(?!_)"):
        for match in re.finditer(pattern, text):
            value = match.group(1).strip()
            if value:
                terms.append(value)
        text = re.sub(pattern, r"\1", text)
    return text, terms


def _markdown_blocks(text: str) -> list[dict[str, Any]]:
    """Markdown with hard-wrapped lines joined into real paragraphs.

    Text pasted from a PDF keeps its line breaks mid-sentence. Treating each
    line as a paragraph would wreck sentence chunking, so consecutive lines are
    merged until a blank line or a structural element ends the block.
    """
    blocks: list[dict[str, Any]] = []
    in_code = False
    para: list[str] = []
    para_terms: list[str] = []
    bullet: dict[str, Any] | None = None

    def flush_para() -> None:
        nonlocal para, para_terms
        if not para:
            return
        body = " ".join(para).strip()
        if body:
            blocks.append(
                {
                    "text": body,
                    "kind": "paragraph",
                    "level": 0,
                    "emphasis": [t for t in para_terms if t.lower() in body.lower()],
                }
            )
        para, para_terms = [], []

    def flush_bullet() -> None:
        nonlocal bullet
        if bullet is None:
            return
        body = " ".join(bullet["lines"]).strip()
        if body:
            blocks.append(
                {
                    "text": body,
                    "kind": "bullet",
                    "level": 0,
                    "emphasis": [t for t in bullet["terms"] if t.lower() in body.lower()],
                }
            )
        bullet = None

    for raw in text.splitlines():
        line = raw.rstrip()
        if line.strip().startswith("```"):
            in_code = not in_code
            flush_para()
            flush_bullet()
            continue
        if in_code:
            continue
        stripped = line.strip()
        if not stripped:
            flush_para()
            flush_bullet()
            continue

        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            flush_para()
            flush_bullet()
            title, terms = _markdown_emphasis(heading.group(2).strip())
            blocks.append(
                {"text": title, "kind": "heading", "level": len(heading.group(1)), "emphasis": terms}
            )
            continue

        if _CAPTION.match(stripped):
            flush_para()
            flush_bullet()
            blocks.append({"text": stripped, "kind": "caption", "level": 0, "emphasis": []})
            continue

        if _BULLET.match(stripped):
            flush_para()
            flush_bullet()
            body, terms = _markdown_emphasis(_BULLET.sub("", stripped, count=1))
            bullet = {"lines": [body.strip()], "terms": list(terms)}
            continue

        if bullet is not None:
            # A wrapped bullet continues until a blank line or a new element.
            body, terms = _markdown_emphasis(stripped)
            bullet["lines"].append(body.strip())
            bullet["terms"].extend(terms)
            continue

        body, terms = _markdown_emphasis(stripped)
        para.append(body.strip())
        para_terms.extend(terms)

    flush_para()
    flush_bullet()
    return blocks


def _text_blocks(text: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    return _line_blocks(lines, pdf=False)


def extract(path: Path) -> dict[str, Any]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        blocks = _pdf_blocks(path)
    elif suffix == ".docx":
        blocks = _docx_blocks(path)
    elif suffix in (".md", ".markdown"):
        blocks = _markdown_blocks(path.read_text(encoding="utf-8", errors="replace"))
    else:
        blocks = _text_blocks(path.read_text(encoding="utf-8", errors="replace"))
    title = next((b["text"] for b in blocks if b["kind"] == "heading"), path.stem)
    return {"title": title[:180], "blocks": blocks}


def extract_text(text: str, title: str = "Pasted text") -> dict[str, Any]:
    blocks = _markdown_blocks(text) if re.search(r"^#{1,6}\s", text, re.M) else _text_blocks(text)
    return {"title": title[:180], "blocks": blocks}

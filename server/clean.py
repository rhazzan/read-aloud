"""Cleaning rules applied to extracted blocks before chunking."""
from __future__ import annotations

import re
from typing import Any

_CITATION = re.compile(r"\[\s*\d+(?:\s*[,–-]\s*\d+)*\s*\]")
_SUPERSCRIPT = re.compile(r"\^\s*\[?\d+\]?|\u00b9\u00b2\u00b3|[\u2070-\u209f]+")
_URL = re.compile(r"https?://\S+|www\.\S+|\bdoi:\s*\S+", re.I)
_MULTISPACE = re.compile(r"[ \t\u00a0]+")
_ELLIPSIS_DOTS = re.compile(r"\.{4,}")
_REF = re.compile(r"^(references|bibliography|works cited|literature cited|further reading)$", re.I)
_NOTES = re.compile(r"^(notes|footnotes|endnotes)$", re.I)
_FOOTNOTE_LINE = re.compile(r"^\s*\d{1,3}\s+\S{20,}")


def _normalize_text(text: str) -> str:
    text = (
        text.replace("\u00ad", "")
        .replace("\ufffd", "")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\ufb01", "fi")
        .replace("\ufb02", "fl")
        .replace("\ufb00", "ff")
        .replace("\ufb03", "ffi")
        .replace("\ufb04", "ffl")
    )
    text = _CITATION.sub("", text)
    text = _SUPERSCRIPT.sub("", text)
    text = _URL.sub("", text)
    text = _ELLIPSIS_DOTS.sub("…", text)
    text = _MULTISPACE.sub(" ", text)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    return text.strip()


def clean_blocks(blocks: list[dict[str, Any]], skip: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    skipping_section = False
    skip_level = 99

    for block in blocks:
        kind = block.get("kind", "paragraph")
        level = int(block.get("level") or 0)
        text = _normalize_text(str(block.get("text") or ""))
        if not text:
            continue

        if kind == "heading":
            if skipping_section:
                if level <= skip_level:
                    skipping_section = False
                else:
                    continue
            if skip.get("references") and _REF.match(text):
                skipping_section, skip_level = True, level
                continue
            if skip.get("footnotes") and _NOTES.match(text):
                skipping_section, skip_level = True, level
                continue
        elif skipping_section:
            continue

        if kind == "caption" and skip.get("captions"):
            continue
        if kind == "table" and skip.get("tables"):
            continue
        if kind == "paragraph" and skip.get("footnotes") and _FOOTNOTE_LINE.match(text) and len(text) < 260:
            # Conservative: a numeric margin note, not a numbered list item
            # (bullets were already classified separately).
            continue

        if kind == "heading":
            text = text.rstrip(":").strip()
        emphasis = [
            term for term in (block.get("emphasis") or [])
            if term and term.lower() in text.lower()
        ]
        out.append({"text": text, "kind": kind, "level": level, "emphasis": emphasis})

    # Drop a dangling section heading with no content after it.
    cleaned: list[dict[str, Any]] = []
    for i, block in enumerate(out):
        if block["kind"] == "heading" and i == len(out) - 1:
            continue
        cleaned.append(block)
    return cleaned


_WARNING_WORDS = (
    "important",
    "note that",
    "remember",
    "warning",
    "caution",
    "do not",
    "never",
    "always",
    "key point",
    "exam tip",
    "common mistake",
)
_DEFINITION_MARKERS = (
    " is defined as ",
    " refers to ",
    " is called ",
    " means ",
    " is known as ",
    " is the process of ",
    " can be defined as ",
    " definition:",
)


def classify(text: str, kind: str) -> dict[str, Any]:
    """Cheap, local delivery flags. No model required."""
    lowered = f" {text.lower()} "
    is_heading = kind == "heading"
    is_bullet = kind == "bullet"
    is_question = text.rstrip().endswith("?")
    is_warning = any(word in lowered for word in _WARNING_WORDS)
    is_definition = any(marker in lowered for marker in _DEFINITION_MARKERS) or lowered.startswith(
        ("definition:", "definition ")
    )
    return {
        "heading": is_heading,
        "bullet": is_bullet,
        "question": is_question,
        "warning": is_warning,
        "definition": is_definition,
    }

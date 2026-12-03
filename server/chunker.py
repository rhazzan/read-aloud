"""Sentence splitting, pronunciation, and 1-3 sentence chunking."""
from __future__ import annotations

import re
from typing import Any

from .clean import classify
from .speakable import speakable

# Protect these while splitting so a period inside them is not a sentence end.
_PROTECT = [
    r"e\.g\.", r"i\.e\.", r"et al\.", r"vs\.", r"etc\.", r"cf\.", r"approx\.",
    r"No\.", r"Nos\.", r"Fig\.", r"Figs\.", r"Eq\.", r"Eqs\.", r"Ch\.", r"Sec\.",
    r"Vol\.", r"pp?\.", r"Dr\.", r"Mr\.", r"Mrs\.", r"Ms\.", r"Prof\.", r"St\.",
    r"Inc\.", r"Ltd\.", r"Co\.", r"Jr\.", r"Sr\.", r"U\.S\.", r"U\.K\.", r"a\.m\.", r"p\.m\.",
    r"\b[A-Z]\.\s?(?=[A-Z][a-z])",  # initials, e.g. A. Smith
]
_PROTECT_RE = re.compile("|".join(_PROTECT))
_SENT_END = re.compile(r"(?<=[.!?])[\"'”’)\]]*\s+(?=[\"'“‘(\[]?[A-Z0-9])")
_TRIM = re.compile(r"^[\s\"'“”‘’(\[]+|[\s\"'“”‘’)\]]+$")


def _mask(text: str) -> tuple[str, dict[str, str]]:
    store: dict[str, str] = {}

    def repl(match: re.Match) -> str:
        key = f"\uE000{len(store)}\uE001"
        store[key] = match.group(0)
        return key

    return _PROTECT_RE.sub(repl, text), store


def _unmask(text: str, store: dict[str, str]) -> str:
    for key, value in store.items():
        text = text.replace(key, value)
    return text


def split_sentences(text: str) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    masked, store = _mask(text)
    parts = _SENT_END.split(masked)
    out: list[str] = []
    for part in parts:
        part = _unmask(part, store).strip()
        if not part:
            continue
        # Semicolons inside a very long sentence make better breath groups.
        if len(part) > 320 and ";" in part:
            pieces = [p.strip() for p in part.split(";") if p.strip()]
            out.extend(p if p.endswith((".", "!", "?", "…")) else p + "." for p in pieces)
        else:
            out.append(part)
    return out


def apply_pronunciation(text: str, entries: dict[str, str]) -> str:
    if not entries:
        return text
    out = text
    for word in sorted(entries, key=len, reverse=True):
        say = entries[word]
        if not word.strip() or not say.strip():
            continue
        if re.fullmatch(r"[\w' -]+", word):
            out = re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", say, out, flags=re.I)
        else:
            out = out.replace(word, say)
    return out


def _section_index(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sections = [{"i": 0, "title": "Beginning", "sentence_start": 0, "level": 0}]
    n = 0
    for block in blocks:
        if block["kind"] == "heading":
            sections.append(
                {
                    "i": len(sections),
                    "title": block["text"][:120],
                    "sentence_start": n,
                    "level": int(block.get("level") or 1),
                }
            )
        n += max(1, len(split_sentences(block["text"])))
    return sections


def build_document(
    title: str,
    blocks: list[dict[str, Any]],
    *,
    pronunciation: dict[str, str] | None = None,
    source: str = "text",
) -> dict[str, Any]:
    pronunciation = pronunciation or {}
    sentences: list[dict[str, Any]] = []
    sections = [{"i": 0, "title": "Beginning", "sentence_start": 0, "level": 0}]
    section = 0
    prev_para_end = True

    for para_index, block in enumerate(blocks):
        kind = block["kind"]
        if kind == "heading":
            sections.append(
                {
                    "i": len(sections),
                    "title": block["text"][:120],
                    "sentence_start": len(sentences),
                    "level": int(block.get("level") or 1),
                }
            )
            section = len(sections) - 1
        emphasis = [term.lower() for term in block.get("emphasis", [])]
        text_parts = split_sentences(block["text"])
        for pos, raw in enumerate(text_parts):
            spoken = apply_pronunciation(speakable(raw), pronunciation)
            flags = classify(raw, kind)
            if emphasis and any(term in raw.lower() for term in emphasis):
                flags["emphasis"] = True
            if any(term in raw.lower() for term in emphasis):
                flags["key_term"] = True
            sentences.append(
                {
                    "i": len(sentences),
                    "text": raw,
                    "speak": spoken,
                    "para": para_index,
                    "kind": kind,
                    "flags": flags,
                    "section": section,
                    "first_in_para": pos == 0,
                }
            )
        prev_para_end = True

    chunks: list[dict[str, Any]] = []
    current: list[dict[str, Any]] = []

    def flush() -> None:
        nonlocal current
        if not current:
            return
        first = current[0]
        kind = "heading" if any(s["kind"] == "heading" for s in current) else first["kind"]
        flags: dict[str, Any] = {}
        for sentence in current:
            for key, value in sentence["flags"].items():
                if value:
                    flags[key] = True
        chunks.append(
            {
                "i": len(chunks),
                "sentence_ids": [s["i"] for s in current],
                "text": " ".join(s["speak"] for s in current),
                "raw": " ".join(s["text"] for s in current),
                "kind": kind,
                "para": first["para"],
                "section": first["section"],
                "first_in_para": first["first_in_para"],
                "flags": flags,
                "chars": [max(1, len(s["speak"])) for s in current],
            }
        )
        current = []

    for sentence in sentences:
        solo = sentence["kind"] == "heading" or sentence["flags"].get("bullet") or sentence["flags"].get("definition")
        if solo:
            flush()
            current = [sentence]
            flush()
            continue
        if current and (
            len(current) >= 3
            or sum(len(s["speak"]) for s in current) + len(sentence["speak"]) > 300
            or current[-1]["para"] != sentence["para"]
            or current[-1]["kind"] != sentence["kind"]
        ):
            flush()
        current.append(sentence)
        if sentence["text"].rstrip().endswith((".", "!", "?")) and len(current) >= 2:
            # Prefer ending a chunk on a complete sentence rather than
            # spilling a trailing clause into the next one.
            if sum(len(s["speak"]) for s in current) >= 150:
                flush()
    flush()

    return {
        "title": title,
        "source": source,
        "sections": sections,
        "sentences": sentences,
        "chunks": chunks,
        "position": 0,
        "bookmarks": [],
    }


def chunk_index_for_sentence(document: dict[str, Any], sentence_index: int) -> int:
    for chunk in document.get("chunks", []):
        if sentence_index in chunk.get("sentence_ids", []):
            return int(chunk["i"])
    return 0

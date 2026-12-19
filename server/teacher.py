"""The teacher: short spoken explanations of the sentence being read.

The reader turns text into speech but does not explain it. This module supplies
the missing half: given one sentence and the passage around it, it asks a free
OpenRouter model for a plain-language explanation and hands the result back as
a normal audio unit, so the existing queue, cache and pause padding all work.

Nothing here teaches beyond the page. When the model cannot justify a claim
from the passage it is told to say so rather than invent a reason.
"""
from __future__ import annotations

import re
import time
from typing import Any, Optional

from . import llm
from .config import load_config
from .log import get_logger
from .store import load as load_document

log = get_logger("readaloud.teacher")

# Order matters: this is the ladder a stuck student climbs.
STYLES: list[dict[str, str]] = [
    {"id": "explain", "label": "Explain", "hint": "What it means and why it matters"},
    {"id": "simpler", "label": "Simpler", "hint": "Everyday words and one analogy"},
    {"id": "example", "label": "Example", "hint": "One concrete case"},
    {"id": "steps", "label": "Steps", "hint": "Break it into two or three steps"},
]

MAX_CACHE_ENTRIES = 400

# The study guide explains the book in parts, not one sentence at a time.
LECTURE_STYLE = "walkthrough"
MAX_PART_CHARS = 1600
MIN_PART_SENTENCES = 2


def _save_entry(doc_id: str, key: str, entry: dict[str, Any]) -> None:
    cache = llm.load_cache(doc_id)
    cache[key] = entry
    if len(cache) > MAX_CACHE_ENTRIES:
        oldest = sorted(
            cache.items(), key=lambda kv: float((kv[1] or {}).get("created") or 0)
        )
        for stale_key, _ in oldest[: len(cache) - MAX_CACHE_ENTRIES]:
            cache.pop(stale_key, None)
    llm.save_cache(doc_id, cache)


def _section_titles(document: dict[str, Any]) -> dict[int, str]:
    """Headings that are safe to show as part titles.

    Extraction splits some headings across lines, leaving fragments like
    "RULE NO" or "You either" that repeat for half the book. A fragment is
    worse than quoting the part's opening words, so only well-formed headings
    survive here.
    """
    titles: dict[int, str] = {}
    for section in document.get("sections") or []:
        try:
            start = int(section.get("sentence_start", -1))
        except Exception:
            continue
        title = str(section.get("title") or "").strip()
        if not title or title.lower() == "beginning":
            continue
        looks_complete = len(title) >= 14 or len(title.split()) >= 3
        if not looks_complete:
            continue
        titles[start] = title
    return titles


def _part(index: int, title: str, start: int, end: int, text: str) -> dict[str, Any]:
    return {
        "index": index,
        "title": title or _title_from_text(text),
        "sentence_start": start,
        "sentence_end": end,
        "text": text,
        "words": len(text.split()),
    }


def _title_from_text(text: str) -> str:
    """A short, readable label for a part that has no usable section heading.

    Layout extraction splits some headings across lines, and long sections
    repeat one heading for dozens of pages, so quoting the part's own opening
    words is clearer than showing six cards all called "Watch them want to
    defend".
    """
    flat = " ".join(text.split())
    if not flat:
        return "The book"
    # Contact lines and URLs make poor labels.
    words = [w for w in flat.split() if "@" not in w and "http" not in w.lower()]
    flat = " ".join(words) or flat
    first = re.split(r"(?<=[.!?])\s", flat, maxsplit=1)[0]
    first = first.strip(" \t\"'“”‘’•-–—>→➔*#|")
    if len(first) > 62:
        cut = first.rfind(" ", 0, 62)
        first = (first[: cut if cut > 20 else 62]).rstrip(" ,;:-—") + "…"
    if len(first) < 4:
        first = " ".join(flat.split()[:9])
    return first[:70] or "The book"


def _parts(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Split the book into lecture-sized parts, following section boundaries."""
    sentences = document.get("sentences") or []
    titles = _section_titles(document)
    parts: list[dict[str, Any]] = []
    buffer: list[str] = []
    start: Optional[int] = None
    end: Optional[int] = None

    for position, sentence in enumerate(sentences):
        text = str(sentence.get("text") or "").strip()
        if not text:
            continue
        try:
            index = int(sentence.get("i", position))
        except Exception:
            index = position
        if start is None:
            start = index
        end = index
        buffer.append(text)
        joined = " ".join(buffer)
        if len(joined) >= MAX_PART_CHARS and len(buffer) >= MIN_PART_SENTENCES:
            parts.append(_part(len(parts), titles.get(start, ""), start, end, joined))
            buffer, start, end = [], None, None

    if buffer:
        joined = " ".join(buffer)
        if parts and len(joined) < 220 and len(buffer) < MIN_PART_SENTENCES:
            previous = parts[-1]
            previous["text"] = f"{previous['text']} {joined}".strip()
            previous["sentence_end"] = end
            previous["words"] = len(previous["text"].split())
        else:
            parts.append(_part(len(parts), titles.get(start, ""), start, end, joined))
    return parts


def _load_for_guide(doc_id: str) -> dict[str, Any]:
    document = _load(doc_id)
    if not document:
        raise llm.LLMError("Document not found.", code=404)
    cfg = load_config()
    teacher = cfg.get("teacher") or {}
    if not bool(teacher.get("enabled", True)):
        raise llm.LLMError(
            "The teacher is turned off. Turn it on in Settings → Teacher.", code=409
        )
    return document


def outline(doc_id: str) -> dict[str, Any]:
    """The whole-book study guide: parts plus whether each is already explained."""
    document = _load_for_guide(doc_id)
    model = llm._model(load_config())
    cache = llm.load_cache(doc_id)
    rows: list[dict[str, Any]] = []
    writers: list[str] = []
    for part in _parts(document):
        key = llm.lecture_key(part["text"], LECTURE_STYLE)
        entry = cache.get(key) if isinstance(cache.get(key), dict) else None
        explained = str((entry or {}).get("text") or "").strip()
        if explained and entry.get("model"):
            writers.append(str(entry["model"]))
        rows.append(
            {
                **part,
                "key": key,
                "cached": bool(explained),
                "explanation": explained,
                "model": str((entry or {}).get("model") or ""),
            }
        )
    # Report who actually wrote what is already on screen, not the picker.
    return {
        "parts": rows,
        "count": len(rows),
        "model": writers[0] if writers else model,
        "style": LECTURE_STYLE,
    }


def lecture(doc_id: str, part_index: int, *, force: bool = False) -> dict[str, Any]:
    """Explain one whole part of the book, as a teacher walking through it."""
    document = _load_for_guide(doc_id)
    parts = _parts(document)
    if not parts:
        raise llm.LLMError("This document has nothing to teach yet.", code=400)
    index = max(0, min(int(part_index), len(parts) - 1))
    part = parts[index]
    model = llm._model(load_config())
    key = llm.lecture_key(part["text"], LECTURE_STYLE)
    cache = llm.load_cache(doc_id)
    entry = cache.get(key)
    if not force and isinstance(entry, dict) and str(entry.get("text") or "").strip():
        log.info("lecture cache hit %s:part %s", doc_id, index)
        return {
            "text": entry["text"],
            "model": entry.get("model") or model,
            "style": LECTURE_STYLE,
            "cached": True,
            "key": key,
            "part_index": index,
            "title": part["title"],
            "sentence_start": part["sentence_start"],
            "sentence_end": part["sentence_end"],
            "audio_key": _audio_key(entry["text"]),
        }

    started = time.time()
    result = llm.explain(part["text"], heading=part["title"], style=LECTURE_STYLE, model=model)
    took = round(time.time() - started, 1)
    log.info(
        "lectured %s:part %s (%s words) with %s in %ss",
        doc_id, index, part["words"], result["model"], took,
    )
    _save_entry(
        doc_id,
        key,
        {
            "text": result["text"],
            "model": result["model"],
            "style": LECTURE_STYLE,
            "sentence_index": part["sentence_start"],
            "part_index": index,
            "created": time.time(),
        },
    )
    return {
        "text": result["text"],
        "model": result["model"],
        "style": LECTURE_STYLE,
        "cached": False,
        "took_s": took,
        "key": key,
        "part_index": index,
        "title": part["title"],
        "sentence_start": part["sentence_start"],
        "sentence_end": part["sentence_end"],
        "audio_key": _audio_key(result["text"]),
    }



def status() -> dict[str, Any]:
    """Everything the UI needs to render the teacher without guessing."""
    cfg = load_config()
    teacher = cfg.get("teacher") or {}
    payload = llm.readiness()
    payload.update(
        {
            "aside_speed": round(float(teacher.get("aside_speed") or 0.94), 2),
            "voice_id": str(teacher.get("voice_id") or ""),
            "styles": STYLES,
            "enabled": bool(teacher.get("enabled", True)),
        }
    )
    return payload


def _load(doc_id: str) -> Optional[dict[str, Any]]:
    """Load a document, treating a malformed id as 'not found'."""
    try:
        return load_document(doc_id)
    except ValueError:
        return None


def _section_title(document: dict[str, Any], sentence_index: int) -> str:
    title = ""
    for section in document.get("sections", []):
        try:
            start = int(section.get("sentence_start", 0))
        except Exception:
            continue
        if start <= sentence_index:
            candidate = str(section.get("title") or "").strip()
            if candidate and candidate.lower() != "beginning":
                title = candidate
    return title


def _passage(document: dict[str, Any], sentence_index: int, before: int, after: int) -> str:
    sentences = document.get("sentences") or []
    if not sentences:
        return ""
    left = max(0, sentence_index - max(0, before))
    right = min(len(sentences), sentence_index + max(0, after) + 1)
    parts: list[str] = []
    for pos in range(left, right):
        if pos == sentence_index:
            continue
        text = str(sentences[pos].get("text") or "").strip()
        if text:
            parts.append(text)
    passage = " ".join(parts)
    if len(passage) > 900:
        passage = passage[-900:]
    return passage


def context(document: dict[str, Any], sentence_index: int) -> dict[str, Any]:
    """The sentence, its heading and its neighbours — what a tutor would see."""
    cfg = load_config()
    teacher = cfg.get("teacher") or {}
    sentences = document.get("sentences") or []
    if not sentences:
        raise llm.LLMError("This document has no sentences to explain.", code=400)
    index = max(0, min(int(sentence_index), len(sentences) - 1))
    return {
        "index": index,
        "sentence": str(sentences[index].get("text") or "").strip(),
        "heading": _section_title(document, index),
        "passage": _passage(
            document,
            index,
            int(teacher.get("context_before") or 2),
            int(teacher.get("context_after") or 1),
        ),
    }


def aside_unit(text: str, *, plan_speed: Optional[float] = None) -> dict[str, Any]:
    """Wrap explanation text as a pseudo playback unit for the audio engine.

    It has the same shape as a book unit, so `engine.key_for`, the single-worker
    queue and the WAV cache work unchanged. The longer tail gives the teacher a
    beat to breathe before the book starts again.
    """
    cfg = load_config()
    speed = float(plan_speed if plan_speed is not None else (cfg.get("teacher") or {}).get("aside_speed") or 0.94)
    return {
        "mode": "aside",
        "i": 0,
        "sentence_ids": [],
        "tts_text": (text or "").strip(),
        "raw": (text or "").strip(),
        "kind": "aside",
        "para": -1,
        "section": -1,
        "first_in_para": True,
        "flags": {"aside": True},
        "plan": {
            "speed": max(0.7, min(1.2, speed)),
            "pre_ms": 250,
            "post_ms": 550,
            "pause_after": 300,
        },
    }


def explain(
    doc_id: str,
    sentence_index: int,
    *,
    style: str = "explain",
    force: bool = False,
) -> dict[str, Any]:
    """Return the explanation text plus the key its audio is cached under."""
    document = _load(doc_id)
    if not document:
        raise llm.LLMError("Document not found.", code=404)
    cfg = load_config()
    teacher = cfg.get("teacher") or {}
    if not bool(teacher.get("enabled", True)):
        raise llm.LLMError(
            "The teacher is turned off. Turn it on in Settings → Teacher.", code=409
        )
    wanted = style if style in {row["id"] for row in STYLES} else "explain"
    ctx = context(document, sentence_index)
    if not ctx["sentence"]:
        raise llm.LLMError("There is nothing to explain on this line.", code=400)

    model = llm._model(cfg)  # noqa: SLF001 - same package, single source of truth
    explain_key = llm.cache_key(ctx["sentence"], wanted, model)
    cache = llm.load_cache(doc_id)
    entry = cache.get(explain_key) if not force else None
    if isinstance(entry, dict) and str(entry.get("text") or "").strip():
        log.info(
            "explanation cache hit %s:%s (%s)",
            doc_id, explain_key[:8], wanted,
        )
        return {
            "text": entry["text"],
            "model": entry.get("model") or model,
            "style": wanted,
            "cached": True,
            "key": explain_key,
            "sentence_index": ctx["index"],
            "sentence": ctx["sentence"],
            "heading": ctx["heading"],
            "audio_key": _audio_key(entry["text"]),
        }

    started = time.time()
    result = llm.explain(
        ctx["sentence"],
        context=ctx["passage"],
        heading=ctx["heading"],
        style=wanted,
        model=model,
    )
    took = round(time.time() - started, 1)
    log.info(
        "explained %s:%s (%s) with %s in %ss",
        doc_id, explain_key[:8], wanted, result["model"], took,
    )

    cache[explain_key] = {
        "text": result["text"],
        "model": result["model"],
        "style": wanted,
        "sentence_index": ctx["index"],
        "created": time.time(),
    }
    _save_entry(doc_id, explain_key, cache[explain_key])

    return {
        "text": result["text"],
        "model": result["model"],
        "style": wanted,
        "cached": False,
        "took_s": took,
        "key": explain_key,
        "sentence_index": ctx["index"],
        "sentence": ctx["sentence"],
        "heading": ctx["heading"],
        "audio_key": _audio_key(result["text"]),
    }


def text_for(doc_id: str, explain_key: str) -> str:
    """The cached explanation whose audio is being requested."""
    entry = (llm.load_cache(doc_id) or {}).get(explain_key)
    if not isinstance(entry, dict) or not str(entry.get("text") or "").strip():
        raise llm.LLMError(
            "That explanation is no longer saved. Ask for it again.", code=404
        )
    return str(entry["text"])


def _audio_key(text: str) -> str:
    """The key the audio engine will store this text under."""
    from .audio import engine

    return engine.key_for(aside_unit(text))


def list_cached(doc_id: str) -> dict[str, Any]:
    cache = llm.load_cache(doc_id)
    rows = [
        {
            "key": key,
            "style": (value or {}).get("style"),
            "sentence_index": (value or {}).get("sentence_index"),
            "preview": str((value or {}).get("text") or "")[:120],
        }
        for key, value in cache.items()
        if isinstance(value, dict)
    ]
    rows.sort(key=lambda row: (row.get("sentence_index") or 0))
    return {"count": len(rows), "explanations": rows}

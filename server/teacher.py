"""The teacher: short spoken explanations of the sentence being read.

The reader turns text into speech but does not explain it. This module supplies
the missing half: given one sentence and the passage around it, it asks a free
OpenRouter model for a plain-language explanation and hands the result back as
a normal audio unit, so the existing queue, cache and pause padding all work.

Nothing here teaches beyond the page. When the model cannot justify a claim
from the passage it is told to say so rather than invent a reason.
"""
from __future__ import annotations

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
    if len(cache) > MAX_CACHE_ENTRIES:
        oldest = sorted(
            cache.items(), key=lambda kv: float((kv[1] or {}).get("created") or 0)
        )
        for stale_key, _ in oldest[: len(cache) - MAX_CACHE_ENTRIES]:
            cache.pop(stale_key, None)
    llm.save_cache(doc_id, cache)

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

"""Turn chunks into a delivery plan: speed, pauses, emphasis and repeats.

Everything here is emulation on top of the engine's real `speed` parameter.
OmniVoice on this install has no emotion/exaggeration input, so the plan uses
three honest levers: speed, punctuation, and silence inserted between chunks.
"""
from __future__ import annotations

import hashlib
import random
from typing import Any

from .config import load_presets


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _rng(*parts: Any) -> random.Random:
    digest = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()
    return random.Random(int(digest[:16], 16))


def comma_text(text: str, comma_ms: int) -> str:
    """Comma pause is emulated with punctuation, not generated silence.

    A long comma pause becomes ", …" which the engine renders as a beat; a
    short one leaves the comma alone. Ellipses are only added when the text
    already has commas, so ordinary prose is untouched.
    """
    if comma_ms >= 220:
        return text.replace(", ", ", … ")
    return text


def _preset_for(cfg: dict[str, Any]) -> dict[str, Any]:
    presets = load_presets()
    name = str(cfg.get("delivery", {}).get("preset") or "teacher")
    preset = dict(presets.get(name) or presets["teacher"])
    preset.setdefault("definition_speed", 0.9)
    preset.setdefault("emphasis_speed", 0.93)
    preset.setdefault("label", name.title())
    return preset


def apply_preset(cfg: dict[str, Any], preset: dict[str, Any]) -> dict[str, Any]:
    """Copy a preset's editable values into config (used by the UI)."""
    delivery = cfg.setdefault("delivery", {})
    pauses = cfg.setdefault("pauses", {})
    scale = float(preset.get("pause_scale", 1.0))
    delivery["base_speed"] = float(preset.get("base_speed", delivery.get("base_speed", 0.96)))
    delivery["expressiveness"] = float(preset.get("expressiveness", delivery.get("expressiveness", 0.45)))
    delivery["variation_enabled"] = bool(preset.get("variation_enabled", True))
    delivery["emphasis_strength"] = float(preset.get("emphasis_strength", 0.08))
    pauses["sentence_ms"] = int(float(preset.get("sentence_pause_ms", 340)) * scale)
    pauses["paragraph_ms"] = int(float(preset.get("paragraph_pause_ms", 720)) * scale)
    pauses["heading_before_ms"] = int(float(preset.get("heading_before_ms", 800)) * scale)
    pauses["heading_after_ms"] = int(float(preset.get("heading_after_ms", 600)) * scale)
    pauses["bullet_ms"] = int(float(preset.get("bullet_pause_ms", 240)) * scale)
    return cfg


def _plan_one(
    unit: dict[str, Any],
    *,
    cfg: dict[str, Any],
    preset: dict[str, Any],
    doc_id: str,
    mode: str,
    is_last: bool,
) -> dict[str, Any]:
    delivery = cfg.get("delivery", {})
    pauses = cfg.get("pauses", {})
    express = _clamp(float(delivery.get("expressiveness", 0.45)), 0.0, 1.0)
    base = float(delivery.get("base_speed", 0.96))
    emphasis = float(delivery.get("emphasis_strength", 0.08)) * (0.6 + 0.8 * express)
    tags: list[str] = []
    speed = base

    kind = unit.get("kind")
    flags = unit.get("flags") or {}
    text = unit.get("tts_text") or ""
    length = len(text)

    pre_ms = 0
    post_ms = int(pauses.get("sentence_ms", 320))

    if kind == "heading":
        pre_ms = int(pauses.get("heading_before_ms", 750))
        post_ms = int(pauses.get("heading_after_ms", 550))
        speed *= 0.94
        tags.append("heading")

    if flags.get("definition"):
        speed = float(preset.get("definition_speed", 0.9))
        tags.append("definition")

    if flags.get("bullet"):
        post_ms = int(pauses.get("bullet_ms", 220))
        tags.append("bullet")

    if flags.get("question"):
        speed *= 1 + float(delivery.get("question_lift", 0.04))
        tags.append("question")

    if flags.get("warning") or flags.get("emphasis") or flags.get("key_term"):
        speed *= 1 - emphasis
        post_ms += int(90 * (0.5 + express))
        tags.append("emphasis")

    if length > 180:
        speed *= 1 - float(delivery.get("long_sentence_speedup", 0.03))
        tags.append("long")
    elif length < 60 and kind != "heading":
        speed *= 1.01

    # The end of a paragraph deserves a real beat.
    if unit.get("para_end") or (is_last and mode == "full"):
        post_ms = max(post_ms, int(pauses.get("paragraph_ms", 700)))

    if mode == "skim":
        post_ms = int(post_ms * 0.75)

    # Study mode repeats a definition once, at a slightly slower pace.
    repeat = bool(cfg.get("modes", {}).get("study") and flags.get("definition"))
    if repeat:
        speed *= 0.96
        post_ms += 260
        tags.append("repeat")

    # Controlled variation. Deterministic per document+unit so a replay or an
    # export sounds exactly like what you heard.
    if delivery.get("variation_enabled", True) and express > 0:
        rng = _rng(doc_id, mode, unit.get("i"), text[:40])
        speed_jitter = float(delivery.get("speed_jitter_pct", 5)) / 100.0 * express
        pause_jitter = float(delivery.get("pause_jitter_pct", 18)) / 100.0 * express
        speed *= 1 + rng.uniform(-speed_jitter, speed_jitter)
        pre_ms = int(pre_ms * (1 + rng.uniform(-pause_jitter, pause_jitter)))
        post_ms = int(post_ms * (1 + rng.uniform(-pause_jitter, pause_jitter)))
        tags.append("varied")

    speed = _clamp(speed, 0.6, 1.4)
    return {
        "speed": round(speed, 3),
        "pre_ms": max(0, pre_ms),
        "post_ms": max(0, post_ms),
        "repeat": repeat,
        "tags": tags,
    }


def _units_from_chunks(document: dict[str, Any]) -> list[dict[str, Any]]:
    sentences = document.get("sentences", [])
    next_para: dict[int, int] = {}
    for chunk in document.get("chunks", []):
        next_para[chunk["i"]] = chunk["para"]
    units = []
    for chunk in document.get("chunks", []):
        sentence_ids = chunk.get("sentence_ids", [])
        para_end = True
        if sentence_ids:
            para = sentences[sentence_ids[-1]]["para"] if sentence_ids[-1] < len(sentences) else -1
            later = [
                s for s in sentences[sentence_ids[-1] + 1:]
                if s["kind"] != "heading"
            ]
            para_end = not later or later[0]["para"] != para
        units.append(
            {
                "i": chunk["i"],
                "sentence_ids": sentence_ids,
                "text": chunk["text"],
                "raw": chunk.get("raw", chunk["text"]),
                "kind": chunk.get("kind"),
                "flags": chunk.get("flags") or {},
                "para": chunk.get("para"),
                "section": chunk.get("section"),
                "first_in_para": chunk.get("first_in_para"),
                "para_end": para_end,
                "chars": chunk.get("chars") or [],
            }
        )
    return units


def _units_for_skim(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Headings plus the first sentence of every paragraph."""
    units: list[dict[str, Any]] = []
    sentences = document.get("sentences", [])
    for sentence in sentences:
        if sentence["kind"] == "heading":
            pass
        elif not sentence.get("first_in_para"):
            continue
        # Do not skim a one-word paragraph remnant.
        if len(sentence["speak"].split()) < 3 and sentence["kind"] != "heading":
            continue
        units.append(
            {
                "i": len(units),
                "sentence_ids": [sentence["i"]],
                "text": sentence["speak"],
                "raw": sentence["text"],
                "kind": sentence["kind"],
                "flags": sentence["flags"],
                "para": sentence["para"],
                "section": sentence["section"],
                "first_in_para": True,
                "para_end": True,
                "chars": [max(1, len(sentence["speak"]))],
            }
        )
    return units


def build_playback(
    document: dict[str, Any],
    cfg: dict[str, Any],
    *,
    mode: str | None = None,
) -> list[dict[str, Any]]:
    mode = mode or ("skim" if cfg.get("modes", {}).get("skim") else "full")
    preset = _preset_for(cfg)
    units = _units_for_skim(document) if mode == "skim" else _units_from_chunks(document)
    comma_ms = int(cfg.get("pauses", {}).get("comma_ms", 120))
    total = len(units)
    out: list[dict[str, Any]] = []
    for index, unit in enumerate(units):
        unit = dict(unit)
        unit["tts_text"] = comma_text(unit["text"], comma_ms)
        plan = _plan_one(
            unit,
            cfg=cfg,
            preset=preset,
            doc_id=str(document.get("id") or ""),
            mode=mode,
            is_last=index == total - 1,
        )
        unit["plan"] = plan
        unit["mode"] = mode
        out.append(unit)
    return out


def annotate_with_llm(
    paragraphs: list[str], cfg: dict[str, Any]
) -> dict[int, dict[str, Any]]:
    """Optional annotation pass. Returns {paragraph_index: hints}.

    Kept intentionally small and fail-soft: if the local LLM is missing or
    returns junk, the caller keeps the rule-based plan.
    """
    if not cfg.get("llm", {}).get("enabled"):
        return {}
    import json
    import urllib.request

    llm = cfg.get("llm", {})
    base = str(llm.get("base_url") or "").rstrip("/")
    model = str(llm.get("model") or "").strip()
    if not base or not model:
        return {}
    hints: dict[int, dict[str, Any]] = {}
    for index, paragraph in enumerate(paragraphs):
        if len(paragraph) < 40:
            continue
        prompt = (
            "You are helping a text-to-speech reader. Return ONLY JSON with keys "
            '"emphasis" (list of exact phrases to stress), "pace" (0.85-1.15), '
            '"pause_after_ms" (0-1200), "tone" (one of neutral, warm, serious, curious). '
            "Do not rewrite the text.\n\nTEXT:\n" + paragraph[:1500]
        )
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
        }
        headers = {"Content-Type": "application/json"}
        key = str(llm.get("api_key") or "").strip()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        try:
            req = urllib.request.Request(
                f"{base}/chat/completions",
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=float(llm.get("timeout_s", 30))) as resp:
                body = json.loads(resp.read().decode("utf-8", "replace"))
            content = body["choices"][0]["message"]["content"].strip()
            start, end = content.find("{"), content.rfind("}")
            data = json.loads(content[start:end + 1]) if start >= 0 else {}
            if isinstance(data, dict):
                hints[index] = data
        except Exception:
            continue
    return hints

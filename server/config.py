"""Configuration and on-disk paths for ReadAloud.

Everything is local to the app folder. Settings live in data/config.json and
are merged over the defaults below so upgrades never lose user values.
"""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("READALOUD_DATA_DIR", APP_DIR / "data"))
CACHE_DIR = DATA_DIR / "cache"
DOCS_DIR = DATA_DIR / "documents"
UPLOAD_DIR = DATA_DIR / "uploads"
LOG_DIR = DATA_DIR / "logs"
EXPORT_DIR = DATA_DIR / "exports"

for _p in (DATA_DIR, CACHE_DIR, DOCS_DIR, UPLOAD_DIR, LOG_DIR, EXPORT_DIR):
    _p.mkdir(parents=True, exist_ok=True)

CONFIG_PATH = DATA_DIR / "config.json"
PRESETS_PATH = DATA_DIR / "presets.json"
PRONUNCIATION_PATH = DATA_DIR / "pronunciation.json"

_LOCK = threading.RLock()


def _clone(value: Any) -> Any:
    return copy.deepcopy(value)


DEFAULT_CONFIG: dict[str, Any] = {
    # Which speech backend generates the audio. "voicestudio" uses the local
    # engine; "elevenlabs" calls the cloud API with the key below.
    "tts": {
        "provider": "voicestudio",
    },
    "voice_studio": {
        # Empty means auto-detect. Set it to pin a URL.
        "base_url": "",
        "auto_detect": True,
        # An optional OMNIVOICE_API_KEY for non-loopback setups.
        "api_key": "",
        # "" = whatever engine is active in VoiceStudio. An engine id
        # ("kittentts", "omnivoice", ...) selects that engine explicitly.
        "engine": "",
        "request_timeout_s": 600,
    },
    "elevenlabs": {
        # Stored locally in data/config.json and only sent server-side.
        "api_key": "",
        "voice_id": "",
        "model": "eleven_multilingual_v2",
        "stability": 0.5,
        "similarity_boost": 0.75,
        "style": 0.0,
        "use_speaker_boost": True,
        "request_timeout_s": 180,
    },
    "voice": {
        "voice_id": "default",
        "language": "English",
    },
    "generation": {
        "num_step": 16,
        "guidance_scale": 2.0,
        "seed": None,
        "denoise": True,
        "preprocess_prompt": True,
    },
    "playback": {
        "prefetch": 2,
        "rate": 1.0,
    },
    "delivery": {
        "preset": "teacher",
        # 0 = flat, 1 = maximum controlled variation (emulated).
        "expressiveness": 0.45,
        "base_speed": 0.96,
        "variation_enabled": True,
        "pause_jitter_pct": 18,
        "speed_jitter_pct": 5,
        "emphasis_strength": 0.08,
        "question_lift": 0.04,
        "long_sentence_speedup": 0.03,
    },
    "pauses": {
        "comma_ms": 120,
        "sentence_ms": 320,
        "paragraph_ms": 700,
        "heading_before_ms": 750,
        "heading_after_ms": 550,
        "bullet_ms": 220,
    },
    "skip": {
        "references": True,
        "footnotes": True,
        "captions": True,
        "tables": True,
    },
    "modes": {
        "study": False,
        "skim": False,
    },
    # Optional annotation pass for the delivery planner (off by default).
    "llm": {
        "enabled": False,
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "",
        "api_key": "",
        "timeout_s": 30,
    },
    # The teacher: spoken explanations of the sentence being read. Text comes
    # from OpenRouter's free models; the speech still comes from the TTS
    # provider above, so asides are cheap and stay on the normal queue.
    "teacher": {
        "enabled": True,
        "base_url": "https://openrouter.ai/api/v1",
        "model": "google/gemma-4-26b-a4b-it:free",
        "api_key": "",
        "timeout_s": 60,
        # Sentences of surrounding text sent as context, before and after.
        "context_before": 2,
        "context_after": 1,
        # Asides are read a little slower than the book itself.
        "aside_speed": 0.94,
        # Empty = use the same voice as the book.
        "voice_id": "",
        "language": "English",
    },
    "export": {
        "format": "mp3",
    },
    "dev": {
        # Generates silence instead of speech. Lets you test the reader,
        # queue and playback before the TTS model is downloaded.
        "silent_audio": False,
    },
    "log_level": "INFO",
}


# Presets are delivery recipes, not voice clones. The values here are the
# editable starting points shown in the UI.
BUILTIN_PRESETS: dict[str, Any] = {
    "teacher": {
        "label": "Teacher",
        "description": "Warm, clear, unhurried. The default.",
        "base_speed": 0.96,
        "expressiveness": 0.45,
        "variation_enabled": True,
        "pause_scale": 1.0,
        "sentence_pause_ms": 340,
        "paragraph_pause_ms": 720,
        "heading_before_ms": 800,
        "heading_after_ms": 600,
        "bullet_pause_ms": 240,
        "definition_speed": 0.9,
        "emphasis_speed": 0.93,
    },
    "calm": {
        "label": "Calm",
        "description": "Slow and steady, generous pauses.",
        "base_speed": 0.86,
        "expressiveness": 0.25,
        "variation_enabled": True,
        "pause_scale": 1.35,
        "sentence_pause_ms": 420,
        "paragraph_pause_ms": 900,
        "heading_before_ms": 900,
        "heading_after_ms": 700,
        "bullet_pause_ms": 320,
        "definition_speed": 0.86,
        "emphasis_speed": 0.9,
    },
    "storyteller": {
        "label": "Storyteller",
        "description": "More dramatic pacing and longer beats.",
        "base_speed": 0.9,
        "expressiveness": 0.75,
        "variation_enabled": True,
        "pause_scale": 1.5,
        "sentence_pause_ms": 480,
        "paragraph_pause_ms": 1050,
        "heading_before_ms": 1000,
        "heading_after_ms": 850,
        "bullet_pause_ms": 380,
        "definition_speed": 0.88,
        "emphasis_speed": 0.9,
    },
    "energetic": {
        "label": "Energetic",
        "description": "Quicker, tighter, upbeat.",
        "base_speed": 1.08,
        "expressiveness": 0.6,
        "variation_enabled": True,
        "pause_scale": 0.7,
        "sentence_pause_ms": 220,
        "paragraph_pause_ms": 480,
        "heading_before_ms": 450,
        "heading_after_ms": 350,
        "bullet_pause_ms": 160,
        "definition_speed": 0.98,
        "emphasis_speed": 1.0,
    },
}


def _deep_merge(base: dict, over: dict) -> dict:
    out = _clone(base)
    for key, value in (over or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config() -> dict[str, Any]:
    with _LOCK:
        if CONFIG_PATH.exists():
            try:
                raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            except Exception:
                raw = {}
            return _deep_merge(DEFAULT_CONFIG, raw)
        return _clone(DEFAULT_CONFIG)


def save_config(update: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        merged = _deep_merge(load_config(), update)
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_PATH)
        return merged


def load_presets() -> dict[str, Any]:
    with _LOCK:
        presets = _clone(BUILTIN_PRESETS)
        if PRESETS_PATH.exists():
            try:
                raw = json.loads(PRESETS_PATH.read_text(encoding="utf-8"))
                for name, value in (raw or {}).items():
                    presets[name] = _deep_merge(BUILTIN_PRESETS.get(name, {}), value)
            except Exception:
                pass
        return presets


def save_preset(name: str, value: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        presets = _clone(BUILTIN_PRESETS)
        if PRESETS_PATH.exists():
            try:
                presets.update(json.loads(PRESETS_PATH.read_text(encoding="utf-8")) or {})
            except Exception:
                pass
        presets[name] = value
        tmp = PRESETS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(presets, indent=2), encoding="utf-8")
        tmp.replace(PRESETS_PATH)
        return presets


def delete_preset(name: str) -> dict[str, Any]:
    with _LOCK:
        presets = _clone(BUILTIN_PRESETS)
        if PRESETS_PATH.exists():
            try:
                presets.update(json.loads(PRESETS_PATH.read_text(encoding="utf-8")) or {})
            except Exception:
                pass
        presets.pop(name, None)
        tmp = PRESETS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(presets, indent=2), encoding="utf-8")
        tmp.replace(PRESETS_PATH)
        return presets


def load_pronunciation() -> dict[str, str]:
    with _LOCK:
        if PRONUNCIATION_PATH.exists():
            try:
                raw = json.loads(PRONUNCIATION_PATH.read_text(encoding="utf-8"))
                return {str(k): str(v) for k, v in (raw or {}).items()}
            except Exception:
                return {}
        return {}


def save_pronunciation(entries: dict[str, str]) -> dict[str, str]:
    with _LOCK:
        tmp = PRONUNCIATION_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(PRONUNCIATION_PATH)
        return entries

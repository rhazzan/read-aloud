"""Speech provider dispatch.

ReadAloud can generate through the local VoiceStudio engine or through
ElevenLabs' cloud API. Everything above this module (queue, cache, playback,
export) is provider-agnostic and only sees WAV bytes.
"""
from __future__ import annotations

from typing import Any, Optional

from . import elevenlabs, vs_client
from .config import load_config
from .log import get_logger

log = get_logger("readaloud.tts")

PROVIDERS = ("voicestudio", "elevenlabs")


class TTSError(Exception):
    """A readable failure, with the HTTP status the API should use."""

    def __init__(self, message: str, code: int = 502) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def provider(cfg: Optional[dict[str, Any]] = None) -> str:
    cfg = cfg or load_config()
    name = str(cfg.get("tts", {}).get("provider") or "voicestudio").strip().lower()
    return name if name in PROVIDERS else "voicestudio"


def invalidate() -> None:
    vs_client.invalidate()
    elevenlabs.clear_cache()


def readiness(force: bool = False) -> dict[str, Any]:
    cfg = load_config()
    if provider(cfg) == "elevenlabs":
        return elevenlabs.readiness(force=force)
    payload = vs_client.readiness(force=force)
    payload["provider"] = "voicestudio"
    return payload


def voices() -> list[dict[str, Any]]:
    cfg = load_config()
    if provider(cfg) == "elevenlabs":
        try:
            return elevenlabs.voices()
        except elevenlabs.ElevenLabsError:
            return []
    engine = str(cfg.get("voice_studio", {}).get("engine") or "")
    return vs_client.voices(engine=engine)


def voice_for(cfg: Optional[dict[str, Any]] = None) -> str:
    """The voice id to send for the active provider."""
    cfg = cfg or load_config()
    if provider(cfg) == "elevenlabs":
        return str(cfg.get("elevenlabs", {}).get("voice_id") or "")
    return str(cfg.get("voice", {}).get("voice_id") or "default")


def aside_voice(cfg: Optional[dict[str, Any]] = None) -> str:
    """The teacher's voice, or the book's voice when none is chosen."""
    cfg = cfg or load_config()
    chosen = str((cfg.get("teacher") or {}).get("voice_id") or "").strip()
    if chosen and chosen.lower() not in ("default", "same"):
        return chosen
    return voice_for(cfg)


def speak(
    text: str,
    *,
    voice: str = "default",
    speed: float = 1.0,
    language: str = "English",
    timeout: Optional[float] = None,
) -> bytes:
    cfg = load_config()
    if provider(cfg) == "elevenlabs":
        return elevenlabs.speak(
            text,
            voice=voice,
            speed=speed,
            language=language,
            timeout=timeout,
        )
    return vs_client.speak(
        text,
        voice=voice,
        speed=speed,
        language=language,
        timeout=timeout,
    )


def status() -> dict[str, Any]:
    cfg = load_config()
    if provider(cfg) == "elevenlabs":
        ready = elevenlabs.readiness()
        rows = voices() if ready.get("can_generate") else []
        el = cfg.get("elevenlabs", {})
        return {
            "provider": "elevenlabs",
            "connected": bool(ready.get("connected")),
            "starting": False,
            "base_url": elevenlabs.API_BASE,
            "message": ready.get("message") or "",
            "model": {
                "status": "ready" if ready.get("can_generate") else ready.get("state"),
                "loaded": bool(ready.get("loaded")),
            },
            "capabilities": {
                "engine": "elevenlabs",
                "model": el.get("model") or "eleven_multilingual_v2",
                "device": "cloud",
                "output_sample_rate": elevenlabs.PCM_RATE,
                "output_channels": 1,
                "supports_cloning": True,
                "supports_emotion": True,
            },
            "voices": rows,
            "engines": [],
            "selected_engine": "",
            "quota": ready.get("quota"),
            "characters_left": ready.get("characters_left"),
        }

    data = vs_client.status()
    data["provider"] = "voicestudio"
    data["engines"] = vs_client.engine_catalog()
    data["selected_engine"] = str(cfg.get("voice_studio", {}).get("engine") or "")
    return data


def require_ready() -> None:
    """Refuse a generation that would fail, download gigabytes, or dead-end."""
    cfg = load_config()
    if cfg.get("dev", {}).get("silent_audio"):
        return
    ready = readiness()
    if ready.get("can_generate"):
        return
    code = 503 if ready.get("state") in ("offline", "starting") else 409
    raise TTSError(ready.get("message") or "The voice engine is not ready yet.", code=code)

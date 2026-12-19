"""ElevenLabs cloud TTS client.

The free tier is enough for a few pages a month, so this stays a thin client:
list voices, read the quota, and synthesize one chunk at a time. The API key
lives in data/config.json (or ELEVENLABS_API_KEY) and is only used here, on
the server. The browser never talks to ElevenLabs directly.
"""
from __future__ import annotations

import io
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from typing import Any, Optional

from .config import load_config
from .log import get_logger

log = get_logger("readaloud.elevenlabs")

API_BASE = "https://api.elevenlabs.io/v1"
PCM_RATE = 24000

_VOICE_CACHE: dict[str, Any] = {"at": 0.0, "payload": None}
_SUB_CACHE: dict[str, Any] = {"at": 0.0, "payload": None}
_TTL_S = 60.0


class ElevenLabsError(Exception):
    """A readable failure from the ElevenLabs API."""


def _key(cfg: Optional[dict[str, Any]] = None) -> str:
    cfg = cfg or load_config()
    return str(cfg.get("elevenlabs", {}).get("api_key") or os.environ.get("ELEVENLABS_API_KEY") or "").strip()


def _call(
    method: str,
    path: str,
    *,
    payload: Optional[dict[str, Any]] = None,
    raw: bool = False,
    timeout: float = 60.0,
) -> Any:
    key = _key()
    if not key:
        raise ElevenLabsError(
            "Add your ElevenLabs API key in Settings → Connection. Free keys are at "
            "elevenlabs.io → Profile → API keys."
        )
    url = f"{API_BASE}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "xi-api-key": key,
            "Content-Type": "application/json",
            "Accept": "audio/*" if raw else "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            if raw:
                return body
            return json.loads(body.decode("utf-8", "replace")) if body else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        message = body
        try:
            parsed = json.loads(body)
            detail = parsed.get("detail")
            if isinstance(detail, dict):
                message = detail.get("message") or detail.get("status") or body
            elif isinstance(detail, str):
                message = detail
            elif parsed.get("message"):
                message = parsed["message"]
        except Exception:
            pass
        if exc.code == 401:
            text = str(message)
            if "missing the permission" in text or "missing_permissions" in text:
                raise ElevenLabsError(
                    "The ElevenLabs key is valid but lacks a permission. " + text[:220] +
                    " Create a key with Text to Speech, Voices read and User read, "
                    "or turn Restrict Key off when creating it."
                ) from exc
            if "quota" in text.lower() or "character" in text.lower():
                # ElevenLabs answers 401 (not 402) when the request would use
                # more characters than the plan has left, so this is not a bad
                # key: the key works, the account is simply out of characters.
                raise ElevenLabsError(
                    "ElevenLabs has no characters left for this text (" + text[:160] + "). "
                    "Shorten the explanation, wait for the monthly reset, or use a "
                    "local engine in Settings → Connection."
                ) from exc
            raise ElevenLabsError(
                "ElevenLabs rejected the API key. Check the key in Settings → Connection."
            ) from exc
        if exc.code == 429:
            raise ElevenLabsError(
                "ElevenLabs rate limit or quota reached. Wait a moment, or check your "
                "free-tier character usage at elevenlabs.io."
            ) from exc
        raise ElevenLabsError(f"ElevenLabs error {exc.code}: {str(message)[:300]}") from exc
    except urllib.error.URLError as exc:
        raise ElevenLabsError(
            f"Could not reach ElevenLabs ({exc.reason}). Check the internet connection."
        ) from exc
    except TimeoutError as exc:
        raise ElevenLabsError("ElevenLabs took too long to answer. Try again.") from exc


def _wav_from_pcm(pcm: bytes, rate: int = PCM_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(pcm)
    return buf.getvalue()


def clear_cache() -> None:
    _VOICE_CACHE.update({"at": 0.0, "payload": None})
    _SUB_CACHE.update({"at": 0.0, "payload": None})


def voices(force: bool = False) -> list[dict[str, Any]]:
    now = time.time()
    if not force and _VOICE_CACHE["payload"] is not None and now - _VOICE_CACHE["at"] < _TTL_S:
        return list(_VOICE_CACHE["payload"])
    data = _call("GET", "/voices?page_size=100", timeout=25)
    rows: list[dict[str, Any]] = []
    for voice in (data or {}).get("voices", []):
        vid = voice.get("voice_id")
        if not vid:
            continue
        rows.append(
            {
                "voice_id": vid,
                "name": voice.get("name") or vid,
                "type": voice.get("category") or "elevenlabs",
                "labels": voice.get("labels") or {},
                "preview_url": voice.get("preview_url"),
            }
        )
    _VOICE_CACHE.update({"at": now, "payload": rows})
    return list(rows)


def subscription(force: bool = False) -> dict[str, Any]:
    now = time.time()
    if not force and _SUB_CACHE["payload"] is not None and now - _SUB_CACHE["at"] < _TTL_S:
        return dict(_SUB_CACHE["payload"])
    data = _call("GET", "/user/subscription", timeout=20) or {}
    payload = {
        "tier": data.get("tier"),
        "character_count": data.get("character_count"),
        "character_limit": data.get("character_limit"),
        "can_extend_character_limit": data.get("can_extend_character_limit"),
        "next_character_count_reset_unix": data.get("next_character_count_reset_unix"),
    }
    _SUB_CACHE.update({"at": now, "payload": payload})
    return dict(payload)


def readiness(force: bool = False) -> dict[str, Any]:
    """Whether a key is present and accepted, plus the free-tier balance."""
    cfg = load_config()
    base = {
        "provider": "elevenlabs",
        "connected": False,
        "state": "no_key",
        "can_generate": False,
        "model": cfg.get("elevenlabs", {}).get("model") or "eleven_multilingual_v2",
        "label": "ElevenLabs",
        "installed_bytes": None,
        "required_bytes": None,
        "progress": None,
        "job": None,
        "license": None,
        "loaded": False,
    }
    if not _key(cfg):
        base["message"] = (
            "No ElevenLabs API key yet. Add one in Settings → Connection; a free key "
            "is at elevenlabs.io → Profile → API keys."
        )
        return base

    try:
        rows = voices(force=force)
        quota = subscription(force=force)
    except ElevenLabsError as exc:
        text = str(exc)
        base["state"] = "bad_key" if ("rejected the API key" in text or "lacks a permission" in text) else "offline"
        base["message"] = text
        return base
    except Exception as exc:  # noqa: BLE001 - readiness must never throw
        base["state"] = "offline"
        base["message"] = f"Could not check ElevenLabs: {exc}"
        return base

    used = quota.get("character_count")
    limit = quota.get("character_limit")
    left = None
    if isinstance(used, int) and isinstance(limit, int):
        left = max(0, limit - used)
    message = f"ElevenLabs is ready with {len(rows)} voices."
    if left is not None:
        message = (
            f"ElevenLabs is ready. Free-tier balance: {left:,} of {limit:,} characters left "
            f"({quota.get('tier') or 'free'})."
        )
    base.update(
        {
            "connected": True,
            "state": "ready",
            "can_generate": bool(rows),
            "loaded": True,
            "progress": 100.0,
            "quota": quota,
            "characters_left": left,
            "message": message if rows else "The key works, but this account has no voices.",
        }
    )
    return base


def pick_voice(cfg: Optional[dict[str, Any]] = None) -> str:
    cfg = cfg or load_config()
    configured = str(cfg.get("elevenlabs", {}).get("voice_id") or "").strip()
    if configured:
        return configured
    rows = voices()
    if not rows:
        raise ElevenLabsError("No ElevenLabs voice is available on this account.")
    # A clear, teacher-like premade voice beats "whichever is first".
    preferred = ["Alice", "Sarah", "Matilda", "George", "Daniel", "Brian", "Bella"]
    for want in preferred:
        for row in rows:
            if str(row.get("name") or "").lower().startswith(want.lower()):
                return row["voice_id"]
    return rows[0]["voice_id"]


def speak(
    text: str,
    *,
    voice: str = "",
    speed: float = 1.0,
    language: str = "English",  # noqa: ARG001 - the model detects the language
    timeout: Optional[float] = None,
) -> bytes:
    """Synthesize one chunk and return a WAV (24 kHz mono), like the local engine."""
    cfg = load_config()
    el = cfg.get("elevenlabs", {})
    model = str(el.get("model") or "eleven_multilingual_v2")
    voice_id = (voice or "").strip()
    if voice_id.lower() in ("", "default", "auto", "engine"):
        # The app's "Default voice (engine)" means "pick a voice", not a
        # literal id — ElevenLabs would 404 on "default".
        voice_id = pick_voice(cfg)
    settings: dict[str, Any] = {
        "stability": float(el.get("stability", 0.5)),
        "similarity_boost": float(el.get("similarity_boost", 0.75)),
        "style": float(el.get("style", 0.0)),
        "use_speaker_boost": bool(el.get("use_speaker_boost", True)),
    }
    if abs(float(speed) - 1.0) > 0.01:
        # ElevenLabs accepts 0.7-1.2; clamp instead of letting the API 422.
        settings["speed"] = max(0.7, min(1.2, float(speed)))
    payload = {"text": text, "model_id": model, "voice_settings": settings}
    path = f"/text-to-speech/{urllib.parse.quote(voice_id)}?output_format=pcm_24000"
    try:
        pcm = _call(
            "POST",
            path,
            payload=payload,
            raw=True,
            timeout=float(timeout or el.get("request_timeout_s", 180)),
        )
    except ElevenLabsError as exc:
        # Older accounts/models may not accept voice_settings.speed.
        if "speed" in str(exc).lower() and "speed" in settings:
            settings.pop("speed", None)
            pcm = _call(
                "POST",
                path,
                payload={"text": text, "model_id": model, "voice_settings": settings},
                raw=True,
                timeout=float(timeout or el.get("request_timeout_s", 180)),
            )
        else:
            raise
    if not pcm or len(pcm) < 256:
        raise ElevenLabsError("ElevenLabs returned no audio. Check the voice and model.")
    return _wav_from_pcm(bytes(pcm))

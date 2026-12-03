"""Small, dependency-free client for the VoiceStudio local API.

Discovery order:
  1. an explicit base_url in config.json
  2. OMNIVOICE_API_URL from the environment
  3. %APPDATA%/VoiceStudio/backend.json (the desktop app writes the live URL)
  4. a short port scan around 3900

Only loopback is used by default. The API trusts loopback without a key; if you
run it behind a key, set voice_studio.api_key and it is sent as a Bearer token.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from .config import load_config
from .log import get_logger

log = get_logger("readaloud.voice")

_SCAN_PORTS = (3900, 3901, 3902, 3903, 3904, 3905, 3906, 3907, 3908, 3909, 3910, 8000, 8001)
_CACHE: dict[str, Any] = {"base": None, "checked_at": 0.0, "health": None}
_CACHE_TTL_S = 8.0


class VoiceStudioError(RuntimeError):
    """A readable error raised for the UI, not a traceback."""


def _backend_json_candidates() -> list[Path]:
    appdata = Path(os.environ.get("APPDATA", "")) if os.environ.get("APPDATA") else None
    if not appdata:
        return []
    return [
        appdata / "VoiceStudio" / "backend.json",
        appdata / "voicestudio" / "backend.json",
    ]


def _probe(base: str, timeout: float = 1.5) -> Optional[dict[str, Any]]:
    """Return the health payload, including the 503 'starting' one.

    VoiceStudio answers /health with 503 and a JSON progress label while its
    backend boots ("Loading ML runtime..."). Treating that as absent makes the
    app claim VoiceStudio is not running for the first minute.
    """
    base = base.rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}/health", timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        if exc.code != 503:
            return None
        try:
            data = json.loads(exc.read().decode("utf-8", "replace"))
        except Exception:
            return None
        if str(data.get("status", "")).lower() in ("starting", "loading", "warming", "initialising", "initializing"):
            return data
        return None
    except Exception:
        return None


def _detect_base(force: bool = False) -> Optional[str]:
    now = time.time()
    # Cache failures too. Without this, every call re-scans twelve ports while
    # VoiceStudio is closed, and one /api/status request took a full minute.
    if not force and now - float(_CACHE.get("checked_at") or 0) < _CACHE_TTL_S:
        return _CACHE["base"]

    cfg = load_config().get("voice_studio", {})
    explicit = str(cfg.get("base_url") or "").strip().rstrip("/")
    auto = bool(cfg.get("auto_detect", True))

    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    if auto:
        env = os.environ.get("OMNIVOICE_API_URL", "").strip().rstrip("/")
        if env:
            candidates.append(env)
        for path in _backend_json_candidates():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                url = str(data.get("url") or "").strip().rstrip("/")
                if url:
                    candidates.append(url)
            except Exception:
                continue

    seen: set[str] = set()
    ordered: list[str] = []
    for base in candidates:
        if base and base not in seen:
            seen.add(base)
            ordered.append(base)

    # Known addresses first, sequentially: they either answer at once or the
    # app is closed. Only the blind port scan is worth doing in parallel.
    for base in ordered:
        health = _probe(base, timeout=1.0)
        if health is not None:
            _CACHE.update({"base": base, "checked_at": now, "health": health})
            log.info("VoiceStudio detected at %s (%s, %s)", base, health.get("engine"), health.get("device"))
            return base

    if auto:
        found = _scan_ports(seen)
        if found is not None:
            base, health = found
            _CACHE.update({"base": base, "checked_at": now, "health": health})
            log.info("VoiceStudio detected at %s (%s, %s)", base, health.get("engine"), health.get("device"))
            return base

    _CACHE.update({"base": None, "checked_at": now, "health": None})
    return None


def _scan_ports(skip: set[str]) -> Optional[tuple[str, dict[str, Any]]]:
    """Probe the usual ports concurrently; a closed port should not cost seconds."""
    from concurrent.futures import ThreadPoolExecutor

    bases = [f"http://127.0.0.1:{port}" for port in _SCAN_PORTS if f"http://127.0.0.1:{port}" not in skip]
    if not bases:
        return None
    with ThreadPoolExecutor(max_workers=min(8, len(bases))) as pool:
        results = list(pool.map(lambda base: (base, _probe(base, timeout=0.6)), bases))
    for base, health in results:
        if health is not None:
            return base, health
    return None


def _headers(cfg: dict[str, Any]) -> dict[str, str]:
    headers = {"Content-Type": "application/json", "Accept": "application/json, audio/*"}
    key = str(cfg.get("api_key") or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


def _call(
    method: str,
    path: str,
    *,
    payload: Optional[dict[str, Any]] = None,
    timeout: Optional[float] = None,
    raw: bool = False,
) -> Any:
    cfg = load_config().get("voice_studio", {})
    base = _detect_base()
    if not base:
        raise VoiceStudioError(
            "VoiceStudio's local API was not found. Start VoiceStudio, wait for it to "
            "finish opening, then press Check again. (Checked backend.json and ports 3900-3910.)"
        )
    url = f"{base}{path}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method, headers=_headers(cfg))
    tmo = timeout if timeout is not None else float(cfg.get("request_timeout_s", 600))
    try:
        with urllib.request.urlopen(req, timeout=tmo) as resp:
            body = resp.read()
            if raw:
                return body
            if not body:
                return None
            ctype = resp.headers.get("Content-Type", "")
            if "json" in ctype:
                return json.loads(body.decode("utf-8", "replace"))
            return body
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            body = exc.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(body)
                detail = str(parsed.get("detail") or parsed.get("error") or body)
            except Exception:
                detail = body
        except Exception:
            pass
        if exc.code == 503:
            retry = exc.headers.get("X-OmniVoice-Retryable")
            suffix = " VoiceStudio says this is retryable; the model may still be loading." if retry else ""
            raise VoiceStudioError(
                f"VoiceStudio is not ready (503). {detail.strip() or 'The TTS model may still be loading.'}{suffix}"
            ) from exc
        if exc.code in (401, 403):
            raise VoiceStudioError(
                f"VoiceStudio refused the request ({exc.code}). {detail.strip()} "
                "If you enabled an API key, set it in Settings."
            ) from exc
        raise VoiceStudioError(f"VoiceStudio error {exc.code}: {detail.strip() or exc.reason}") from exc
    except urllib.error.URLError as exc:
        _CACHE["base"] = None
        raise VoiceStudioError(
            f"Could not reach VoiceStudio at {url}. Is it running? ({exc.reason})"
        ) from exc
    except ConnectionError as exc:
        # The desktop app closes keep-alive sockets while its backend restarts
        # (model load, download sweep). One reset is not "VoiceStudio is gone".
        _CACHE["base"] = None
        raise VoiceStudioError(
            "VoiceStudio dropped the connection, probably while it was busy loading or "
            "downloading the model. Wait a few seconds and try again."
        ) from exc
    except OSError as exc:
        _CACHE["base"] = None
        raise VoiceStudioError(
            f"Could not reach VoiceStudio at {url}. Is it running? ({exc})"
        ) from exc
    except TimeoutError as exc:
        raise VoiceStudioError(
            "VoiceStudio did not answer in time. On CPU-only machines the first generation "
            "can take several minutes while the model loads. Try again once it is warm."
        ) from exc


def health() -> Optional[dict[str, Any]]:
    base = _detect_base(force=True)
    if not base:
        return None
    return _CACHE.get("health")


def _starting_label(health: Optional[dict[str, Any]]) -> Optional[str]:
    """A human sentence when VoiceStudio's backend is still booting, else None."""
    if not health:
        return None
    if str(health.get("status", "")).lower() not in ("starting", "loading", "warming", "initialising", "initializing"):
        return None
    label = str(health.get("label") or health.get("detail") or "").strip()
    step = str(health.get("step") or "").strip()
    if label:
        return label
    if step:
        return step.replace("_", " ")
    return "Starting its local engine."


def model_status() -> dict[str, Any]:
    try:
        return _call("GET", "/model/status", timeout=10)
    except Exception as exc:  # noqa: BLE001 - status is best effort
        log.debug("model status unavailable: %s", exc)
        return {"status": "unreachable", "loaded": False, "loading": False}


def engines() -> dict[str, Any]:
    try:
        return _call("GET", "/engines/tts", timeout=15)
    except Exception as exc:  # noqa: BLE001
        log.debug("engine list unavailable: %s", exc)
        return {}


def voices(engine: str = "") -> list[dict[str, Any]]:
    """Voices for the selected engine.

    VoiceStudio's own list holds profiles and OpenAI aliases, which belong to
    the active engine. Engines with fixed presets (KittenTTS) publish them on
    the backend row instead, so prefer those when an engine is selected.
    """
    engine = (engine or "").strip()
    presets: list[Any] = []
    if engine:
        for row in engine_catalog():
            if row.get("id") == engine:
                presets = list(row.get("preset_voices") or [])
                break
    if presets:
        rows = []
        for item in presets:
            if isinstance(item, dict):
                vid = item.get("voice_id") or item.get("id") or item.get("name")
                if not vid:
                    continue
                rows.append(
                    {
                        "voice_id": str(vid),
                        "name": str(item.get("name") or vid),
                        "type": item.get("type") or "preset",
                    }
                )
            else:
                rows.append({"voice_id": str(item), "name": str(item), "type": "preset"})
        if rows:
            return rows
    try:
        data = _call("GET", "/v1/audio/voices", timeout=15)
        return list((data or {}).get("voices") or [])
    except Exception as exc:  # noqa: BLE001
        log.debug("voice list unavailable: %s", exc)
        return []


def engine_catalog() -> list[dict[str, Any]]:
    """Every TTS engine VoiceStudio knows about, with its real capabilities."""
    try:
        data = engines()
    except Exception as exc:  # noqa: BLE001 - the picker must not throw
        log.debug("engine list unavailable: %s", exc)
        return []
    rows: list[dict[str, Any]] = []
    for backend in data.get("backends") or []:
        if not isinstance(backend, dict) or not backend.get("id"):
            continue
        rows.append(
            {
                "id": backend.get("id"),
                "name": backend.get("display_name") or backend.get("id"),
                "available": bool(backend.get("available")),
                "device": backend.get("effective_device"),
                "supports_cloning": bool(backend.get("supports_cloning")),
                "preset_voices": backend.get("preset_voices") or [],
                "default_voice": backend.get("default_voice"),
                "reason": backend.get("reason") or backend.get("install_hint"),
                "active": backend.get("id") == data.get("active"),
            }
        )
    return rows


def configured_engine() -> str:
    """The engine pinned in settings, or "" for VoiceStudio's active engine."""
    return str(load_config().get("voice_studio", {}).get("engine") or "").strip()


def _model_engine() -> str:
    """The engine a /v1/audio/speech call will actually use."""
    pinned = configured_engine()
    if pinned:
        return pinned
    try:
        return str((engines() or {}).get("active") or "omnivoice")
    except Exception:  # noqa: BLE001
        return "omnivoice"


_READY_CACHE: dict[str, Any] = {"at": 0.0, "payload": None}
_READY_TTL_S = 10.0


def _find_model_entry(models: dict[str, Any], active_model: Optional[str]) -> Optional[dict[str, Any]]:
    entries = models.get("models") or []
    if not isinstance(entries, list):
        return None
    if active_model:
        for entry in entries:
            if entry.get("repo_id") == active_model or entry.get("hf_repo") == active_model:
                return entry
    for entry in entries:
        if entry.get("role") == "TTS":
            return entry
    return entries[0] if entries else None


def readiness(force: bool = False) -> dict[str, Any]:
    """Can the voice model actually speak right now?

    A first generation on a machine without the weights does not fail fast: the
    engine starts a multi-gigabyte download inside the request and the caller
    just times out. This reports the real state so the app can say "download
    the model in VoiceStudio" instead of hanging.
    """
    now = time.time()
    cached = _READY_CACHE.get("payload")
    if not force and cached and now - float(_READY_CACHE.get("at") or 0) < _READY_TTL_S:
        return cached

    base = _detect_base(force=force)
    engine_model = (_CACHE.get("health") or {}).get("engine")
    starting = _starting_label(_CACHE.get("health"))
    if not base or starting:
        payload = {
            "connected": bool(base),
            "state": "starting" if starting else "offline",
            "can_generate": False,
            "model": None,
            "installed_bytes": None,
            "required_bytes": None,
            "progress": None,
            "job": None,
            "license": None,
            "loaded": False,
            "message": (
                f"VoiceStudio is still starting: {starting}. ReadAloud will connect on the next check."
                if starting
                else "VoiceStudio is not running. Start it, then press Check again. "
                "Practice mode still works while it starts."
            ),
        }
        _READY_CACHE.update({"at": now, "payload": payload})
        return payload

    active_model = None
    try:
        engine_info = engines()
        active_model = engine_info.get("active_model")
        engine_model = engine_info.get("active") or engine_model
    except Exception:  # noqa: BLE001
        engine_info = {}

    try:
        models = _call("GET", "/models", timeout=10) or {}
    except Exception as exc:  # noqa: BLE001 - readiness must never throw
        log.debug("model list unavailable: %s", exc)
        models = {}

    entry = _find_model_entry(models, active_model or engine_model)
    pinned = configured_engine()
    pinned_entry = None
    if pinned and pinned != (engine_info.get("active") or engine_model):
        # A non-active engine is loaded by VoiceStudio on the first request;
        # check its own weights rather than the active engine's.
        for candidate in models.get("models") or []:
            if str(candidate.get("engine") or "") == pinned:
                pinned_entry = candidate
                break
        entry = pinned_entry
    job = None
    try:
        jobs = (_call("GET", "/models/install/status", timeout=10) or {}).get("jobs") or []
        for candidate in jobs:
            if entry and candidate.get("repo_id") == entry.get("repo_id"):
                job = candidate
                break
    except Exception as exc:  # noqa: BLE001
        log.debug("install status unavailable: %s", exc)

    model = model_status()
    loaded = bool(model.get("loaded"))
    if pinned and pinned != (engine_info.get("active") or engine_model):
        loaded = False
    loading = bool(model.get("loading")) or str(model.get("status") or "") in ("loading", "downloading")

    required = None
    installed = None
    ratio = None
    if entry:
        size_gb = entry.get("size_gb")
        if isinstance(size_gb, (int, float)) and size_gb > 0:
            required = int(float(size_gb) * 1e9)
        installed = entry.get("size_on_disk_bytes")
        if installed is None:
            installed = 0
        if required:
            ratio = min(1.0, float(installed) / float(required))

    license_info = (entry or {}).get("license_acceptance") or {}
    license_state = {
        "required": bool(license_info.get("required")),
        "accepted": bool(license_info.get("accepted")),
        "category": license_info.get("category"),
    }

    repo = (entry or {}).get("repo_id") or active_model or "the TTS model"
    label = (entry or {}).get("label") or repo

    def human_gb(value: Optional[int]) -> str:
        if not value:
            return "0 GB"
        return f"{value / 1e9:.2f} GB"

    job_state = str((job or {}).get("state") or "")
    if job and job_state in ("queued", "downloading", "verifying", "installing", "finalizing"):
        done = int(job.get("bytes_done") or 0)
        total = int(job.get("total_bytes") or required or 0)
        pct = round(done / total * 100, 1) if total else None
        rate = job.get("rate")
        eta = job.get("eta_seconds")
        bits = [f"Downloading {repo} in VoiceStudio: {human_gb(done)} of {human_gb(total)}"]
        if pct is not None:
            bits.append(f"({pct}%)")
        if isinstance(rate, (int, float)) and rate > 0:
            bits.append(f"at {rate / 1e6:.1f} MB/s")
        if isinstance(eta, (int, float)) and eta > 0:
            bits.append(f"— about {max(1, round(eta / 60))} min left")
        payload = {
            "connected": True,
            "state": "downloading",
            "can_generate": False,
            "model": repo,
            "label": label,
            "installed_bytes": done,
            "required_bytes": total or required,
            "progress": pct,
            "job": job,
            "license": license_state,
            "loaded": loaded,
            "message": " ".join(bits) + ". It finishes in VoiceStudio; ReadAloud picks it up automatically.",
        }
    elif loaded:
        payload = {
            "connected": True,
            "state": "ready",
            "can_generate": True,
            "model": repo,
            "label": label,
            "installed_bytes": installed,
            "required_bytes": required,
            "progress": 100.0,
            "job": job,
            "license": license_state,
            "loaded": True,
            "message": f"{label} is loaded and ready.",
        }
    elif ratio is not None and ratio >= 0.9:
        payload = {
            "connected": True,
            "state": "cold" if not loading else "loading",
            "can_generate": True,
            "model": repo,
            "label": label,
            "installed_bytes": installed,
            "required_bytes": required,
            "progress": round(ratio * 100, 1),
            "job": job,
            "license": license_state,
            "loaded": False,
            "message": (
                f"{label} is downloaded. The first sentence loads it into memory, "
                "which takes a while on CPU; after that it is fast."
            ),
        }
    elif entry is None:
        payload = {
            "connected": True,
            "state": "unknown",
            "can_generate": True,
            "model": repo,
            "label": label,
            "installed_bytes": installed,
            "required_bytes": required,
            "progress": None,
            "job": job,
            "license": license_state,
            "loaded": False,
            "message": (
                "VoiceStudio did not report a model list, so ReadAloud cannot check "
                "the download. The first generation will load whatever is installed."
            ),
        }
    else:
        payload = {
            "connected": True,
            "state": "partial" if installed else "not_installed",
            "can_generate": False,
            "model": repo,
            "label": label,
            "installed_bytes": installed,
            "required_bytes": required,
            "progress": round(ratio * 100, 1) if ratio is not None else None,
            "job": job,
            "license": license_state,
            "loaded": False,
            "message": (
                f"The voice model is not downloaded yet: {human_gb(installed)} of "
                f"{human_gb(required)} present. Open VoiceStudio, go to Models, "
                f"accept the model licence and download {repo}; then press Check again. "
                "Until then, turn on Practice Mode to test reading without audio."
            ),
        }

    _READY_CACHE.update({"at": now, "payload": payload})
    return payload


def speak(
    text: str,
    *,
    voice: str = "default",
    speed: float = 1.0,
    language: str = "English",
    seed: Optional[int] = None,
    num_step: Optional[int] = None,
    guidance_scale: Optional[float] = None,
    response_format: str = "wav",
    timeout: Optional[float] = None,
) -> bytes:
    """POST /v1/audio/speech and return the audio bytes.

    Only parameters the installed engine actually consumes are sent. In
    particular no `instruct`/`instructions` is sent: OmniVoice treats instruct
    as closed voice-design tags, not delivery direction.
    """
    cfg = load_config()
    gen = cfg.get("generation", {})
    engine = _model_engine()
    payload: dict[str, Any] = {
        "model": engine,
        "input": text,
        "voice": voice or "default",
        "response_format": response_format,
        "speed": round(float(speed), 3),
        "language": language or "English",
    }
    # Only OmniVoice takes the extra sampler controls; other engines reject
    # or ignore them, so send them only for the engine that defines them.
    if engine in ("omnivoice", "omnivoice-subprocess", "omnivoice-gguf"):
        if seed is None:
            seed = gen.get("seed")
        if seed is not None:
            payload["seed"] = int(seed)
        steps = gen.get("num_step") if num_step is None else num_step
        if steps:
            payload["num_step"] = int(steps)
        guide = gen.get("guidance_scale") if guidance_scale is None else guidance_scale
        if guide is not None:
            payload["guidance_scale"] = float(guide)
        if "denoise" in gen:
            payload["denoise"] = bool(gen.get("denoise"))
        if "preprocess_prompt" in gen:
            payload["preprocess_prompt"] = bool(gen.get("preprocess_prompt"))

    body = _call("POST", "/v1/audio/speech", payload=payload, timeout=timeout, raw=True)
    if not isinstance(body, (bytes, bytearray)) or len(body) < 128:
        raise VoiceStudioError(
            "VoiceStudio returned no audio. Check that the TTS model is installed and loaded."
        )
    return bytes(body)


def engine_capabilities() -> dict[str, Any]:
    """What the active engine really supports, for the UI's real/emulated labels."""
    data = engines()
    active = data.get("active")
    backends = {b.get("id"): b for b in data.get("backends", []) if isinstance(b, dict)}
    info = backends.get(active, {})
    caps = info.get("expression_caps") or {}
    return {
        "engine": active,
        "model": data.get("active_model"),
        "available": bool(info.get("available")),
        "device": info.get("effective_device"),
        "routing_status": info.get("routing_status"),
        "output_sample_rate": info.get("output_sample_rate"),
        "supports_cloning": bool(info.get("supports_cloning")),
        "supports_emotion": bool(info.get("supports_emotion")),
        "instruct_vocabulary": info.get("instruct_vocabulary"),
        "emotion_mode": caps.get("emotion"),
        "inline_tags": caps.get("tags") or [],
        "max_ref_seconds": info.get("max_ref_seconds"),
        "real_controls": ["speed", "seed", "num_step", "guidance_scale", "language", "voice"],
        "emulated_controls": [
            "expressiveness",
            "pause lengths",
            "emphasis",
            "question lift",
            "pace variation",
        ],
        "note": (
            "OmniVoice on this install has no emotion/exaggeration parameter. "
            "Expressiveness is emulated by varying speed, punctuation and inserted pauses."
            if not info.get("supports_emotion")
            else "The engine exposes native emotion controls."
        ),
    }


def status() -> dict[str, Any]:
    """One payload for the UI header and diagnostics."""
    base = _detect_base()
    if not base:
        return {
            "connected": False,
            "base_url": None,
            "message": (
                "VoiceStudio is not running, or its API is not on the expected port. "
                "Start VoiceStudio and press Check again."
            ),
            "health": None,
            "model": {"status": "unreachable", "loaded": False, "loading": False},
            "capabilities": {},
            "voices": [],
        }
    health_data = _CACHE.get("health") or {}
    model = model_status()
    caps = engine_capabilities()
    starting = _starting_label(health_data)
    return {
        "connected": True,
        "starting": bool(starting),
        "starting_label": starting,
        "base_url": base,
        "message": (
            f"VoiceStudio is starting: {starting}. Give it a moment, then press Reconnect."
            if starting
            else "Connected to VoiceStudio."
        ),
        "health": health_data,
        "model": model,
        "capabilities": caps,
        "voices": [] if starting else voices(),
    }


def invalidate() -> None:
    _CACHE.update({"base": None, "checked_at": 0.0, "health": None})
    _READY_CACHE.update({"at": 0.0, "payload": None})

"""Audio cache, silence insertion, and the generation queue.

A single worker is deliberate. On a CPU-only machine, running two generations
at once makes both slower and risks the OS killing the backend; a queue plus
prefetch keeps one chunk always ready instead.

The cache key covers the text actually sent (after punctuation tuning) and every
real engine parameter that changes the audio. Pauses are added when serving, so
changing a pause slider never invalidates the cache.
"""
from __future__ import annotations

import hashlib
import io
import json
import queue
import threading
import time
import wave
from collections import deque
from pathlib import Path
from typing import Any, Optional

from . import tts
from .config import CACHE_DIR, load_config
from .log import get_logger

log = get_logger("readaloud.audio")


def silence(seconds: float, *, rate: int = 24000, channels: int = 1, width: int = 2) -> bytes:
    frames = max(0, int(seconds * rate))
    return b"\x00" * (frames * channels * width)


def wav_bytes(rate: int = 24000, channels: int = 1, width: int = 2, frames: bytes = b"") -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(width)
        out.setframerate(rate)
        out.writeframes(frames)
    return buf.getvalue()


def wav_info(data: bytes) -> dict[str, Any]:
    try:
        with wave.open(io.BytesIO(data), "rb") as src:
            return {
                "rate": src.getframerate(),
                "channels": src.getnchannels(),
                "width": src.getsampwidth(),
                "frames": src.getnframes(),
                "duration": src.getnframes() / max(1, src.getframerate()),
            }
    except Exception:
        return {"rate": 24000, "channels": 1, "width": 2, "frames": 0, "duration": 0.0}


def _read_frames(data: bytes) -> tuple[dict[str, int], bytes]:
    with wave.open(io.BytesIO(data), "rb") as src:
        info = {
            "rate": src.getframerate(),
            "channels": src.getnchannels(),
            "width": src.getsampwidth(),
        }
        return info, src.readframes(src.getnframes())


def pad_wav(data: bytes, pre_ms: int, post_ms: int) -> bytes:
    if pre_ms <= 0 and post_ms <= 0:
        return data
    try:
        info, frames = _read_frames(data)
    except Exception:
        return data
    rate = info["rate"]
    silence_frame = info["channels"] * info["width"]
    pre = b"\x00" * (int(rate * pre_ms / 1000) * silence_frame)
    post = b"\x00" * (int(rate * post_ms / 1000) * silence_frame)
    return wav_bytes(rate, info["channels"], info["width"], pre + frames + post)


def concat_wavs(parts: list[bytes]) -> bytes:
    if not parts:
        return wav_bytes()
    first_info, first_frames = _read_frames(parts[0])
    chunks = [first_frames]
    for part in parts[1:]:
        try:
            info, frames = _read_frames(part)
        except Exception:
            continue
        if (info["rate"], info["channels"], info["width"]) != (
            first_info["rate"],
            first_info["channels"],
            first_info["width"],
        ):
            # Let the caller export mixed-rate audio through ffmpeg instead of
            # silently producing a corrupt WAV.
            raise ValueError("Audio chunks have different formats; export as WAV per section instead.")
        chunks.append(frames)
    return wav_bytes(first_info["rate"], first_info["channels"], first_info["width"], b"".join(chunks))


class AudioEngine:
    # How long a failed job is reported as failed before another request is
    # allowed to retry it.
    RETRY_COOLDOWN = 20.0

    def __init__(self) -> None:
        self._queue: "queue.Queue[dict[str, Any]]" = queue.Queue()
        self._lock = threading.RLock()
        self._states: dict[str, dict[str, Any]] = {}
        self._queued: set[str] = set()
        self._metrics: deque[dict[str, Any]] = deque(maxlen=30)
        self._worker: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._start_worker()

    # -- worker -----------------------------------------------------------
    def _start_worker(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        self._worker = threading.Thread(target=self._run, name="tts-worker", daemon=True)
        self._worker.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                job = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            key = job["key"]
            with self._lock:
                self._states[key] = {"state": "running", "key": key, "started": time.time()}
            try:
                self._generate(job)
                with self._lock:
                    self._states[key] = {
                        "state": "ready",
                        "key": key,
                        "path": job["path"],
                        "finished": time.time(),
                    }
            except Exception as exc:  # noqa: BLE001 - surfaced to the UI
                message = str(exc) or exc.__class__.__name__
                log.warning("generation failed for %s: %s", key[:10], message)
                with self._lock:
                    self._states[key] = {
                        "state": "error",
                        "key": key,
                        "error": message,
                        "failed": time.time(),
                    }
            finally:
                with self._lock:
                    self._queued.discard(key)
                self._queue.task_done()

    def _generate(self, job: dict[str, Any]) -> None:
        cfg = load_config()
        unit = job["unit"]
        plan = unit["plan"]
        text = unit["tts_text"].strip()
        if not text:
            raise tts.TTSError("This chunk has no text to read.")
        started = time.time()
        if cfg.get("dev", {}).get("silent_audio"):
            # Practice mode: a silent placeholder with roughly the right
            # duration, so queueing, highlighting and resume can be tested
            # before the TTS model is installed.
            seconds = max(0.8, len(text.split()) * 0.32)
            data = wav_bytes(frames=silence(seconds))
        else:
            voice = (
                tts.aside_voice(cfg)
                if unit.get("mode") == "aside"
                else tts.voice_for(cfg)
            )
            language = str(cfg.get("voice", {}).get("language") or "English")
            data = tts.speak(
                text,
                voice=voice,
                speed=float(plan.get("speed", 1.0)),
                language=language,
            )
        gen_time = max(0.001, time.time() - started)
        info = wav_info(data)
        path = Path(job["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        metric = {
            "key": job["key"],
            "chars": len(text),
            "audio_s": round(info["duration"], 2),
            "gen_s": round(gen_time, 2),
            "speed_x": round(info["duration"] / gen_time, 2) if gen_time else 0.0,
            "at": time.time(),
            "silent": bool(cfg.get("dev", {}).get("silent_audio")),
        }
        with self._lock:
            self._metrics.append(metric)
        log.info(
            "generated %s: %.1fs audio in %.1fs (%.2fx)%s",
            job["key"][:10], metric["audio_s"], metric["gen_s"], metric["speed_x"],
            " [silent]" if metric["silent"] else "",
        )

    # -- public API -------------------------------------------------------
    def key_for(self, unit: dict[str, Any]) -> str:
        cfg = load_config()
        gen = cfg.get("generation", {})
        voice = cfg.get("voice", {})
        payload = {
            "text": unit.get("tts_text", ""),
            "provider": cfg.get("tts", {}).get("provider") or "voicestudio",
            "engine": cfg.get("voice_studio", {}).get("engine") or "",
            "el_model": cfg.get("elevenlabs", {}).get("model") or "",
            "el_voice": cfg.get("elevenlabs", {}).get("voice_id") or "",
            "aside_voice": cfg.get("teacher", {}).get("voice_id") or "",
            "voice": voice.get("voice_id", "default"),
            "language": voice.get("language", "English"),
            "speed": unit.get("plan", {}).get("speed", 1.0),
            "seed": gen.get("seed"),
            "num_step": gen.get("num_step"),
            "guidance": gen.get("guidance_scale"),
            "denoise": gen.get("denoise"),
            "preprocess": gen.get("preprocess_prompt"),
            "silent": bool(cfg.get("dev", {}).get("silent_audio")),
        }
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def path_for(self, key: str) -> Path:
        return CACHE_DIR / "raw" / f"{key}.wav"

    def state(self, key: str) -> dict[str, Any]:
        path = self.path_for(key)
        with self._lock:
            state = dict(self._states.get(key) or {})
        if path.exists() and state.get("state") != "error":
            return {"state": "ready", "key": key, "path": str(path)}
        if not state:
            return {"state": "idle", "key": key}
        return state

    def ensure(self, unit: dict[str, Any]) -> dict[str, Any]:
        key = self.key_for(unit)
        path = self.path_for(key)
        if path.exists():
            with self._lock:
                self._states[key] = {"state": "ready", "key": key, "path": str(path)}
            return self.state(key)
        with self._lock:
            state = self._states.get(key)
            if state and state.get("state") in ("queued", "running"):
                return dict(state)
            if state and state.get("state") == "error":
                # Show the failure instead of retrying behind the user's back:
                # a client that polls for audio would otherwise re-queue the
                # same failing job every half second, forever.
                age = time.time() - float(state.get("failed") or 0)
                if age < self.RETRY_COOLDOWN:
                    return dict(state)
            self._states[key] = {"state": "queued", "key": key, "queued": time.time()}
            if key in self._queued:
                return dict(self._states[key])
            self._queued.add(key)
        self._queue.put({"key": key, "unit": unit, "path": str(path)})
        return {"state": "queued", "key": key}

    def enqueue(self, units: list[dict[str, Any]]) -> list[str]:
        return [self.ensure(unit)["key"] for unit in units]

    def padded(self, unit: dict[str, Any]) -> Optional[bytes]:
        key = self.key_for(unit)
        path = self.path_for(key)
        if not path.exists():
            return None
        data = path.read_bytes()
        plan = unit.get("plan", {})
        return pad_wav(data, int(plan.get("pre_ms", 0)), int(plan.get("post_ms", 0)))

    def wait_ready(self, unit: dict[str, Any], timeout: float = 900.0) -> bool:
        """Queue a unit and block until its audio exists (used by export)."""
        self.ensure(unit)
        key = self.key_for(unit)
        deadline = time.time() + timeout
        while time.time() < deadline:
            state = self.state(key)
            if state.get("state") == "ready":
                return True
            if state.get("state") == "error":
                raise vs_client.VoiceStudioError(state.get("error") or "Generation failed.")
            time.sleep(0.4)
        raise vs_client.VoiceStudioError("Timed out waiting for generation.")

    def speed_report(self) -> dict[str, Any]:
        with self._lock:
            samples = list(self._metrics)
            queued = sum(1 for s in self._states.values() if s.get("state") == "queued")
            running = sum(1 for s in self._states.values() if s.get("state") == "running")
        if not samples:
            return {"samples": 0, "x": None, "queued": queued, "running": running}
        recent = samples[-10:]
        total_audio = sum(s["audio_s"] for s in recent)
        total_gen = sum(s["gen_s"] for s in recent)
        return {
            "samples": len(recent),
            "x": round(total_audio / total_gen, 2) if total_gen else None,
            "audio_s": round(total_audio, 1),
            "gen_s": round(total_gen, 1),
            "queued": queued,
            "running": running,
            "silent": bool(recent[-1].get("silent")),
            "last": recent[-1],
        }

    def clear_states(self) -> None:
        with self._lock:
            self._states.clear()
            self._queued.clear()


engine = AudioEngine()

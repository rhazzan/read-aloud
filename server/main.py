"""ReadAloud local server.

Run with:  .venv\\Scripts\\python.exe -m uvicorn server.main:app --port 8765
or simply start.bat
"""
from __future__ import annotations

import hashlib
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import delivery, extract, store, teacher, tts
from .audio import engine, wav_info
from .chunker import build_document, chunk_index_for_sentence
from .clean import clean_blocks
from .config import (
    APP_DIR,
    EXPORT_DIR,
    UPLOAD_DIR,
    load_config,
    load_presets,
    load_pronunciation,
    save_config,
    save_preset,
    save_pronunciation,
    delete_preset,
)
from .log import get_logger, setup_logging
from .llm import LLMError

setup_logging()
log = get_logger("readaloud.server")

WEB_DIR = APP_DIR / "web"
app = FastAPI(title="ReadAloud", version="0.1.0")
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.middleware("http")
async def _revalidate_assets(request: Request, call_next):
    """Always revalidate static files.

    There is no build step, so a cached app.js from an older run would keep
    serving old behaviour until the browser decides its copy expired. The
    files are small and the ETag still turns most revalidations into a 304.
    """
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response

SUPPORTED = {".pdf", ".docx", ".txt", ".md", ".markdown"}


def _playback(document: dict[str, Any], mode: Optional[str] = None) -> dict[str, Any]:
    cfg = load_config()
    units = delivery.build_playback(document, cfg, mode=mode)
    for unit in units:
        # The locator key must not depend on delivery settings: changing a
        # speed slider between page load and playback would otherwise look
        # like "this part of the document changed". The audio cache key
        # (engine.key_for) still includes speed and voice.
        raw = f"{document.get('id')}|{unit.get('mode')}|{unit.get('i')}|{unit.get('tts_text')}"
        unit["key"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return {"mode": units[0]["mode"] if units else (mode or "full"), "units": units, "count": len(units)}


def _find_unit(document: dict[str, Any], key: str) -> tuple[dict[str, Any], dict[str, Any]]:
    for mode in ("full", "skim"):
        playback = _playback(document, mode)
        for unit in playback["units"]:
            if unit["key"] == key:
                return unit, playback
    raise HTTPException(409, "This part of the document changed. Reload the document, then try again.")


def _document_payload(document: dict[str, Any], mode: Optional[str] = None) -> dict[str, Any]:
    return {
        "document": {
            "id": document["id"],
            "title": document.get("title"),
            "source": document.get("source"),
            "sections": document.get("sections", []),
            "sentences": document.get("sentences", []),
            "position": document.get("position", 0),
            "bookmarks": document.get("bookmarks", []),
            "created": document.get("created"),
            "updated": document.get("updated"),
        },
        "summary": store.summarize(document),
        "playback": _playback(document, mode),
    }


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    """Serve the app shell with asset URLs stamped by file mtime.

    There is no build step, so without the stamp a browser that cached an old
    app.js would keep running old behaviour until its heuristic cache expired.
    """
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    for asset in ("app.js", "styles.css"):
        try:
            stamp = int((WEB_DIR / asset).stat().st_mtime)
        except OSError:
            continue
        html = html.replace(f"/static/{asset}", f"/static/{asset}?v={stamp}")
    return HTMLResponse(html)


def _require_model() -> None:
    """Refuse to start a generation that would download weights or dead-end.

    The engine's first request would otherwise begin a multi-gigabyte download
    inside the request and the reader would just spin. Practice Mode bypasses
    this because it never calls the engine.
    """
    cfg = load_config()
    if cfg.get("dev", {}).get("silent_audio"):
        return
    try:
        tts.require_ready()
    except tts.TTSError as exc:
        raise HTTPException(exc.code, exc.message) from exc


@app.get("/api/model")
def api_model(refresh: bool = False) -> dict[str, Any]:
    """Whether the voice model can actually speak, in terms the UI can show."""
    ready = tts.readiness(force=refresh)
    cfg = load_config()
    ready["practice_mode"] = bool(cfg.get("dev", {}).get("silent_audio"))
    ready["metrics"] = engine.speed_report()
    return ready


@app.get("/api/status")
def api_status() -> dict[str, Any]:
    cfg = load_config()
    status = tts.status()
    status["readiness"] = tts.readiness()
    status["readiness"]["practice_mode"] = bool(cfg.get("dev", {}).get("silent_audio"))
    status["metrics"] = engine.speed_report()
    status["config"] = {
        "dev_silent": bool(cfg.get("dev", {}).get("silent_audio")),
        "prefetch": cfg.get("playback", {}).get("prefetch", 2),
        "provider": cfg.get("tts", {}).get("provider") or "voicestudio",
    }
    return status


@app.post("/api/reconnect")
def api_reconnect() -> dict[str, Any]:
    tts.invalidate()
    return tts.status()


@app.get("/api/settings")
def api_settings() -> dict[str, Any]:
    return {
        "config": load_config(),
        "presets": load_presets(),
        "pronunciation": load_pronunciation(),
    }


@app.put("/api/settings")
async def api_settings_update(request: Request) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Send a JSON object.")
    cfg = save_config(body)
    return {"config": cfg, "presets": load_presets()}


@app.get("/api/presets")
def api_presets() -> dict[str, Any]:
    return {"presets": load_presets(), "active": load_config().get("delivery", {}).get("preset")}


@app.post("/api/presets/{name}")
async def api_preset_save(name: str, request: Request) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Send the preset as a JSON object.")
    clean_name = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-")[:40]
    if not clean_name:
        raise HTTPException(400, "Give the preset a name.")
    value = dict(body)
    value["label"] = value.get("label") or clean_name.title()
    return {"presets": save_preset(clean_name, value), "name": clean_name}


@app.delete("/api/presets/{name}")
def api_preset_delete(name: str) -> dict[str, Any]:
    return {"presets": delete_preset(name)}


@app.post("/api/presets/{name}/apply")
def api_preset_apply(name: str) -> dict[str, Any]:
    presets = load_presets()
    if name not in presets:
        raise HTTPException(404, "That preset does not exist.")
    cfg = load_config()
    cfg.setdefault("delivery", {})["preset"] = name
    cfg = delivery.apply_preset(cfg, presets[name])
    return {"config": save_config(cfg)}


@app.get("/api/pronunciation")
def api_pronunciation() -> dict[str, Any]:
    return {"entries": load_pronunciation()}


@app.put("/api/pronunciation")
async def api_pronunciation_save(request: Request) -> dict[str, Any]:
    body = await request.json()
    entries = body.get("entries") if isinstance(body, dict) else None
    if not isinstance(entries, dict):
        raise HTTPException(400, "Send {\"entries\": {\"word\": \"how to say it\"}}.")
    cleaned = {
        str(k).strip(): str(v).strip()
        for k, v in entries.items()
        if str(k).strip() and str(v).strip()
    }
    return {"entries": save_pronunciation(cleaned)}


@app.get("/api/documents")
def api_documents() -> dict[str, Any]:
    return {"documents": store.list_documents()}


@app.post("/api/documents")
async def api_document_create(
    file: Optional[UploadFile] = File(None),
    text: str = Form(""),
    title: str = Form(""),
) -> dict[str, Any]:
    cfg = load_config()
    pronunciation = load_pronunciation()
    source = "text"
    if file is not None and file.filename:
        suffix = Path(file.filename).suffix.lower()
        if suffix not in SUPPORTED:
            raise HTTPException(400, f"Unsupported file type {suffix or '(none)'}. Use PDF, DOCX, TXT or MD.")
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(file.filename).name)[:120]
        target = UPLOAD_DIR / f"{store.new_id()}_{safe}"
        with target.open("wb") as out:
            shutil.copyfileobj(file.file, out)
        try:
            extracted = extract.extract(target)
        except Exception as exc:
            log.exception("extraction failed")
            raise HTTPException(422, f"Could not read {safe}: {exc}") from exc
        source = suffix.lstrip(".")
        # The stored name carries an id prefix, so when the extractor falls back
        # to the file stem the title would read "b8e783d55f04_chapter-4-notes".
        # Prefer the uploaded filename in that case.
        stem = Path(file.filename).stem
        guessed = extracted["title"] or ""
        if not guessed or guessed.startswith(target.stem):
            guessed = stem
        doc_title = title.strip() or guessed or stem
    elif text.strip():
        extracted = extract.extract_text(text, title.strip() or "Pasted text")
        doc_title = title.strip() or extracted["title"] or "Pasted text"
    else:
        raise HTTPException(400, "Choose a file or paste some text.")

    blocks = clean_blocks(extracted["blocks"], cfg.get("skip", {}))
    if not blocks:
        raise HTTPException(422, "Nothing readable was left after cleaning. Check the Skip options in Settings.")

    document = build_document(doc_title, blocks, pronunciation=pronunciation, source=source)
    document["id"] = store.new_id()
    document["created"] = time.time()
    document["skip"] = cfg.get("skip", {})

    # Optional local-LLM annotation. Off by default and fail-soft.
    if cfg.get("llm", {}).get("enabled"):
        paragraphs: dict[int, str] = {}
        for sentence in document["sentences"]:
            paragraphs.setdefault(sentence["para"], "")
            paragraphs[sentence["para"]] += " " + sentence["text"]
        try:
            hints = delivery.annotate_with_llm(
                [paragraphs[i] for i in sorted(paragraphs)], cfg
            )
            ordered = sorted(paragraphs)
            document["llm_hints"] = {
                str(ordered[int(k)]): v for k, v in hints.items() if int(k) < len(ordered)
            }
        except Exception:
            log.warning("LLM annotation failed; continuing rule-based", exc_info=True)

    document["words"] = store.summarize(document)["words"]
    store.save(document)
    log.info("created document %s (%s, %s sentences)", document["id"], doc_title, len(document["sentences"]))
    return _document_payload(document)


@app.get("/api/documents/{doc_id}")
def api_document(doc_id: str, mode: Optional[str] = None) -> dict[str, Any]:
    document = store.load(doc_id)
    if not document:
        raise HTTPException(404, "Document not found.")
    return _document_payload(document, mode)


@app.delete("/api/documents/{doc_id}")
def api_document_delete(doc_id: str) -> dict[str, Any]:
    return {"deleted": store.delete(doc_id)}


@app.get("/api/documents/{doc_id}/playback")
def api_playback(doc_id: str, mode: Optional[str] = None) -> dict[str, Any]:
    document = store.load(doc_id)
    if not document:
        raise HTTPException(404, "Document not found.")
    cfg = load_config()
    plan_mode = mode or ("skim" if cfg.get("modes", {}).get("skim") else "full")
    playback = _playback(document, plan_mode)
    return {
        "playback": playback,
        "position": document.get("position", 0),
        "mode": plan_mode,
        "metrics": engine.speed_report(),
    }


@app.post("/api/documents/{doc_id}/position")
async def api_position(doc_id: str, request: Request) -> dict[str, Any]:
    body = await request.json()
    document = store.load(doc_id)
    if not document:
        raise HTTPException(404, "Document not found.")
    try:
        index = max(0, min(int(body.get("sentence_index", 0)), len(document["sentences"]) - 1))
    except Exception as exc:
        raise HTTPException(400, "sentence_index must be a number.") from exc
    document["position"] = index
    store.save(document)
    return {"position": index}


@app.post("/api/documents/{doc_id}/bookmarks")
async def api_bookmark_add(doc_id: str, request: Request) -> dict[str, Any]:
    body = await request.json()
    document = store.load(doc_id)
    if not document:
        raise HTTPException(404, "Document not found.")
    index = max(0, min(int(body.get("sentence_index", 0)), len(document["sentences"]) - 1))
    bookmark = {
        "id": hashlib.sha256(f"{time.time()}-{index}".encode()).hexdigest()[:8],
        "sentence_index": index,
        "label": str(body.get("label") or document["sentences"][index]["text"][:80]),
        "created": time.time(),
    }
    document.setdefault("bookmarks", []).append(bookmark)
    store.save(document)
    return {"bookmarks": document["bookmarks"], "bookmark": bookmark}


@app.delete("/api/documents/{doc_id}/bookmarks/{bookmark_id}")
def api_bookmark_delete(doc_id: str, bookmark_id: str) -> dict[str, Any]:
    document = store.load(doc_id)
    if not document:
        raise HTTPException(404, "Document not found.")
    document["bookmarks"] = [b for b in document.get("bookmarks", []) if b.get("id") != bookmark_id]
    store.save(document)
    return {"bookmarks": document["bookmarks"]}


@app.get("/api/audio/{doc_id}/{key}")
def api_audio(doc_id: str, key: str) -> Response:
    document = store.load(doc_id)
    if not document:
        raise HTTPException(404, "Document not found.")
    unit, _ = _find_unit(document, key)
    audio = engine.padded(unit)
    if audio is None:
        _require_model()
        state = engine.ensure(unit)
        if state.get("state") == "error":
            raise HTTPException(502, state.get("error") or "Generation failed.")
        return JSONResponse(
            {"state": state.get("state", "queued"), "key": key},
            status_code=202,
            headers={"Retry-After": "1"},
        )
    return Response(content=audio, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@app.post("/api/prefetch")
async def api_prefetch(request: Request) -> dict[str, Any]:
    body = await request.json()
    document = store.load(str(body.get("doc_id") or ""))
    if not document:
        raise HTTPException(404, "Document not found.")
    mode = str(body.get("mode") or "full")
    start = max(0, int(body.get("start", 0)))
    count = max(1, min(int(body.get("count", 2)), 10))
    playback = _playback(document, mode)
    units = playback["units"][start:start + count]
    _require_model()
    keys = engine.enqueue(units)
    return {"queued": keys, "count": len(keys)}


@app.get("/api/teacher")
def api_teacher() -> dict[str, Any]:
    """Whether the teacher can explain, which free models exist, and the styles."""
    return teacher.status()


@app.post("/api/teacher/explain")
async def api_teacher_explain(request: Request) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Send a JSON object.")
    doc_id = str(body.get("doc_id") or "")
    try:
        index = int(body.get("sentence_index", 0))
    except Exception as exc:
        raise HTTPException(400, "sentence_index must be a number.") from exc
    try:
        result = teacher.explain(
            doc_id,
            index,
            style=str(body.get("style") or "explain"),
            force=bool(body.get("force")),
        )
    except LLMError as exc:
        raise HTTPException(exc.code, exc.message) from exc
    # Start the speech now so it is usually ready by the time the text is read.
    unit = teacher.aside_unit(result["text"])
    result["audio_key"] = engine.key_for(unit)
    engine.ensure(unit)
    return result


@app.get("/api/teacher/audio/{doc_id}/{key}")
def api_teacher_audio(doc_id: str, key: str) -> Response:
    """The spoken aside, served through the same queue and cache as the book."""
    try:
        text = teacher.text_for(doc_id, key)
    except LLMError as exc:
        raise HTTPException(exc.code, exc.message) from exc
    unit = teacher.aside_unit(text)
    audio = engine.padded(unit)
    if audio is None:
        _require_model()
        state = engine.ensure(unit)
        if state.get("state") == "error":
            raise HTTPException(502, state.get("error") or "Generation failed.")
        return JSONResponse(
            {"state": state.get("state", "queued"), "key": key},
            status_code=202,
            headers={"Retry-After": "1"},
        )
    return Response(
        content=audio, media_type="audio/wav", headers={"Cache-Control": "no-store"}
    )


@app.get("/api/teacher/{doc_id}/cached")
def api_teacher_cached(doc_id: str) -> dict[str, Any]:
    return teacher.list_cached(doc_id)


@app.get("/api/teacher/{doc_id}/outline")
def api_teacher_outline(doc_id: str) -> dict[str, Any]:
    """The whole-book study guide: every part, and what is already explained."""
    try:
        return teacher.outline(doc_id)
    except LLMError as exc:
        raise HTTPException(exc.code, exc.message) from exc


@app.post("/api/teacher/lecture")
async def api_teacher_lecture(request: Request) -> dict[str, Any]:
    """Explain one whole part of the book, ready to be spoken."""
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Send a JSON object.")
    try:
        part_index = int(body.get("part_index", 0))
    except Exception as exc:
        raise HTTPException(400, "part_index must be a number.") from exc
    try:
        result = teacher.lecture(
            str(body.get("doc_id") or ""),
            part_index,
            force=bool(body.get("force")),
        )
    except LLMError as exc:
        raise HTTPException(exc.code, exc.message) from exc
    # Start the speech now so it is usually ready by the time the part plays.
    unit = teacher.aside_unit(result["text"])
    result["audio_key"] = engine.key_for(unit)
    engine.ensure(unit)
    return result


@app.post("/api/voice/test")
async def api_voice_test(request: Request) -> Response:
    body = await request.json()
    text = str(body.get("text") or "This is a test of the selected voice. It should sound natural, warm, and clear.")
    cfg = load_config()
    _require_model()
    if cfg.get("dev", {}).get("silent_audio"):
        from .audio import silence, wav_bytes

        return Response(content=wav_bytes(frames=silence(2.4)), media_type="audio/wav")
    try:
        data = tts.speak(
            text,
            voice=tts.voice_for(cfg),
            speed=float(cfg.get("delivery", {}).get("base_speed", 0.96)),
            language=str(cfg.get("voice", {}).get("language") or "English"),
            timeout=float(cfg.get("voice_studio", {}).get("request_timeout_s", 600)),
        )
    except tts.TTSError as exc:
        raise HTTPException(exc.code, exc.message) from exc
    return Response(content=data, media_type="audio/wav")


class ExportJob:
    def __init__(self, document: dict[str, Any], mode: str, start: int, end: int, fmt: str) -> None:
        self.id = hashlib.sha256(f"{time.time()}-{document['id']}".encode()).hexdigest()[:12]
        self.document = document
        self.mode = mode
        self.start = start
        self.end = end
        self.fmt = fmt
        self.state = "queued"
        self.done = 0
        self.total = 0
        self.error: Optional[str] = None
        self.path: Optional[Path] = None

    def payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "state": self.state,
            "done": self.done,
            "total": self.total,
            "error": self.error,
            "url": f"/api/exports/{self.path.name}" if self.path else None,
            "format": self.fmt,
        }

    def run(self) -> None:
        self.state = "running"
        try:
            units = _playback(self.document, self.mode)["units"]
            selected = [
                unit for unit in units
                if any(self.start <= sid <= self.end for sid in unit.get("sentence_ids", []))
            ]
            self.total = len(selected)
            if not selected:
                raise RuntimeError("Nothing to export in that range.")
            parts = []
            for unit in selected:
                if self.state == "cancelled":
                    return
                engine.wait_ready(unit)
                padded = engine.padded(unit)
                if padded:
                    parts.append(padded)
                self.done += 1
            from .audio import concat_wavs

            wav_path = EXPORT_DIR / f"{self.id}.wav"
            wav_path.write_bytes(concat_wavs(parts))
            if self.fmt == "mp3":
                ffmpeg = shutil.which("ffmpeg")
                if not ffmpeg:
                    self.format_note = "ffmpeg was not found; exported WAV instead."
                    self.path = wav_path
                    self.fmt = "wav"
                else:
                    mp3_path = EXPORT_DIR / f"{self.id}.mp3"
                    import subprocess

                    subprocess.run(
                        [ffmpeg, "-y", "-i", str(wav_path), "-codec:a", "libmp3lame", "-qscale:a", "2", str(mp3_path)],
                        check=True,
                        capture_output=True,
                    )
                    self.path = mp3_path
            else:
                self.path = wav_path
            self.state = "done"
        except Exception as exc:  # noqa: BLE001
            log.warning("export failed: %s", exc)
            self.error = str(exc)
            self.state = "error"


_EXPORTS: dict[str, ExportJob] = {}


@app.post("/api/export")
async def api_export(request: Request) -> dict[str, Any]:
    body = await request.json()
    document = store.load(str(body.get("doc_id") or ""))
    if not document:
        raise HTTPException(404, "Document not found.")
    sentences = document.get("sentences", [])
    start = max(0, int(body.get("from", 0)))
    end = min(len(sentences) - 1, int(body.get("to", len(sentences) - 1)))
    fmt = str(body.get("format") or load_config().get("export", {}).get("format") or "wav").lower()
    if fmt not in ("wav", "mp3"):
        raise HTTPException(400, "Format must be wav or mp3.")
    _require_model()
    job = ExportJob(document, str(body.get("mode") or "full"), start, end, fmt)
    _EXPORTS[job.id] = job
    threading.Thread(target=job.run, name=f"export-{job.id}", daemon=True).start()
    return {"job": job.payload()}


@app.get("/api/export/{job_id}")
def api_export_status(job_id: str) -> dict[str, Any]:
    job = _EXPORTS.get(job_id)
    if not job:
        raise HTTPException(404, "Export job not found.")
    payload = job.payload()
    if getattr(job, "format_note", None):
        payload["note"] = job.format_note
    return payload


@app.get("/api/exports/{filename}")
def api_export_download(filename: str) -> FileResponse:
    path = EXPORT_DIR / Path(filename).name
    if not path.exists():
        raise HTTPException(404, "Export not found.")
    media = "audio/mpeg" if path.suffix == ".mp3" else "audio/wav"
    return FileResponse(path, media_type=media, filename=path.name)


@app.get("/api/logs")
def api_logs(lines: int = 120) -> dict[str, Any]:
    path = APP_DIR / "data" / "logs" / "readaloud.log"
    if not path.exists():
        return {"lines": []}
    content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return {"lines": content[-max(1, min(lines, 500)):], "path": str(path)}


@app.get("/api/wav-info")
def api_wav_info(doc_id: str, key: str) -> dict[str, Any]:
    document = store.load(doc_id)
    if not document:
        raise HTTPException(404, "Document not found.")
    unit, _ = _find_unit(document, key)
    audio = engine.padded(unit)
    if audio is None:
        return {"ready": False}
    info = wav_info(audio)
    info["ready"] = True
    return info

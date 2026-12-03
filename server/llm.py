"""OpenRouter client for the teacher's spoken explanations.

The reader can already turn text into speech; this module supplies the other
half of teaching: turning a dense sentence into a short, plain-language
explanation. It calls OpenRouter's OpenAI-compatible API with free models and
never invents facts beyond the passage it is given.

Explanations are cached per document, so pressing Explain twice on the same
sentence costs nothing the second time.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any, Optional

from .config import DOCS_DIR, load_config
from .log import get_logger

log = get_logger("readaloud.llm")

DEFAULT_BASE = "https://openrouter.ai/api/v1"
# A good general instruct model on the free tier. The settings picker lists
# every free model, and we fall back to OpenRouter's own free router if this
# one is unavailable.
DEFAULT_MODEL = "google/gemma-4-26b-a4b-it:free"
FALLBACK_MODEL = "openrouter/free"

_MODEL_CACHE: dict[str, Any] = {"at": 0.0, "payload": None}
_MODEL_TTL_S = 600.0

STYLE_INSTRUCTIONS = {
    "explain": (
        "Explain this sentence so a first-year university student understands it. "
        "Say what it means and why it matters in this section."
    ),
    "simpler": (
        "Explain it again more simply, as if the student is stuck. Use everyday words "
        "and one short, concrete analogy."
    ),
    "example": (
        "Give one concrete, realistic example that makes this sentence understandable. "
        "Keep it short and tie it back to the sentence."
    ),
    "steps": (
        "Break the idea into two or three steps. Start with 'First', then 'Then', "
        "then 'Finally', and keep each step to one short sentence."
    ),
}


class LLMError(Exception):
    """A readable failure, with the HTTP status the API should use."""

    def __init__(self, message: str, code: int = 502) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _settings(cfg: dict[str, Any]) -> dict[str, Any]:
    """Teacher settings, falling back to the older `llm` block."""
    teacher = cfg.get("teacher") or {}
    legacy = cfg.get("llm") or {}
    merged = dict(legacy)
    merged.update({k: v for k, v in teacher.items() if v not in (None, "")})
    return merged


def _key(cfg: Optional[dict[str, Any]] = None) -> str:
    cfg = cfg or load_config()
    return str(
        _settings(cfg).get("api_key")
        or os.environ.get("OPENROUTER_API_KEY")
        or ""
    ).strip()


def _base(cfg: Optional[dict[str, Any]] = None) -> str:
    cfg = cfg or load_config()
    base = str(_settings(cfg).get("base_url") or DEFAULT_BASE).strip()
    return base.rstrip("/")


def _model(cfg: Optional[dict[str, Any]] = None) -> str:
    cfg = cfg or load_config()
    return str(_settings(cfg).get("model") or DEFAULT_MODEL).strip()


def _call(
    method: str,
    path: str,
    *,
    payload: Optional[dict[str, Any]] = None,
    timeout: float = 60.0,
    auth: bool = True,
) -> Any:
    key = _key()
    if auth and not key:
        raise LLMError(
            "No OpenRouter API key yet. Add one in Settings → Teacher. "
            "Free keys are at openrouter.ai → Keys.",
            code=409,
        )
    url = f"{_base()}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Content-Type": "application/json",
        "HTTP-Referer": "http://127.0.0.1:8765",
        "X-Title": "ReadAloud",
    }
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            return json.loads(body.decode("utf-8", "replace")) if body else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        detail = body
        try:
            parsed = json.loads(body)
            err = parsed.get("error")
            if isinstance(err, dict):
                detail = err.get("message") or body
            elif isinstance(err, str):
                detail = err
            elif parsed.get("message"):
                detail = parsed["message"]
        except Exception:
            pass
        text = str(detail)[:300]
        if exc.code == 401:
            raise LLMError(
                "OpenRouter rejected the key. Create a new one at openrouter.ai → Keys."
            ) from exc
        if exc.code == 402:
            raise LLMError("OpenRouter says this key has no credit left.") from exc
        if exc.code == 429:
            raise LLMError(
                "OpenRouter is rate-limiting this free model. Wait a few seconds, "
                "or choose another free model in Settings → Teacher."
            ) from exc
        if exc.code == 404:
            raise LLMError(f"That model is not available on OpenRouter: {text}") from exc
        raise LLMError(f"OpenRouter error {exc.code}: {text}") from exc
    except urllib.error.URLError as exc:
        raise LLMError(f"Could not reach OpenRouter ({exc.reason}).") from exc
    except TimeoutError as exc:
        raise LLMError("OpenRouter took too long to answer. Try again.") from exc


def models(force: bool = False) -> list[dict[str, Any]]:
    """Every free text model OpenRouter currently offers."""
    now = time.time()
    if not force and _MODEL_CACHE["payload"] is not None and now - _MODEL_CACHE["at"] < _MODEL_TTL_S:
        return list(_MODEL_CACHE["payload"])
    try:
        data = _call("GET", "/models", timeout=25, auth=False)
    except LLMError as exc:
        log.debug("free model list unavailable: %s", exc)
        return []
    rows: list[dict[str, Any]] = []
    for entry in (data or {}).get("data", []):
        pricing = entry.get("pricing") or {}
        if str(pricing.get("prompt")) != "0" or str(pricing.get("completion")) != "0":
            continue
        arch = entry.get("architecture") or {}
        outputs = arch.get("output_modalities") or []
        if outputs and "text" not in outputs:
            continue
        model_id = entry.get("id")
        if not model_id:
            continue
        rows.append(
            {
                "id": model_id,
                "name": entry.get("name") or model_id,
                "context": entry.get("context_length"),
            }
        )
    rows.sort(key=lambda row: row["id"])
    _MODEL_CACHE.update({"at": now, "payload": rows})
    return list(rows)


def readiness(force: bool = False) -> dict[str, Any]:
    cfg = load_config()
    payload: dict[str, Any] = {
        "provider": "openrouter",
        "connected": False,
        "state": "no_key",
        "can_generate": False,
        "enabled": bool(cfg.get("teacher", {}).get("enabled", True)),
        "model": _model(cfg),
        "base_url": _base(cfg),
        "models": [],
        "message": (
            "No OpenRouter API key yet. Add one in Settings → Teacher; "
            "free keys are at openrouter.ai → Keys."
        ),
    }
    if not _key(cfg):
        return payload
    rows = models(force=force)
    if not rows:
        payload.update(
            {
                "state": "offline",
                "message": "The key is set, but OpenRouter's free model list did not load.",
            }
        )
        return payload
    payload.update(
        {
            "connected": True,
            "state": "ready",
            "can_generate": True,
            "models": rows,
            "message": f"OpenRouter ready · {len(rows)} free models available.",
        }
    )
    return payload


def _clean(text: str) -> str:
    text = (text or "").strip()
    # Models often prepend a conversational opener even when told not to.
    text = re.sub(r"^(sure|certainly|of course|here'?s?[^.]*\.)\s*", "", text, flags=re.I)
    # Strip reasoning leakage from free models.
    text = re.sub(r"^(We need to|Here'?s? an?|The response|Okay,|Let me|Thinking:|Reasoning:).*?[\.\n]", "", text, flags=re.I)
    # Strip meta-commentary.
    text = re.sub(r"^(Section:|Passage:|Sentence to explain:|Task:).*?[\.\n]", "", text, flags=re.I)
    # If it's still the raw reasoning trace, try to extract the actual explanation.
    # Reasoning traces often end with the actual answer after "Draft:" or the last paragraph.
    if len(text) > 300:
        # Split into paragraphs and take the last substantial one.
        paragraphs = [p.strip() for p in text.split("\n") if p.strip()]
        for para in reversed(paragraphs):
            if 40 <= len(para) <= 800 and not para.lower().startswith(("key points", "word count", "draft:", "let's draft", "count words")):
                text = para
                break
    # Also try to extract from "explanation:" patterns
    if "explanation:" in text.lower():
        parts = re.split(r"explanation:\s*", text, flags=re.I)
        if len(parts) > 1:
            text = parts[-1]
    text = re.sub(r"[*_#`>]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def explain(
    sentence: str,
    *,
    context: str = "",
    heading: str = "",
    style: str = "explain",
    model: Optional[str] = None,
    timeout: Optional[float] = None,
) -> dict[str, Any]:
    """Return a short spoken explanation of one sentence."""
    cfg = load_config()
    chosen = (model or _model(cfg)).strip()
    instruction = STYLE_INSTRUCTIONS.get(style) or STYLE_INSTRUCTIONS["explain"]
    system = (
        "You are a patient first-year university tutor. The student is listening to "
        "a textbook through text-to-speech and cannot see the page, so write spoken "
        "English only: no markdown, no bullet characters, no headings, no lists. "
        "Answer in 70 to 110 words. Define every technical term you use. Stay strictly "
        "with what the passage says: if it does not explain why something is true, say "
        "the book does not explain it here instead of inventing a reason.\n\n"
        "CRITICAL: Output ONLY the final explanation. No reasoning. No analysis. "
        "No plan. No meta-commentary. Do not say 'Here is' or 'I will'. "
        "Just the explanation text, ready to be spoken aloud."
    )
    parts = []
    if heading:
        parts.append(f"Section: {heading}")
    if context:
        parts.append(f"Passage: {context}")
    parts.append(f"Sentence to explain: {sentence}")
    parts.append(f"Task: {instruction}")
    user = "\n\n".join(parts)

    body = {
        "model": chosen,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0.3,
        "max_tokens": 2000,
    }
    wait = float(timeout or _settings(cfg).get("timeout_s") or 60)
    try:
        data = _call("POST", "/chat/completions", payload=body, timeout=wait)
    except LLMError as exc:
        # Free models come and go; let OpenRouter pick a working one.
        if chosen != FALLBACK_MODEL and exc.code in (404, 429, 503):
            log.info("model %s unavailable (%s); retrying with %s", chosen, exc.code, FALLBACK_MODEL)
            body["model"] = FALLBACK_MODEL
            data = _call("POST", "/chat/completions", payload=body, timeout=wait)
            chosen = FALLBACK_MODEL
        else:
            raise
    choices = (data or {}).get("choices") or []
    if not choices:
        raise LLMError("OpenRouter returned no explanation. Try again.")
    message = choices[0].get("message") or {}
    # Some free models (reasoning models) put output in `reasoning` not `content`.
    text = str(message.get("content") or message.get("reasoning") or "")
    text = _clean(text)
    if len(text) < 20:
        raise LLMError("The model returned an empty explanation. Try another free model.")
    return {"text": text, "model": chosen, "style": style}


def cache_path(doc_id: str):
    return DOCS_DIR / f"{doc_id}.explanations.json"


def load_cache(doc_id: str) -> dict[str, Any]:
    path = cache_path(doc_id)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - a corrupt cache must not break reading
        return {}


def save_cache(doc_id: str, data: dict[str, Any]) -> None:
    try:
        cache_path(doc_id).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        log.debug("could not save explanation cache: %s", exc)


def cache_key(sentence: str, style: str, model: str) -> str:
    raw = json.dumps(
        {"s": sentence, "style": style, "model": model}, ensure_ascii=False, sort_keys=True
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]

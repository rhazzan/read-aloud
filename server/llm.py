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

# Bumped whenever the prompt or the parser changes. It is part of the cache
# key, so explanations written by an older, worse prompt are never reused.
PROMPT_VERSION = 3

# Below this many billion parameters, free models cannot hold a teaching task
# together: they echo the prompt, number their own words, or answer with their
# chain of thought. They are hidden from the picker.
MIN_PARAMS_B = 3.0

_MODEL_CACHE: dict[str, Any] = {"at": 0.0, "payload": None}
_MODEL_TTL_S = 600.0

# style -> (task, minimum words, maximum words)
STYLE_INSTRUCTIONS = {
    "explain": (
        "Explain what this sentence means and why it matters in this part of the book.",
        70,
        110,
    ),
    "simpler": (
        "Say the same thing again in everyday words, with one short, concrete analogy.",
        45,
        80,
    ),
    "example": (
        "Give one concrete, realistic example that makes this sentence clear.",
        45,
        80,
    ),
    "steps": (
        "Break the idea into two or three steps, in the order a student should follow.",
        50,
        90,
    ),
    "walkthrough": (
        "Teach this whole part of the book. Say what it is about, walk through its "
        "main points in order, and explain why they matter. Do not skip the middle: "
        "the student is following the page and needs the thread of the argument.",
        150,
        240,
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
    chosen = str(_settings(cfg).get("model") or DEFAULT_MODEL).strip()
    # Sub-3B free models cannot hold a teaching task together; they answer with
    # their own reasoning. A leftover choice from the picker is upgraded.
    if 0 < _params_billions(chosen) < MIN_PARAMS_B:
        log.info("model %s is too small to teach; using %s", chosen, DEFAULT_MODEL)
        return DEFAULT_MODEL
    return chosen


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
                "OpenRouter rejected the key. Create a new one at openrouter.ai → Keys.",
                code=401,
            ) from exc
        if exc.code == 402:
            raise LLMError("OpenRouter says this key has no credit left.", code=402) from exc
        if exc.code == 429:
            raise LLMError(
                "OpenRouter is rate-limiting this free model. Wait a few seconds, "
                "or choose another free model in Settings → Teacher.",
                code=429,
            ) from exc
        if exc.code == 404:
            raise LLMError(f"That model is not available on OpenRouter: {text}", code=404) from exc
        raise LLMError(f"OpenRouter error {exc.code}: {text}") from exc
    except urllib.error.URLError as exc:
        raise LLMError(f"Could not reach OpenRouter ({exc.reason}).") from exc
    except TimeoutError as exc:
        raise LLMError("OpenRouter took too long to answer. Try again.") from exc


def _params_billions(model_id: str) -> float:
    """Rough parameter count read from a model id ("gemma-3-27b-it" -> 27)."""
    name = str(model_id or "").split(":")[0]
    sizes = re.findall(r"(?<![\w.])(\d+(?:\.\d+)?)\s*b(?=[\b\-]|$)", name, re.I)
    return max((float(size) for size in sizes), default=0.0)


def models(force: bool = False) -> list[dict[str, Any]]:
    """Every free text model OpenRouter currently offers, biggest first."""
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
                "params": _params_billions(model_id),
            }
        )
    # Tiny free models are the ones that answer with their own reasoning. Keep
    # them out of the picker, but never return an empty list because of it.
    usable = [row for row in rows if not row["params"] or row["params"] >= MIN_PARAMS_B]
    rows = usable or rows
    rows.sort(key=lambda row: (-(row["params"] or 0), row["id"]))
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


_SYSTEM = (
    "You are a teacher talking out loud to one student. The student is listening, "
    "not reading, so write the way people speak: plain sentences, no lists, no "
    "headings, no markdown, no stage directions. Explain only what the passage "
    "says. When the book leaves something unexplained, say so plainly instead of "
    "inventing a reason. Begin speaking immediately: the first word of your reply "
    "is already part of the explanation."
)

# Free models rate-limit per model, not per account, so a short ladder finds a
# working one without sending the student to Settings every time.
RETRY_MODELS = (
    DEFAULT_MODEL,
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    FALLBACK_MODEL,
)

# Sentences a model says to itself while working out the answer. Any of these in
# a finished reply means we were handed the reasoning trace, not the lesson.
_META_PATTERNS = (
    r"\bword count\b",
    r"\bdid i use\b",
    r"\bthe instructions?\b",
    r"\bthe requirements?\b",
    r"\bneed to check\b",
    r"\blet me check\b",
    r"\bthe response should\b",
    r"\btotal words?\b",
    r"\bwithin \d+ words\b",
    r"\bthe user wants\b",
    r"\bmy (?:answer|reply)\b",
    r"\bwe need to\b",
)


def _meta_score(text: str) -> int:
    return sum(1 for pattern in _META_PATTERNS if re.search(pattern, text or "", re.I))


def _clean(text: str) -> str:
    text = (text or "").strip()
    text = re.sub(r"\[\d+\]", "", text)
    text = re.sub(r"[*_#`>]+", "", text)
    # Tiny models dribble counters between words: "In(1) this2 part3 of4".
    # Only touch it when the pattern is dense, so real numbers survive.
    if len(re.findall(r"(?<=[A-Za-z])\(?\d+\)?(?=[\s.,;:!?]|$)", text)) >= 5:
        text = re.sub(r"(?<=[A-Za-z])\(?\d+\)?(?=[\s.,;:!?]|$)", "", text)
    # A label the model put in front of the answer ("Explanation: ...").
    text = re.sub(r"^(explanation|answer|response|teacher)\s*[:\-—]\s*", "", text, flags=re.I)
    text = re.sub(r'^["“\']|["”\']$', "", text.strip())
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _user_prompt(
    text: str,
    *,
    context: str = "",
    heading: str = "",
    style: str = "explain",
) -> str:
    instruction, low, high = STYLE_INSTRUCTIONS.get(style) or STYLE_INSTRUCTIONS["explain"]
    blocks: list[str] = []
    if heading:
        blocks.append(f"Section: {heading}")
    if style == "walkthrough":
        blocks.append(f"Part of the book:\n{text}")
    else:
        if context:
            blocks.append(f"Surrounding passage:\n{context}")
        blocks.append(f"Sentence:\n{text}")
    task = instruction[0].lower() + instruction[1:]
    blocks.append(f"Now {task} Speak for {low} to {high} words.")
    return "\n\n".join(blocks)


def _complete(model: str, messages: list[dict[str, str]], wait: float) -> str:
    body = {
        "model": model,
        "messages": messages,
        "temperature": 0.4,
        "max_tokens": 900,
        # Without this, reasoning models hand back their whole chain of thought
        # and it used to be read aloud as the explanation.
        "reasoning": {"exclude": True},
        "include_reasoning": False,
    }
    data = _call("POST", "/chat/completions", payload=body, timeout=wait)
    choices = (data or {}).get("choices") or []
    if not choices:
        return ""
    message = choices[0].get("message") or {}
    return str(message.get("content") or "")


def explain(
    sentence: str,
    *,
    context: str = "",
    heading: str = "",
    style: str = "explain",
    model: Optional[str] = None,
    timeout: Optional[float] = None,
) -> dict[str, Any]:
    """Return spoken teaching text for one sentence or one part of a book."""
    cfg = load_config()
    chosen = (model or _model(cfg)).strip()
    wait = float(timeout or _settings(cfg).get("timeout_s") or 60)
    messages = [
        {"role": "system", "content": _SYSTEM},
        {
            "role": "user",
            "content": _user_prompt(sentence, context=context, heading=heading, style=style),
        },
    ]

    text = ""
    used = chosen
    last_error: Optional[LLMError] = None
    for candidate in dict.fromkeys((chosen, *RETRY_MODELS)):
        try:
            raw = _complete(candidate, messages, wait)
        except LLMError as exc:
            # Free models come and go; move along the ladder.
            if exc.code in (404, 429, 503):
                log.info("model %s unavailable (%s); trying the next one", candidate, exc.code)
                last_error = exc
                continue
            raise
        cleaned = _clean(raw)
        if len(cleaned) >= 20 and _meta_score(cleaned) < 2:
            text, used = cleaned, candidate
            break
        log.info(
            "discarding %s output (%s chars, %s meta markers)",
            candidate,
            len(cleaned),
            _meta_score(cleaned),
        )

    if not text:
        if last_error is not None and last_error.code == 429:
            raise LLMError(
                "Every free model tried is rate-limiting right now. Wait a minute, "
                "or add a little credit at openrouter.ai to raise the daily limit."
            )
        raise LLMError(
            "The free models kept talking about the task instead of explaining it. "
            "Pick another model in Settings → Teacher, then try again."
        )
    return {"text": text, "model": used, "style": style}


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
        {"s": sentence, "style": style, "model": model, "v": PROMPT_VERSION},
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def lecture_key(text: str, style: str) -> str:
    """Cache key for whole-part lectures.

    Deliberately model-independent: free models come and go, and a student who
    has already explained ten parts should not lose them because the model
    picker moved. PROMPT_VERSION still invalidates output from older prompts.
    """
    raw = json.dumps(
        {"s": text, "style": style, "lecture": 1, "v": PROMPT_VERSION},
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]

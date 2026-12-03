"""Offline checks for the teacher layer.

No network and no speech engine: the OpenRouter call is replaced with a stub, so
this proves the context window, the prompt shape, the cache, the audio unit and
the error messages without spending a key.

    .venv\\Scripts\\python.exe tests\\teacher.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="readaloud-teacher-"))
os.environ["READALOUD_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import llm, store, teacher  # noqa: E402
from server.chunker import build_document  # noqa: E402

checks = 0


def ok(label: str, condition: bool, detail: str = "") -> None:
    global checks
    checks += 1
    if not condition:
        raise SystemExit(f"FAIL {label} {detail}")
    print(f"  ok  {label}")


def build() -> dict:
    blocks = [
        {"kind": "heading", "text": "Chapter 3: Cell Respiration", "level": 1},
        {
            "kind": "paragraph",
            "text": (
                "Glycolysis splits one glucose molecule into two pyruvate molecules. "
                "This happens in the cytoplasm and needs no oxygen. "
                "The net gain is two ATP and two NADH."
            ),
        },
        {"kind": "heading", "text": "3.1 The Krebs cycle", "level": 2},
        {
            "kind": "paragraph",
            "text": (
                "The Krebs cycle takes place in the mitochondrial matrix. "
                "Each turn releases two carbon dioxide molecules. "
                "It also produces three NADH, one FADH2 and one ATP."
            ),
        },
    ]
    doc = build_document("Respiration notes", blocks, source="text")
    doc["id"] = "abc123def456"
    return store.save(doc)


doc = build()
print("context")
ctx = teacher.context(doc, 5)
ok("target sentence is the right one", "Krebs cycle takes place" in ctx["sentence"], ctx["sentence"])
ok("heading is the nearest one", ctx["heading"] == "3.1 The Krebs cycle", ctx["heading"])
ok("passage drops the target sentence", "Krebs cycle takes place" not in ctx["passage"], ctx["passage"])
ok("passage keeps neighbours", "mitochondrial matrix" not in ctx["passage"] and "carbon dioxide" in ctx["passage"], ctx["passage"])
ok("passage is bounded", len(ctx["passage"]) <= 900, str(len(ctx["passage"])))

print("aside unit")
unit = teacher.aside_unit("This sentence means that the cell releases energy.")
ok("unit looks like a playback unit", unit["mode"] == "aside" and unit["tts_text"].startswith("This sentence"))
ok("aside speed is clamped", 0.7 <= unit["plan"]["speed"] <= 1.2, str(unit["plan"]["speed"]))
ok("aside has a breathing tail", unit["plan"]["post_ms"] >= 300)

print("explain + cache")
calls = {"n": 0}


def fake_explain(sentence, *, context="", heading="", style="explain", model=None, timeout=None):
    calls["n"] += 1
    return {"text": f"Stub explanation of: {sentence[:40]}", "model": "stub/free", "style": style}


real = llm.explain
llm.explain = fake_explain
try:
    first = teacher.explain(doc["id"], 5, style="explain")
    ok("first call hits the model", calls["n"] == 1, str(calls))
    ok("explanation is returned", "Stub explanation" in first["text"], first["text"])
    ok("not cached on first call", first["cached"] is False)
    ok("audio key points at real audio", len(first["audio_key"]) == 64, first["audio_key"])
    second = teacher.explain(doc["id"], 5, style="explain")
    ok("second call is served from cache", second["cached"] is True and calls["n"] == 1)
    ok("cache returns the same text", second["text"] == first["text"])
    forced = teacher.explain(doc["id"], 5, style="explain", force=True)
    ok("force bypasses the cache", forced["cached"] is False and calls["n"] == 2)
    other = teacher.explain(doc["id"], 5, style="simpler")
    ok("a different style is a different entry", other["key"] != first["key"])
    ok("cached list sees both styles", teacher.list_cached(doc["id"])["count"] == 2)
    ok("text_for returns the saved text", teacher.text_for(doc["id"], first["key"]) == first["text"])
finally:
    llm.explain = real

print("errors")
try:
    teacher.text_for(doc["id"], "nope")
except llm.LLMError as exc:
    ok("missing explanation is a 404", exc.code == 404, str(exc.code))
try:
    teacher.explain("does-not-exist", 0)
except llm.LLMError as exc:
    ok("missing document is a 404", exc.code == 404, str(exc.code))
clamped = teacher.context(doc, 9999)
ok(
    "out-of-range sentence clamps instead of crashing",
    clamped["index"] == len(doc["sentences"]) - 1,
    str(clamped["index"]),
)

print("readiness without a key")
status = llm.readiness()
ok("no key is reported as no_key", status["state"] == "no_key", status["state"])
ok("message names the fix", "openrouter.ai" in status["message"], status["message"])
try:
    llm.explain("hello")
except llm.LLMError as exc:
    ok("explaining without a key is a 409", exc.code == 409, str(exc.code))

print("cleanup")
ok("plain text keeps no markdown", llm._clean("**Bold** and `code`") == "Bold and code", llm._clean("**Bold** and `code`"))
ok("chatter is stripped", not llm._clean("Sure. Here is an explanation.").lower().startswith("sure"), llm._clean("Sure. Here is an explanation."))

print(f"\nTEACHER CHECKS PASSED ({checks} checks)")

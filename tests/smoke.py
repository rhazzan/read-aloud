"""End-to-end smoke tests for ReadAloud. Run: .venv\\Scripts\\python.exe tests\\smoke.py"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import store
from server.chunker import build_document
from server.clean import clean_blocks, classify
from server.config import load_config
from server.delivery import build_playback
from server.extract import extract_text
from server.speakable import speakable

BASE = "http://127.0.0.1:8765"

SAMPLE = """# Chapter 3: Working Memory

Working memory is defined as the limited-capacity system that temporarily holds
information for processing. Baddeley & Hitch (1974) proposed a multicomponent
model, e.g. a phonological loop and a visuospatial sketchpad.

- The phonological loop holds about 2 seconds of speech.
- The central executive allocates attention, i.e. it decides what to rehearse.

Fig. 2. Capacity estimates across 3 studies (n = 128).

The capacity of working memory is roughly 4 ± 1 items, not 7 ± 2 as Miller
claimed in 1956. Reaction time dropped from 850 ms to 410 ms — a 52% improvement.

## 3.1 Measuring span

Participants read 12 lists of 5 words each. Scores ranged from 20% to 95% on the
digit span test. The U.S. sample performed at 3.4 items on average, versus 3.9 in
the U.K. sample.

## References

Baddeley, A. D. (2000). The episodic buffer. Trends in Cognitive Sciences, 4(11),
417-423.
"""


def line(title: str) -> None:
    print(f"\n{'=' * 72}\n{title}\n{'=' * 72}")


def http(method: str, path: str, payload=None, raw=False):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        BASE + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = resp.read()
            if raw:
                return resp.status, body
            return resp.status, json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def test_speakable() -> None:
    line("1. Speakable text conversion (rule-based)")
    cases = [
        "Baddeley & Hitch (1974) proposed a model, e.g. a phonological loop.",
        "The capacity is roughly 4 ± 1 items, not 7 ± 2.",
        "Reaction time dropped from 850 ms to 410 ms — a 52% improvement.",
        "Scores ranged from 20% to 95% on the digit span test.",
        "He paid $12.50 for 3 kg on 12/03/2026 at 9:30 a.m.",
        "The area is 5 km^2 and the volume is 12 m^3.",
        "See Fig. 2 and Eq. 4 in Ch. 3, pp. 44-51.",
        "The U.S. sample scored 3.4 versus 3.9 in the U.K. sample.",
        "It is 1/2 of the total, or 3/4 if rounded.",
        "Use the API and the CPU; check HTTP status 404.",
    ]
    for text in cases:
        print(f"  in : {text}")
        print(f"  out: {speakable(text)}\n")


def test_document() -> dict:
    line("2. Extraction, cleaning, chunking")
    cfg = load_config()
    extracted = extract_text(SAMPLE, "Working Memory")
    print(f"  blocks extracted : {len(extracted['blocks'])}")
    blocks = clean_blocks(extracted["blocks"], cfg.get("skip", {}))
    print(f"  blocks after skip: {len(blocks)}")
    kinds = {}
    for block in blocks:
        kinds[block["kind"]] = kinds.get(block["kind"], 0) + 1
    print(f"  kinds            : {kinds}")

    doc = build_document("Working Memory", blocks, source="text")
    doc["id"] = store.new_id()
    doc["created"] = time.time()
    doc["words"] = sum(len(s["speak"].split()) for s in doc["sentences"])

    print(f"  sentences        : {len(doc['sentences'])}")
    print(f"  chunks (1-3 sent): {len(doc['chunks'])}")
    print(f"  words            : {doc['words']}")
    print(f"  sections         : {[(s['level'], s['title']) for s in doc['sections']]}")

    print("\n  -- first sentences --")
    for sentence in doc["sentences"][:5]:
        flags = [k for k, v in sentence["flags"].items() if v]
        print(f"   [{sentence['i']}] ({sentence['kind']}) flags={flags}")
        print(f"       text : {sentence['text'][:88]}")
        print(f"       speak: {sentence['speak'][:88]}")

    print("\n  -- chunk sizes --")
    for chunk in doc["chunks"]:
        print(f"   chunk {chunk['i']:2d}: {len(chunk['sentence_ids'])} sentence(s), "
              f"{len(chunk['text']):3d} chars, kind={chunk['kind']}")

    leaked = [s["text"] for s in doc["sentences"] if "episodic buffer" in s["text"]]
    print(f"\n  references skipped: {'YES' if not leaked else 'NO -> ' + str(leaked)}")

    # A single-sentence PDF-style block must survive.
    long_para = (
        "Neurons communicate through synapses. "
        "A synapse is defined as the junction between two neurons. "
        "Signals cross the synaptic cleft in about 0.5 ms. "
        "This delay matters for network timing. "
        "Myelination speeds up conduction. "
        "Multiple sclerosis damages myelin."
    )
    single = clean_blocks([{"text": long_para, "kind": "paragraph", "level": 0, "emphasis": []}], {})
    body = build_document("Synapse", single, source="text")
    sizes = [len(c["sentence_ids"]) for c in body["chunks"]]
    print(f"  chunk sizes for 6-sentence paragraph: {sizes}")
    assert all(1 <= n <= 3 for n in sizes), "chunk exceeds 3 sentences"
    assert len({s["para"] for s in body["sentences"]}) == 1, "paragraph lost"

    store.save(doc)
    print(f"\n  saved document   : {doc['id']}")
    return doc


def test_plan(doc: dict) -> None:
    line("3. Delivery plan (presets, rules, variation)")
    cfg = load_config()
    units = build_playback(doc, cfg)
    print(f"  mode={units[0]['mode'] if units else '-'} units={len(units)}")
    speeds = [u["plan"]["speed"] for u in units]
    print(f"  speed range      : {min(speeds):.2f} - {max(speeds):.2f}")
    print(f"  pauses (ms)      : {[(u['plan']['pre_ms'], u['plan']['post_ms']) for u in units[:6]]}")

    print("\n  -- per-unit plan --")
    for unit in units[:8]:
        tags = ",".join(unit["plan"]["tags"]) or "-"
        print(f"   [{unit['i']:2d}] {unit['plan']['speed']:.3f}x  "
              f"pre={unit['plan']['pre_ms']:4d} post={unit['plan']['post_ms']:4d}  "
              f"{tags:<28} {unit['text'][:52]}")

    # Same config twice must give identical plans (deterministic variation).
    again = build_playback(doc, load_config())
    same = all(a["plan"] == b["plan"] for a, b in zip(units, again))
    print(f"\n  deterministic    : {'YES' if same else 'NO'}")
    assert same

    # Skim mode must be shorter and heading-led.
    skim = build_playback(doc, load_config(), mode="skim")
    print(f"  skim units       : {len(skim)} (full={len(units)})")
    assert len(skim) <= len(units)

    # Changing expressiveness must change timing but not text.
    cfg2 = load_config()
    cfg2["delivery"]["expressiveness"] = 1.0
    hot = build_playback(doc, cfg2)
    print(f"  express=1.0 post : {[u['plan']['post_ms'] for u in hot[:4]]}")
    assert [u["text"] for u in hot] == [u["text"] for u in units]


def test_http(doc: dict) -> None:
    line("4. HTTP API")
    status, payload = http("GET", "/api/status")
    print(f"  GET  /api/status         -> {status} connected={payload.get('connected')}")
    assert status == 200

    status, payload = http("GET", "/api/documents")
    print(f"  GET  /api/documents      -> {status} count={len(payload['documents'])}")

    # The teacher must report the truth instead of pretending it can explain.
    status, payload = http("GET", "/api/teacher")
    print(f"  GET  /api/teacher        -> {status} state={payload.get('state')} enabled={payload.get('enabled')}")
    assert status == 200
    assert payload.get("state") in {"no_key", "ready", "offline"}, payload

    status, payload = http("GET", f"/api/documents/{doc['id']}")
    print(f"  GET  /api/documents/{{id}} -> {status} sentences={len(payload['document']['sentences'])}")
    units = payload["playback"]["units"]
    print(f"       playback units     : {len(units)}")

    status, payload = http("GET", f"/api/documents/{doc['id']}/playback?mode=skim")
    print(f"  GET  playback?mode=skim  -> {status} units={payload['playback']['count']}")

    status, payload = http("POST", f"/api/documents/{doc['id']}/position", {"sentence_index": 3})
    print(f"  POST position            -> {status} {payload}")

    status, payload = http("POST", f"/api/documents/{doc['id']}/bookmarks", {"sentence_index": 3})
    print(f"  POST bookmark            -> {status} count={len(payload['bookmarks'])}")

    status, payload = http("GET", "/api/presets")
    print(f"  GET  /api/presets        -> {status} {list(payload['presets'])}")

    status, payload = http("POST", "/api/presets/teacher/apply")
    print(f"  POST preset apply        -> {status} speed={payload['config']['delivery']['base_speed']}")

    status, payload = http("GET", "/api/settings")
    print(f"  GET  /api/settings       -> {status} keys={list(payload['config'])}")

    status, payload = http("PUT", "/api/settings", {"dev": {"silent_audio": True}})
    print(f"  PUT  /api/settings       -> {status} silent={payload['config']['dev']['silent_audio']}")

    # Silent practice mode: generate a chunk without any model, prove the queue.
    unit = units[0]
    print(f"\n  -- practice-mode generation (silent) --")
    t0 = time.time()
    for attempt in range(40):
        status, body = http("GET", f"/api/audio/{doc['id']}/{unit['key']}", raw=True)
        if status == 202:
            time.sleep(0.5)
            continue
        break
    elapsed = time.time() - t0
    print(f"  GET /api/audio           -> {status} {len(body)} bytes in {elapsed:.1f}s")
    if status == 200:
        assert body[:4] == b"RIFF", "not a WAV"
        print("       header            : RIFF/WAVE ok")
        # 44-byte header + frames
        import io
        import wave

        with wave.open(io.BytesIO(body), "rb") as src:
            print(f"       wav               : {src.getframerate()} Hz, "
                  f"{src.getnchannels()} ch, {src.getsampwidth() * 8} bit, "
                  f"{src.getnframes() / src.getframerate():.2f}s")

    status, payload = http("GET", f"/api/wav-info?doc_id={doc['id']}&key={unit['key']}")
    print(f"  GET /api/wav-info        -> {status} {payload}")

    # Export: concatenate cached chunks and hand them to ffmpeg.
    status, payload = http(
        "POST",
        "/api/export",
        {"doc_id": doc["id"], "from": 0, "to": 5, "format": "mp3", "mode": "full"},
    )
    job = payload["job"]
    print(f"\n  POST /api/export         -> {status} job={job['id']}")
    for _ in range(120):
        status, payload = http("GET", f"/api/export/{job['id']}")
        if payload["state"] in ("done", "error"):
            break
        time.sleep(0.5)
    print(f"  GET  /api/export/{{id}}    -> {payload['state']} "
          f"{payload.get('done')}/{payload.get('total')} note={payload.get('note')}")
    if payload.get("url"):
        status, body = http("GET", payload["url"], raw=True)
        head = body[:3]
        kind = "ID3/MP3" if head == b"ID3" or body[:2] == b"\xff\xfb" else (
            "RIFF/WAV" if head == b"RI" else f"unknown {head!r}"
        )
        print(f"  GET  {payload['url']}  -> {status} {len(body):,} bytes ({kind})")
        assert status == 200 and len(body) > 5000

    status, payload = http("GET", "/api/status")
    print(f"  metrics after           : {payload['metrics']}")

    # Restore real audio.
    http("PUT", "/api/settings", {"dev": {"silent_audio": False}})

    # Model readiness: the UI must be told the truth about the weights, and a
    # request must never quietly start a multi-gigabyte download.
    print("\n  -- model readiness --")
    status, payload = http("GET", "/api/model?refresh=true")
    print(f"  GET  /api/model          -> {status} state={payload['state']} "
          f"can_generate={payload['can_generate']} progress={payload['progress']}")
    print(f"       message: {payload['message'][:120]}")
    assert status == 200 and payload["state"] in (
        "ready", "cold", "loading", "downloading", "partial", "not_installed", "unknown", "offline"
    ), payload

    status, body = http("GET", f"/api/audio/{doc['id']}/{unit['key']}", raw=True)
    if payload["can_generate"]:
        print(f"  GET  /api/audio (real)   -> {status} {len(body):,} bytes")
    else:
        print(f"  GET  /api/audio (blocked)-> {status} {body[:120]!r}")
        # 503 = VoiceStudio itself is not running; 409 = it runs but the model
        # is not downloaded. Both must refuse rather than start a download.
        assert status in (409, 503), status

    # Practice mode must still produce a playable test tone without the model.
    http("PUT", "/api/settings", {"dev": {"silent_audio": True}})
    status, body = http("POST", "/api/voice/test", {"text": "Practice mode test."}, raw=True)
    print(f"  POST /api/voice/test     -> {status} {len(body):,} bytes "
          f"{'RIFF' if body[:4] == b'RIFF' else body[:20]!r}")
    assert status == 200 and body[:4] == b"RIFF"
    http("PUT", "/api/settings", {"dev": {"silent_audio": False}})
    http("PUT", "/api/settings", {"dev": {"silent_audio": False}})

    status, payload = http("GET", "/api/logs?lines=8")
    print(f"\n  GET /api/logs            -> {status}")
    for row in payload.get("lines", [])[-6:]:
        print(f"       {row}")

    status, payload = http("GET", "/api/nope")
    print(f"  GET /api/nope            -> {status} (expected 404)")


def main() -> int:
    test_speakable()
    doc = test_document()
    test_plan(doc)
    test_http(doc)
    line("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

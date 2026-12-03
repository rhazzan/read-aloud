"""Validate extraction against real files on this machine.

Run: .venv\\Scripts\\python.exe tests\\real_files.py
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import extract
from server.chunker import build_document
from server.clean import clean_blocks
from server.config import load_config

DOCS = Path.home() / "Documents"


def find(pattern: str) -> Path | None:
    matches = sorted(DOCS.glob(pattern), key=lambda p: p.stat().st_size)
    return matches[0] if matches else None


def show(path: Path, limit: int = 8) -> None:
    print(f"\n{'=' * 72}\n{path.name}  ({path.stat().st_size / 1e6:.1f} MB)\n{'=' * 72}")
    t0 = time.time()
    data = extract.extract(path)
    elapsed = time.time() - t0
    blocks = clean_blocks(data["blocks"], load_config().get("skip", {}))
    print(f"  title      : {data['title'][:80]}")
    print(f"  raw blocks : {len(data['blocks'])}   after skip: {len(blocks)}   ({elapsed:.1f}s)")

    doc = build_document(data["title"], blocks, source=path.suffix.lstrip("."))
    words = sum(len(s["speak"].split()) for s in doc["sentences"])
    print(f"  sentences  : {len(doc['sentences'])}")
    print(f"  chunks     : {len(doc['chunks'])}")
    print(f"  words      : {words:,}")
    print(f"  sections   : {len(doc['sections'])}")
    print(f"  est. read  : {round(words / 135)} min")

    kinds = {}
    for block in blocks:
        kinds[block["kind"]] = kinds.get(block["kind"], 0) + 1
    print(f"  kinds      : {kinds}")

    print("\n  -- first blocks --")
    for block in blocks[:limit]:
        text = block["text"].replace("\n", " ")[:100]
        print(f"   [{block['kind']:<9}] {text}")

    if doc["sections"][1:]:
        print("\n  -- section headings --")
        for section in doc["sections"][1:11]:
            print(f"   L{section['level']}  {section['title'][:70]}")

    over = [c for c in doc["chunks"] if len(c["sentence_ids"]) > 3]
    empty = [c for c in doc["chunks"] if not c["text"].strip()]
    print(f"\n  chunks over 3 sentences: {len(over)}   empty chunks: {len(empty)}")
    assert not over and not empty


def make_docx() -> Path:
    import docx

    target = Path(__file__).parent / "sample.docx"
    document = docx.Document()
    document.add_heading("Neural Networks", level=1)
    document.add_paragraph(
        "A neuron computes a weighted sum of its inputs. The activation function "
        "introduces non-linearity."
    )
    document.add_heading("Backpropagation", level=2)
    para = document.add_paragraph("Gradients flow backwards ")
    run = para.add_run("through the chain rule")
    run.bold = True
    para.add_run(" from the loss.")
    document.add_paragraph("Learning rate controls step size.", style="List Bullet")
    document.add_paragraph("Momentum smooths the update.", style="List Bullet")
    document.save(str(target))
    return target


def check_unreachable() -> None:
    print(f"\n{'=' * 72}\nError path: VoiceStudio not running\n{'=' * 72}")
    base = "http://127.0.0.1:8765"
    payload = json.dumps({"voice_studio": {"base_url": "http://127.0.0.1:9", "auto_detect": False}})
    req = urllib.request.Request(
        base + "/api/settings",
        data=payload.encode(),
        method="PUT",
        headers={"Content-Type": "application/json"},
    )
    urllib.request.urlopen(req, timeout=10).read()

    req = urllib.request.Request(
        base + "/api/voice/test",
        data=b"{}",
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(req, timeout=30)
        print("  UNEXPECTED: request succeeded")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        detail = json.loads(body).get("detail", body)
        print(f"  status : {exc.code}")
        print(f"  message: {detail}")

    # restore auto-detect
    req = urllib.request.Request(
        base + "/api/settings",
        data=json.dumps({"voice_studio": {"base_url": "", "auto_detect": True}}).encode(),
        method="PUT",
        headers={"Content-Type": "application/json"},
    )
    urllib.request.urlopen(req, timeout=10).read()
    status = json.loads(urllib.request.urlopen(base + "/api/status", timeout=20).read())
    print(f"  restored: connected={status['connected']} at {status['base_url']}")


def main() -> int:
    pdf = find("*Mathematics for Machine Learning*.pdf")
    if pdf:
        show(pdf)
    else:
        print("Mathematics for Machine Learning PDF not found, skipping.")

    docx_path = make_docx()
    show(docx_path)

    check_unreachable()
    print(f"\n{'=' * 72}\nREAL-FILE CHECKS PASSED\n{'=' * 72}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

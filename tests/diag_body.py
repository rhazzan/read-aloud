"""Inspect headings the real pipeline keeps in the body of a PDF."""
from __future__ import annotations

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import extract

pdf = sorted(
    (Path.home() / "Documents").glob("*Mathematics for Machine Learning*.pdf"),
    key=lambda p: p.stat().st_size,
)[0]

data = extract.extract(pdf)
blocks = data["blocks"]
headings = [(i, b) for i, b in enumerate(blocks) if b["kind"] == "heading"]
print(f"blocks: {len(blocks)}   headings: {len(headings)}   "
      f"({len(headings) / max(1, len(blocks)) * 100:.0f}% of blocks)")
print(f"heading lengths: min={min(len(b['text']) for _, b in headings)} "
      f"median={sorted(len(b['text']) for _, b in headings)[len(headings) // 2]} "
      f"max={max(len(b['text']) for _, b in headings)}")

by_level = {}
for _, b in headings:
    by_level[b["level"]] = by_level.get(b["level"], 0) + 1
print("levels:", by_level)

random.seed(7)
sample = random.sample(headings, 40)
print("\n--- random headings from the whole book ---")
for index, block in sorted(sample):
    after = blocks[index + 1]["text"][:60] if index + 1 < len(blocks) else ""
    print(f"  L{block['level']} | {block['text'][:78]}")
    print(f"        next: {after}")

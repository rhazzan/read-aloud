"""Diagnose heading detection on a real PDF (throwaway tool)."""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import extract as ex

pdf = sorted(
    (Path.home() / "Documents").glob("*Mathematics for Machine Learning*.pdf"),
    key=lambda p: p.stat().st_size,
)[0]

from pypdf import PdfReader

reader = PdfReader(str(pdf))
pages = [(page.extract_text() or "").splitlines() for page in reader.pages]

counts: Counter[str] = Counter()
samples: dict[str, list[str]] = {}


def note(rule: str, line: str) -> None:
    counts[rule] += 1
    samples.setdefault(rule, [])
    if len(samples[rule]) < 6:
        samples[rule].append(line[:88])


for lines in pages:
    cleaned = [ex._normalize_line(x) for x in lines]
    for i, line in enumerate(cleaned):
        if not line:
            continue
        prev = cleaned[i - 1] if i > 0 else None
        nxt = cleaned[i + 1] if i + 1 < len(cleaned) else None
        ok, level = ex._looks_like_heading(line, prev, nxt, pdf=True)
        if not ok:
            continue
        if ex._NUMBERED_SECTION.match(line):
            note("section", line)
        elif ex._NUMBERED_CHAPTER.match(line):
            note("chapter", line)
        elif ex._KEYWORD_HEADING.match(line):
            note("keyword", line)
        elif ex._STRUCTURAL.match(line):
            note("structural", line)
        elif ex._all_caps_heading(line):
            note("allcaps", line)
        else:
            note("isolated", line)

print("pages:", len(pages))
print("total headings:", sum(counts.values()))
print("by rule:", dict(counts))
for rule, items in samples.items():
    print(f"\n--- {rule} ---")
    for item in items:
        print("   ", item)

# How much does TOC skipping remove?
raw = []
for lines in pages:
    raw.extend([ex._normalize_line(x) for x in lines])
    raw.append("")
print("\nTOC lines skipped:", len(ex._toc_lines(raw)))

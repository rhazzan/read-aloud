"""Document persistence: one JSON file per document under data/documents."""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from .config import DOCS_DIR

_ID_RE = re.compile(r"^[a-f0-9]{12}$")


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def _path(doc_id: str) -> Path:
    if not _ID_RE.match(doc_id or ""):
        raise ValueError("Invalid document id")
    return DOCS_DIR / f"{doc_id}.json"


def save(document: dict[str, Any]) -> dict[str, Any]:
    document["updated"] = time.time()
    path = _path(str(document["id"]))
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return document


def load(doc_id: str) -> Optional[dict[str, Any]]:
    path = _path(doc_id)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def delete(doc_id: str) -> bool:
    path = _path(doc_id)
    if path.exists():
        path.unlink()
        return True
    return False


def list_documents() -> list[dict[str, Any]]:
    out = []
    for path in sorted(DOCS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        out.append(
            {
                "id": data.get("id"),
                "title": data.get("title"),
                "source": data.get("source"),
                "updated": data.get("updated"),
                "sentences": len(data.get("sentences") or []),
                "position": data.get("position", 0),
                "words": data.get("words", 0),
            }
        )
    return out


def summarize(document: dict[str, Any]) -> dict[str, Any]:
    sentences = document.get("sentences") or []
    words = sum(len(s.get("speak", "").split()) for s in sentences)
    # 165 words/min is a comfortable teaching pace; after pauses it lands near
    # the default preset. Used only for the "about N min" label.
    minutes = max(1, round(words / 135)) if words else 0
    return {"sentences": len(sentences), "words": words, "minutes": minutes}

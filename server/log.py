"""File logging for ReadAloud. One rotating file under data/logs."""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from .config import LOG_DIR, load_config

_configured = False


def setup_logging() -> None:
    global _configured
    if _configured:
        return
    level = getattr(logging, str(load_config().get("log_level", "INFO")).upper(), logging.INFO)
    root = logging.getLogger("readaloud")
    root.setLevel(level)
    root.propagate = False
    if not root.handlers:
        fh = RotatingFileHandler(
            LOG_DIR / "readaloud.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(fh)
    _configured = True


def get_logger(name: str = "readaloud") -> logging.Logger:
    setup_logging()
    return logging.getLogger(name)

"""Single shared, lazy-initialized SQLAlchemy Engine for moach.

No connection is opened at module import time. Tests may inject an explicit Engine.
"""
from __future__ import annotations

import logging
import threading

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from moach.config import get_settings, redact_db_url

logger = logging.getLogger("moach.db")

_lock = threading.Lock()
_engine: Engine | None = None
_engine_url: str | None = None


def get_engine(db_url: str | None = None) -> Engine:
    """Return the process-wide SQLAlchemy Engine, creating it lazily on first use."""
    global _engine, _engine_url
    resolved = db_url or get_settings().db_url
    with _lock:
        if _engine is not None and _engine_url == resolved:
            return _engine
        if _engine is not None:
            _engine.dispose()
        logger.info("Creating SQLAlchemy engine for %s", redact_db_url(resolved))
        _engine = sa.create_engine(
            resolved,
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=10,
        )
        _engine_url = resolved
        return _engine


def dispose_engine() -> None:
    """Dispose the shared engine (used in shutdown and tests)."""
    global _engine, _engine_url
    with _lock:
        if _engine is not None:
            _engine.dispose()
            _engine = None
            _engine_url = None

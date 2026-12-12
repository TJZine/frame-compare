"""Suppress transport logs within requests that carry secrets."""

from __future__ import annotations

import logging
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

_HIDE_TRANSPORT_LOGS = ContextVar[bool]("hide_transport_logs", default=False)


def _allow_transport_log(_record: logging.LogRecord) -> bool:
    return not _HIDE_TRANSPORT_LOGS.get()


def _install_transport_log_filter() -> None:
    # Logger filters run only on the emitting logger. HTTP Core traces raw
    # headers on these child loggers before HTTPX runs its response hooks.
    for name in (
        "httpx",
        "httpcore.connection",
        "httpcore.http11",
        "httpcore.http2",
        "httpcore.proxy",
        "httpcore.socks",
    ):
        logging.getLogger(name).addFilter(_allow_transport_log)


@contextmanager
def hide_transport_logs() -> Generator[None]:
    """Hide HTTPX and HTTP Core records in the current request context."""
    _install_transport_log_filter()
    token = _HIDE_TRANSPORT_LOGS.set(True)
    try:
        yield
    finally:
        _HIDE_TRANSPORT_LOGS.reset(token)

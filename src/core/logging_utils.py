"""Structured logging with PII redaction.

Every log record passes through ``RedactingFilter``, which runs the same
PII detector used by the auditor over the formatted message, so a developer
who accidentally logs a transcript line does not leak a card number or OTP.
"""
from __future__ import annotations

import json
import logging
import os
import sys

from src.preprocessing.pii import redact


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # pragma: no cover
            return True
        record.msg = redact(msg)
        record.args = ()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps({"ts": self.formatTime(record), "level": record.levelname, "logger": record.name,
                           "msg": record.getMessage()})


def configure_logging(level: str | None = None) -> None:
    root = logging.getLogger("voiceguard")
    if root.handlers:
        return
    h = logging.StreamHandler(sys.stderr)
    h.setFormatter(JsonFormatter())
    h.addFilter(RedactingFilter())
    root.addHandler(h)
    root.setLevel(level or os.environ.get("VOICEGUARD_LOG_LEVEL", "WARNING"))
    root.propagate = False

"""Logging setup (M1: basic text/JSON formatter, optional rotating file)."""

from __future__ import annotations

import json
import logging
import logging.handlers
import sys

from ollama_gateway.config import LoggingConfig


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {
            "ts": self.formatTime(record),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        access = getattr(record, "access", None)
        if access:  # structured access-log fields (M9)
            data.update(access)
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(data)


def setup_logging(cfg: LoggingConfig) -> None:
    formatter: logging.Formatter
    if cfg.format.value == "json":
        formatter = JsonFormatter()
    else:
        formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if cfg.file:
        handlers.append(
            logging.handlers.RotatingFileHandler(cfg.file, maxBytes=10_000_000, backupCount=5)
        )
    root = logging.getLogger()
    root.handlers.clear()
    for h in handlers:
        h.setFormatter(formatter)
        root.addHandler(h)
    root.setLevel(cfg.level)

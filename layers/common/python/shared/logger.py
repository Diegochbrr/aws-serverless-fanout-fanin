"""Logger JSON estructurado compatible con Amazon CloudWatch Logs Insights."""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any


class JsonFormatter(logging.Formatter):
    """Formatea cada registro como una linea JSON estructurada."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "service": getattr(record, "service", record.name),
            "message": record.getMessage(),
        }
        extra_fields = getattr(record, "extra_fields", None)
        if isinstance(extra_fields, dict):
            payload.update(extra_fields)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def get_logger(service_name: str) -> logging.Logger:
    """Obtiene un logger configurado con salida JSON hacia stdout/CloudWatch."""
    logger = logging.getLogger(service_name)
    level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    logger.setLevel(getattr(logging, level_name, logging.INFO))
    logger.propagate = False

    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)

    return logger


def log_event(
    logger: logging.Logger,
    level: int,
    message: str,
    context: Any = None,
    **fields: Any,
) -> None:
    """Emite un evento estructurado enriquecido con el aws_request_id si existe."""
    extra_fields = dict(fields)
    if context is not None and hasattr(context, "aws_request_id"):
        extra_fields.setdefault("awsRequestId", context.aws_request_id)
    logger.log(level, message, extra={"service": logger.name, "extra_fields": extra_fields})

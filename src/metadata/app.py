"""Rama Fan-Out 4: Extraccion de metadatos tecnicos de la imagen."""

from __future__ import annotations

import logging
import time
from typing import Any

from shared.image_utils import (
    download_image_bytes,
    extract_image_id,
    extract_technical_metadata,
)
from shared.logger import get_logger, log_event

logger = get_logger("metadata-worker")


def lambda_handler(event: dict[str, Any], context: Any = None, s3_client: Any = None) -> dict[str, Any]:
    start_time = time.perf_counter()
    bucket = event["bucket"]
    key = event["key"]
    execution_id = event.get("executionId", "local")

    image_id = extract_image_id(key)
    log_event(
        logger,
        logging.INFO,
        "Iniciando extraccion de metadatos tecnicos",
        context,
        imageId=image_id,
        bucket=bucket,
        key=key,
        executionId=execution_id,
    )

    raw_bytes, resolved_key = download_image_bytes(bucket, key, s3_client=s3_client)
    metadata = extract_technical_metadata(raw_bytes)

    duration_ms = round((time.perf_counter() - start_time) * 1000, 2)
    log_event(
        logger,
        logging.INFO,
        "Metadatos tecnicos extraidos exitosamente",
        context,
        imageId=image_id,
        sourceKey=resolved_key,
        metadata=metadata,
        durationMs=duration_ms,
        executionId=execution_id,
    )

    return {
        "process": "metadata",
        "imageId": image_id,
        "status": "COMPLETED",
        "metadata": metadata,
    }

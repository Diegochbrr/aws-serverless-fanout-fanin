"""Rama Fan-Out 3: Optimizacion de imagen para dispositivos moviles (Mobile)."""

from __future__ import annotations

import logging
import os
import time
from typing import Any

from shared.image_utils import (
    download_image_bytes,
    extract_image_id,
    resize_and_encode_jpeg,
    upload_bytes_to_s3,
)
from shared.logger import get_logger, log_event

logger = get_logger("mobile-worker")


def lambda_handler(event: dict[str, Any], context: Any = None, s3_client: Any = None) -> dict[str, Any]:
    start_time = time.perf_counter()
    bucket = event["bucket"]
    key = event["key"]
    execution_id = event.get("executionId", "local")

    max_width = int(os.environ.get("MOBILE_MAX_WIDTH", "640"))
    max_height = int(os.environ.get("MOBILE_MAX_HEIGHT", "640"))
    quality = int(os.environ.get("MOBILE_QUALITY", "75"))
    output_prefix = os.environ.get("OUTPUT_PREFIX", "processed/mobile").strip("/")

    image_id = extract_image_id(key)
    log_event(
        logger,
        logging.INFO,
        "Iniciando optimizacion de version Mobile",
        context,
        imageId=image_id,
        bucket=bucket,
        key=key,
        executionId=execution_id,
    )

    raw_bytes, resolved_key = download_image_bytes(bucket, key, s3_client=s3_client)
    mobile_bytes, width, height = resize_and_encode_jpeg(
        raw_bytes,
        max_width=max_width,
        max_height=max_height,
        quality=quality,
        progressive=False,
    )

    output_key = f"{output_prefix}/{image_id}.jpg"
    s3_uri = upload_bytes_to_s3(
        bucket=bucket,
        key=output_key,
        body=mobile_bytes,
        content_type="image/jpeg",
        s3_client=s3_client,
    )

    duration_ms = round((time.perf_counter() - start_time) * 1000, 2)
    log_event(
        logger,
        logging.INFO,
        "Version Mobile generada exitosamente",
        context,
        imageId=image_id,
        sourceKey=resolved_key,
        outputUri=s3_uri,
        width=width,
        height=height,
        sizeBytes=len(mobile_bytes),
        durationMs=duration_ms,
        executionId=execution_id,
    )

    return {
        "process": "mobile",
        "imageId": image_id,
        "status": "COMPLETED",
        "s3Uri": s3_uri,
        "dimensions": {"width": width, "height": height},
        "sizeBytes": len(mobile_bytes),
    }

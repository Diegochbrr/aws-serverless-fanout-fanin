"""Etapa Fan-In: Consolidacion de resultados paralelos y escritura de reporte JSON."""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any

from shared.exceptions import IncompleteFanInError
from shared.image_utils import extract_image_id, upload_bytes_to_s3
from shared.logger import get_logger, log_event

logger = get_logger("fan-in-consolidator")

REQUIRED_PROCESSES = ("thumbnail", "web", "mobile", "metadata")


def lambda_handler(event: dict[str, Any], context: Any = None, s3_client: Any = None) -> dict[str, Any]:
    start_time = time.perf_counter()
    bucket = event["bucket"]
    key = event["key"]
    execution_id = event.get("executionId", "local")
    parallel_results = event.get("parallelResults") or []
    reports_prefix = os.environ.get("REPORTS_PREFIX", "reports").strip("/")

    image_id = extract_image_id(key)
    log_event(
        logger,
        logging.INFO,
        "Iniciando consolidacion Fan-In de procesos paralelos",
        context,
        imageId=image_id,
        bucket=bucket,
        key=key,
        receivedBranches=len(parallel_results),
        executionId=execution_id,
    )

    results_by_process: dict[str, dict[str, Any]] = {}
    for item in parallel_results:
        if isinstance(item, dict) and "process" in item:
            results_by_process[str(item["process"])] = item

    missing = [
        proc
        for proc in REQUIRED_PROCESSES
        if proc not in results_by_process
        or results_by_process[proc].get("status") != "COMPLETED"
    ]
    if missing:
        raise IncompleteFanInError(
            f"No se completaron todos los procesos paralelos para '{image_id}'. Faltantes: {missing}"
        )

    report_key = f"{reports_prefix}/{image_id}.json"
    report_uri = f"s3://{bucket}/{report_key}"

    final_report: dict[str, Any] = {
        "imageId": image_id,
        "status": "COMPLETED",
        "thumbnail": results_by_process["thumbnail"]["s3Uri"],
        "web": results_by_process["web"]["s3Uri"],
        "mobile": results_by_process["mobile"]["s3Uri"],
        "metadata": results_by_process["metadata"]["metadata"],
        "reportUri": report_uri,
        "sourceImage": f"s3://{bucket}/{key}",
        "executionId": execution_id,
        "processedAt": datetime.now(timezone.utc).isoformat(),
    }

    report_bytes = json.dumps(final_report, indent=2, ensure_ascii=False).encode("utf-8")
    upload_bytes_to_s3(
        bucket=bucket,
        key=report_key,
        body=report_bytes,
        content_type="application/json",
        s3_client=s3_client,
    )

    duration_ms = round((time.perf_counter() - start_time) * 1000, 2)
    log_event(
        logger,
        logging.INFO,
        "Reporte final Fan-In generado y almacenado en S3",
        context,
        imageId=image_id,
        reportUri=report_uri,
        durationMs=duration_ms,
        executionId=execution_id,
    )

    return final_report

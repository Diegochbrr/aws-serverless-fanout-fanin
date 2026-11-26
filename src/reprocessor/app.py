"""Reprocesador bajo demanda para mensajes en SQS Dead Letter Queue o claves especificas."""

from __future__ import annotations

import json
import logging
import os
import uuid
from typing import Any

import boto3

from shared.logger import get_logger, log_event

logger = get_logger("dlq-reprocessor")


def _extract_bucket_and_key(payload: dict[str, Any]) -> tuple[str, str]:
    """Extrae bucket y key tanto de payloads de Step Functions como de EventBridge."""
    if "bucket" in payload and "key" in payload:
        return str(payload["bucket"]), str(payload["key"])
    detail = payload.get("detail") or {}
    bucket_name = (detail.get("bucket") or {}).get("name")
    object_key = (detail.get("object") or {}).get("key")
    if bucket_name and object_key:
        return str(bucket_name), str(object_key)
    raise ValueError(f"No se encontraron campos 'bucket'/'key' en el mensaje: {payload}")


def lambda_handler(
    event: dict[str, Any] | None = None,
    context: Any = None,
    sqs_client: Any = None,
    sfn_client: Any = None,
) -> dict[str, Any]:
    event = event or {}
    sqs = sqs_client if sqs_client is not None else boto3.client("sqs")
    sfn = sfn_client if sfn_client is not None else boto3.client("stepfunctions")

    state_machine_arn = os.environ["STATE_MACHINE_ARN"]
    dlq_url = os.environ["DLQ_URL"]
    default_bucket = os.environ.get("DEFAULT_BUCKET", "")

    # Modo 1: Reprocesamiento puntual de una imagen especifica {"key": "uploads/12345.jpg"}
    if "key" in event:
        bucket = event.get("bucket") or default_bucket
        key = event["key"]
        exec_name = f"reprocess-single-{uuid.uuid4().hex[:12]}"
        response = sfn.start_execution(
            stateMachineArn=state_machine_arn,
            name=exec_name,
            input=json.dumps({"bucket": bucket, "key": key}),
        )
        log_event(
            logger,
            logging.INFO,
            "Reprocesamiento individual iniciado",
            context,
            bucket=bucket,
            key=key,
            executionArn=response["executionArn"],
        )
        return {
            "mode": "single",
            "reprocessedCount": 1,
            "executions": [
                {
                    "bucket": bucket,
                    "key": key,
                    "executionArn": response["executionArn"],
                }
            ],
        }

    # Modo 2: Drenado controlado (Redrive) de mensajes en la Dead Letter Queue (SQS)
    max_messages = min(max(int(event.get("maxMessages", 10)), 1), 50)
    reprocessed: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []

    while len(reprocessed) + len(errors) < max_messages:
        batch_size = min(10, max_messages - (len(reprocessed) + len(errors)))
        recv = sqs.receive_message(
            QueueUrl=dlq_url,
            MaxNumberOfMessages=batch_size,
            WaitTimeSeconds=1,
        )
        messages = recv.get("Messages", [])
        if not messages:
            break

        for msg in messages:
            message_id = msg["MessageId"]
            receipt_handle = msg["ReceiptHandle"]
            try:
                body = json.loads(msg["Body"])
                bucket, key = _extract_bucket_and_key(body)
                exec_name = f"reprocess-dlq-{uuid.uuid4().hex[:12]}"
                started = sfn.start_execution(
                    stateMachineArn=state_machine_arn,
                    name=exec_name,
                    input=json.dumps({"bucket": bucket, "key": key}),
                )
                sqs.delete_message(QueueUrl=dlq_url, ReceiptHandle=receipt_handle)
                reprocessed.append(
                    {
                        "messageId": message_id,
                        "bucket": bucket,
                        "key": key,
                        "executionArn": started["executionArn"],
                    }
                )
                log_event(
                    logger,
                    logging.INFO,
                    "Mensaje de DLQ reprocesado exitosamente",
                    context,
                    messageId=message_id,
                    bucket=bucket,
                    key=key,
                    executionArn=started["executionArn"],
                )
            except Exception as exc:
                errors.append({"messageId": message_id, "error": str(exc)})
                log_event(
                    logger,
                    logging.ERROR,
                    "Error al reprocesar mensaje de la DLQ",
                    context,
                    messageId=message_id,
                    error=str(exc),
                )

    return {
        "mode": "dlq",
        "reprocessedCount": len(reprocessed),
        "failedToReprocessCount": len(errors),
        "executions": reprocessed,
        "errors": errors,
    }

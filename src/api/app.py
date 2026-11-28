"""API Serverless del Dashboard de Demostracion y Observabilidad (Fan-Out / Fan-In).

Sirve la interfaz web estatica y expone endpoints en tiempo real hacia:
- Amazon S3 (URLs pre-firmadas PUT/GET y lectura del reporte JSON consolidado)
- AWS Step Functions (ejecuciones recientes y telemetria por rama en milisegundos)
- Amazon CloudWatch Logs (consulta en vivo de logs estructurados JSON y estado de alarma)
- Amazon SQS DLQ + Lambda Reprocessor (inspeccion de fallos y reprocesamiento)
"""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from shared.image_utils import extract_image_id
from shared.logger import get_logger, log_event

logger = get_logger("dashboard-api")

STATIC_DIR = Path(__file__).resolve().parent / "static"
FALLBACK_FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"

BRANCH_STATES = (
    ("GenerateThumbnail", "thumbnail", "Thumbnail"),
    ("GenerateWebVersion", "web", "Versión Web"),
    ("GenerateMobileVersion", "mobile", "Versión Mobile"),
    ("ExtractMetadata", "metadata", "Metadata"),
)

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
}


def _get_region() -> str:
    return os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"


def _s3_client(s3: Any = None) -> Any:
    if s3 is not None:
        return s3
    region = _get_region()
    return boto3.client(
        "s3",
        region_name=region,
        endpoint_url=f"https://s3.{region}.amazonaws.com",
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )


def _json_response(status_code: int, payload: Any) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json; charset=utf-8",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
            "Cache-Control": "no-store",
        },
        "body": json.dumps(payload, ensure_ascii=False, default=str),
    }


def _serve_static(relative_name: str) -> dict[str, Any]:
    for base_dir in (STATIC_DIR, FALLBACK_FRONTEND_DIR):
        file_path = (base_dir / relative_name).resolve()
        if base_dir.resolve() in file_path.parents and file_path.is_file():
            ext = file_path.suffix.lower()
            content_type = CONTENT_TYPES.get(ext) or mimetypes.guess_type(str(file_path))[0] or "text/plain"
            return {
                "statusCode": 200,
                "headers": {
                    "Content-Type": content_type,
                    "Cache-Control": "no-cache",
                },
                "body": file_path.read_text(encoding="utf-8"),
            }
    return _json_response(404, {"error": f"Recurso estatico no encontrado: {relative_name}"})


def _sanitize_image_id(raw_id: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw_id.strip()).strip("-")
    return cleaned[:60] or f"img-{int(time.time())}"


def _parse_body(event: dict[str, Any]) -> dict[str, Any]:
    raw_body = event.get("body")
    if not raw_body:
        return {}
    if event.get("isBase64Encoded"):
        raw_body = base64.b64decode(raw_body).decode("utf-8")
    if isinstance(raw_body, dict):
        return raw_body
    return json.loads(raw_body)


def _extract_input_bucket_and_key(raw_input: str | None) -> tuple[str | None, str | None, str]:
    if not raw_input:
        return None, None, "unknown"
    try:
        data = json.loads(raw_input)
    except Exception:
        return None, None, "unknown"

    if "bucket" in data and "key" in data:
        return data["bucket"], unquote_plus(str(data["key"])), "reprocess-or-direct"
    detail = data.get("detail") or {}
    bucket = (detail.get("bucket") or {}).get("name")
    key = (detail.get("object") or {}).get("key")
    if bucket and key:
        return str(bucket), unquote_plus(str(key)), "s3-eventbridge"
    return None, None, "unknown"


def _generate_valid_replacement_jpeg(width: int = 1920, height: int = 1080) -> bytes:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (width, height), color=(28, 16, 52))
    draw = ImageDraw.Draw(img)
    draw.rectangle([90, 90, width - 90, height - 90], outline=(255, 56, 136), width=14)
    draw.rectangle([180, 180, width - 180, height - 180], outline=(255, 164, 72), width=8)
    draw.rectangle([280, 340, width - 280, height - 340], fill=(38, 22, 68))
    draw.text((360, 480), "IMAGEN RECUPERADA Y REPROCESADA EN AWS", fill=(255, 214, 102))
    draw.text((360, 560), f"Resolucion: {width}x{height} px | Formato: JPEG RGB", fill=(0, 232, 255))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def handle_upload_url(
    body: dict[str, Any],
    s3_client: Any = None,
) -> dict[str, Any]:
    bucket = os.environ["IMAGES_BUCKET"]
    s3 = _s3_client(s3_client)

    mode = str(body.get("mode", "normal")).lower()
    raw_filename = str(body.get("filename", "producto.jpg"))
    raw_id = str(body.get("imageId") or Path(raw_filename).stem or f"producto-{int(time.time())}")
    image_id = _sanitize_image_id(raw_id)

    if mode == "corrupt":
        corrupt_id = image_id if image_id.endswith("-corrupt") else f"{image_id}-corrupt"
        key = f"uploads/{corrupt_id}.jpg"
        s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=b"CORRUPT_IMAGE_PAYLOAD_FOR_DLQ_VALIDATION",
            ContentType="image/jpeg",
        )
        return _json_response(
            200,
            {
                "mode": "corrupt",
                "bucket": bucket,
                "key": key,
                "imageId": corrupt_id,
                "uploadedDirectly": True,
            },
        )

    ext = Path(raw_filename).suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp"):
        ext = ".jpg"
    content_type = str(body.get("contentType") or mimetypes.guess_type(f"file{ext}")[0] or "image/jpeg")
    key = f"uploads/{image_id}{ext}"

    upload_url = s3.generate_presigned_url(
        ClientMethod="put_object",
        Params={"Bucket": bucket, "Key": key, "ContentType": content_type},
        ExpiresIn=600,
    )
    return _json_response(
        200,
        {
            "mode": "normal",
            "bucket": bucket,
            "key": key,
            "imageId": image_id,
            "contentType": content_type,
            "uploadUrl": upload_url,
        },
    )


def handle_list_executions(sfn_client: Any = None) -> dict[str, Any]:
    sfn = sfn_client if sfn_client is not None else boto3.client("stepfunctions")
    sm_arn = os.environ["STATE_MACHINE_ARN"]
    bucket = os.environ["IMAGES_BUCKET"]

    listed = sfn.list_executions(stateMachineArn=sm_arn, maxResults=12).get("executions", [])

    def _enrich(item: dict[str, Any]) -> dict[str, Any]:
        exec_arn = item["executionArn"]
        start_dt: datetime = item["startDate"]
        stop_dt: datetime | None = item.get("stopDate")
        duration_ms = round((stop_dt - start_dt).total_seconds() * 1000, 1) if stop_dt else None

        image_id = item["name"]
        key = None
        trigger = "unknown"
        try:
            desc = sfn.describe_execution(executionArn=exec_arn)
            _, key, trigger = _extract_input_bucket_and_key(desc.get("input"))
            if key:
                image_id = extract_image_id(key)
        except Exception:
            pass

        return {
            "executionArn": exec_arn,
            "name": item["name"],
            "imageId": image_id,
            "key": key,
            "triggerSource": trigger,
            "status": item["status"],
            "startedAt": start_dt.isoformat(),
            "stoppedAt": stop_dt.isoformat() if stop_dt else None,
            "durationMs": duration_ms,
        }

    with ThreadPoolExecutor(max_workers=6) as pool:
        executions = list(pool.map(_enrich, listed))

    return _json_response(
        200,
        {
            "bucket": bucket,
            "stateMachineArn": sm_arn,
            "executions": executions,
        },
    )


def _parse_step_history(history_events: list[dict[str, Any]], overall_status: str, exec_start: datetime) -> dict[str, Any]:
    entered: dict[str, datetime] = {}
    exited: dict[str, datetime] = {}
    failure_reasons: list[dict[str, str]] = []

    for ev in history_events:
        ev_type = ev.get("type", "")
        ts: datetime = ev["timestamp"]

        if "StateEntered" in ev_type:
            name = (ev.get("stateEnteredEventDetails") or {}).get("name")
            if name and name not in entered:
                entered[name] = ts
        elif "StateExited" in ev_type:
            name = (ev.get("stateExitedEventDetails") or {}).get("name")
            if name:
                exited[name] = ts
        elif ev_type == "LambdaFunctionFailed":
            details = ev.get("lambdaFunctionFailedEventDetails") or {}
            failure_reasons.append(
                {
                    "error": details.get("error", "LambdaError"),
                    "cause": details.get("cause", ""),
                }
            )
        elif ev_type == "TaskFailed":
            details = ev.get("taskFailedEventDetails") or {}
            failure_reasons.append(
                {
                    "error": details.get("error", "TaskFailed"),
                    "cause": details.get("cause", ""),
                }
            )

    def _build_node(state_name: str, key_id: str, label: str) -> dict[str, Any]:
        st_in = entered.get(state_name)
        st_out = exited.get(state_name)
        if st_out and st_in:
            status = "SUCCEEDED"
            duration_ms = max(round((st_out - st_in).total_seconds() * 1000, 1), 1.0)
            start_offset_ms = max(round((st_in - exec_start).total_seconds() * 1000, 1), 0.0)
            end_offset_ms = round(start_offset_ms + duration_ms, 1)
        elif st_in and overall_status == "RUNNING":
            status = "RUNNING"
            now_utc = datetime.now(timezone.utc)
            duration_ms = max(round((now_utc - st_in).total_seconds() * 1000, 1), 10.0)
            start_offset_ms = max(round((st_in - exec_start).total_seconds() * 1000, 1), 0.0)
            end_offset_ms = round(start_offset_ms + duration_ms, 1)
        elif st_in and overall_status in ("FAILED", "ABORTED", "TIMED_OUT"):
            status = "FAILED"
            duration_ms = None
            start_offset_ms = max(round((st_in - exec_start).total_seconds() * 1000, 1), 0.0)
            end_offset_ms = None
        else:
            status = "PENDING"
            duration_ms = None
            start_offset_ms = None
            end_offset_ms = None

        return {
            "stateName": state_name,
            "id": key_id,
            "label": label,
            "status": status,
            "startedAt": st_in.isoformat() if st_in else None,
            "completedAt": st_out.isoformat() if st_out else None,
            "startOffsetMs": start_offset_ms,
            "endOffsetMs": end_offset_ms,
            "durationMs": duration_ms,
        }

    branches = [_build_node(state_name, key_id, label) for state_name, key_id, label in BRANCH_STATES]
    consolidator = _build_node("ConsolidateResults", "consolidator", "Consolidación Fan-In")
    dlq_step = _build_node("SendFailureToDLQ", "dlq", "Envío a SQS DLQ")

    return {
        "branches": branches,
        "consolidator": consolidator,
        "dlqStep": dlq_step,
        "failures": failure_reasons[:3],
    }


def _head_and_presign(s3: Any, bucket: str, key: str, download_name: str | None = None) -> dict[str, Any] | None:
    try:
        head = s3.head_object(Bucket=bucket, Key=key)
        params: dict[str, Any] = {"Bucket": bucket, "Key": key}
        if download_name:
            params["ResponseContentDisposition"] = f'attachment; filename="{download_name}"'
        url = s3.generate_presigned_url(ClientMethod="get_object", Params=params, ExpiresIn=3600)
        return {
            "key": key,
            "s3Uri": f"s3://{bucket}/{key}",
            "url": url,
            "sizeBytes": head.get("ContentLength", 0),
            "contentType": head.get("ContentType", "application/octet-stream"),
            "lastModified": head["LastModified"].isoformat() if "LastModified" in head else None,
        }
    except ClientError:
        return None


def handle_status(
    image_id: str,
    query_params: dict[str, str],
    s3_client: Any = None,
    sfn_client: Any = None,
) -> dict[str, Any]:
    bucket = os.environ["IMAGES_BUCKET"]
    sm_arn = os.environ["STATE_MACHINE_ARN"]
    s3 = _s3_client(s3_client)
    sfn = sfn_client if sfn_client is not None else boto3.client("stepfunctions")

    requested_exec_arn = query_params.get("executionArn")
    matched_desc: dict[str, Any] | None = None
    matched_summary: dict[str, Any] | None = None

    if requested_exec_arn:
        matched_desc = sfn.describe_execution(executionArn=requested_exec_arn)
    else:
        listed = sfn.list_executions(stateMachineArn=sm_arn, maxResults=20).get("executions", [])
        for item in listed:
            desc = sfn.describe_execution(executionArn=item["executionArn"])
            _, in_key, _ = _extract_input_bucket_and_key(desc.get("input"))
            if in_key and extract_image_id(in_key) == image_id:
                matched_desc = desc
                matched_summary = item
                break

    if matched_desc is None:
        return _json_response(
            200,
            {
                "found": False,
                "imageId": image_id,
                "status": "WAITING_EVENTBRIDGE",
                "message": "Esperando evento Object Created de Amazon S3 hacia EventBridge...",
            },
        )

    exec_arn = matched_desc["executionArn"]
    exec_status = matched_desc["status"]
    start_dt: datetime = matched_desc["startDate"]
    stop_dt: datetime | None = matched_desc.get("stopDate")
    total_duration_ms = (
        round((stop_dt - start_dt).total_seconds() * 1000, 1)
        if stop_dt
        else round((datetime.now(timezone.utc) - start_dt).total_seconds() * 1000, 1)
    )
    _, source_key, trigger_source = _extract_input_bucket_and_key(matched_desc.get("input"))

    history = sfn.get_execution_history(executionArn=exec_arn, maxResults=200).get("events", [])
    telemetry = _parse_step_history(history, exec_status, start_dt)

    report_data: dict[str, Any] | None = None
    assets: dict[str, Any] = {}

    if exec_status == "SUCCEEDED":
        report_key = f"reports/{image_id}.json"
        try:
            report_obj = s3.get_object(Bucket=bucket, Key=report_key)
            report_data = json.loads(report_obj["Body"].read().decode("utf-8"))
        except ClientError:
            report_data = None

        asset_targets = {
            "original": (source_key or f"uploads/{image_id}.jpg", None),
            "thumbnail": (f"processed/thumbnail/{image_id}.jpg", None),
            "web": (f"processed/web/{image_id}.jpg", None),
            "mobile": (f"processed/mobile/{image_id}.jpg", None),
            "report": (report_key, f"{image_id}-report.json"),
        }
        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = {
                name: pool.submit(_head_and_presign, s3, bucket, k, dl_name)
                for name, (k, dl_name) in asset_targets.items()
            }
            for name, fut in futures.items():
                info = fut.result()
                if info:
                    assets[name] = info

    return _json_response(
        200,
        {
            "found": True,
            "imageId": image_id,
            "executionArn": exec_arn,
            "executionName": matched_desc.get("name") or (matched_summary or {}).get("name"),
            "triggerSource": trigger_source,
            "sourceKey": source_key,
            "status": exec_status,
            "startedAt": start_dt.isoformat(),
            "stoppedAt": stop_dt.isoformat() if stop_dt else None,
            "totalDurationMs": total_duration_ms,
            "telemetry": telemetry,
            "report": report_data,
            "assets": assets,
        },
    )


def handle_logs(query_params: dict[str, str], logs_client: Any = None) -> dict[str, Any]:
    logs = logs_client if logs_client is not None else boto3.client("logs")
    stack_prefix = os.environ["STACK_NAME"]
    image_id = (query_params.get("imageId") or "").strip()
    service_filter = (query_params.get("service") or "").strip()
    limit_per_group = min(max(int(query_params.get("limit", "40")), 10), 100)

    log_groups = [
        ("thumbnail-worker", f"/aws/lambda/{stack_prefix}-thumbnail-worker"),
        ("web-worker", f"/aws/lambda/{stack_prefix}-web-worker"),
        ("mobile-worker", f"/aws/lambda/{stack_prefix}-mobile-worker"),
        ("metadata-worker", f"/aws/lambda/{stack_prefix}-metadata-worker"),
        ("fan-in-consolidator", f"/aws/lambda/{stack_prefix}-fan-in-consolidator"),
        ("dlq-reprocessor", f"/aws/lambda/{stack_prefix}-dlq-reprocessor"),
    ]
    if service_filter:
        log_groups = [pair for pair in log_groups if pair[0] == service_filter]

    start_time_ms = int((time.time() - 14 * 86400) * 1000)  # Ventana de retencion (14 dias)

    def _fetch_group(pair: tuple[str, str]) -> list[dict[str, Any]]:
        svc_name, group_name = pair
        kwargs: dict[str, Any] = {
            "logGroupName": group_name,
            "startTime": start_time_ms,
        }
        if image_id:
            kwargs["filterPattern"] = f'"{image_id}"'

        try:
            if hasattr(logs, "describe_log_streams"):
                streams_resp = logs.describe_log_streams(
                    logGroupName=group_name,
                    orderBy="LastEventTime",
                    descending=True,
                    limit=5,
                )
                stream_names = [s["logStreamName"] for s in streams_resp.get("logStreams", [])]
                if not stream_names:
                    return []
                kwargs["logStreamNames"] = stream_names

            collected_events: list[dict[str, Any]] = []
            next_token: str | None = None
            for _ in range(5):
                page_kwargs = dict(kwargs)
                if next_token:
                    page_kwargs["nextToken"] = next_token
                resp = logs.filter_log_events(**page_kwargs)
                collected_events.extend(resp.get("events", []))
                next_token = resp.get("nextToken")
                if not next_token or len(collected_events) >= limit_per_group:
                    break
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code == "ResourceNotFoundException":
                return []
            raise

        parsed_entries: list[dict[str, Any]] = []
        for ev in collected_events:
            raw_msg = ev.get("message", "").strip()
            if not raw_msg or raw_msg.startswith(("START RequestId:", "END RequestId:")):
                continue

            if raw_msg.startswith("REPORT RequestId:"):
                parsed_entries.append(
                    {
                        "timestamp": datetime.fromtimestamp(ev["timestamp"] / 1000, tz=timezone.utc).isoformat(),
                        "epochMs": ev["timestamp"],
                        "service": svc_name,
                        "level": "REPORT",
                        "message": raw_msg,
                        "raw": {"report": raw_msg, "logGroup": group_name},
                    }
                )
                continue

            try:
                obj = json.loads(raw_msg)
                if isinstance(obj, dict) and "message" in obj:
                    parsed_entries.append(
                        {
                            "timestamp": obj.get("timestamp")
                            or datetime.fromtimestamp(ev["timestamp"] / 1000, tz=timezone.utc).isoformat(),
                            "epochMs": ev["timestamp"],
                            "service": obj.get("service", svc_name),
                            "level": obj.get("level", "INFO"),
                            "message": obj.get("message", ""),
                            "imageId": obj.get("imageId"),
                            "durationMs": obj.get("durationMs"),
                            "outputUri": obj.get("outputUri") or obj.get("reportUri"),
                            "awsRequestId": obj.get("awsRequestId"),
                            "raw": obj,
                        }
                    )
                    continue
            except Exception:
                pass

            level = "ERROR" if ("[ERROR]" in raw_msg or "Traceback" in raw_msg or "Error" in raw_msg) else "INFO"
            parsed_entries.append(
                {
                    "timestamp": datetime.fromtimestamp(ev["timestamp"] / 1000, tz=timezone.utc).isoformat(),
                    "epochMs": ev["timestamp"],
                    "service": svc_name,
                    "level": level,
                    "message": raw_msg[:260],
                    "raw": {"rawMessage": raw_msg, "logGroup": group_name},
                }
            )
        return parsed_entries

    all_logs: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for group_entries in pool.map(_fetch_group, log_groups):
            all_logs.extend(group_entries)

    all_logs.sort(key=lambda item: item["epochMs"], reverse=True)
    return _json_response(
        200,
        {
            "imageId": image_id or None,
            "count": len(all_logs[:120]),
            "entries": all_logs[:120],
        },
    )


def handle_dlq_status(sqs_client: Any = None, cw_client: Any = None) -> dict[str, Any]:
    sqs = sqs_client if sqs_client is not None else boto3.client("sqs")
    cw = cw_client if cw_client is not None else boto3.client("cloudwatch")

    dlq_url = os.environ["DLQ_URL"]
    alarm_name = os.environ["DLQ_ALARM_NAME"]

    attrs = sqs.get_queue_attributes(
        QueueUrl=dlq_url,
        AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"],
    ).get("Attributes", {})
    visible_count = int(attrs.get("ApproximateNumberOfMessages", "0"))
    in_flight_count = int(attrs.get("ApproximateNumberOfMessagesNotVisible", "0"))

    alarm_state = "OK"
    try:
        alarms = cw.describe_alarms(AlarmNames=[alarm_name]).get("MetricAlarms", [])
        if alarms:
            alarm_state = alarms[0].get("StateValue", "OK")
    except Exception:
        pass

    sample_messages: list[dict[str, Any]] = []
    if visible_count > 0:
        peek = sqs.receive_message(
            QueueUrl=dlq_url,
            MaxNumberOfMessages=min(visible_count, 3),
            VisibilityTimeout=0,
            WaitTimeSeconds=0,
        )
        for msg in peek.get("Messages", []):
            try:
                parsed = json.loads(msg["Body"])
            except Exception:
                parsed = {"rawBody": msg["Body"]}
            sample_messages.append({"messageId": msg["MessageId"], "payload": parsed})

    return _json_response(
        200,
        {
            "queueUrl": dlq_url,
            "visibleMessages": visible_count,
            "inFlightMessages": in_flight_count,
            "alarmName": alarm_name,
            "alarmState": alarm_state,
            "sampleMessages": sample_messages,
        },
    )


def handle_reprocess(
    body: dict[str, Any],
    s3_client: Any = None,
    sqs_client: Any = None,
    lambda_client: Any = None,
) -> dict[str, Any]:
    s3 = _s3_client(s3_client)
    sqs = sqs_client if sqs_client is not None else boto3.client("sqs")
    lmb = lambda_client if lambda_client is not None else boto3.client("lambda")

    bucket = os.environ["IMAGES_BUCKET"]
    dlq_url = os.environ["DLQ_URL"]
    reprocessor_fn = os.environ["REPROCESSOR_FUNCTION_NAME"]

    repaired_keys: list[str] = []
    if body.get("repairCorruptImages", True):
        # Si hay objetos corruptos referenciados en la DLQ o un key especifico, los repara con un JPEG valido antes del redrive
        target_key = body.get("key")
        if target_key:
            s3.put_object(
                Bucket=bucket,
                Key=target_key,
                Body=_generate_valid_replacement_jpeg(),
                ContentType="image/jpeg",
            )
            repaired_keys.append(str(target_key))
        else:
            peek = sqs.receive_message(
                QueueUrl=dlq_url,
                MaxNumberOfMessages=10,
                VisibilityTimeout=0,
                WaitTimeSeconds=0,
            )
            for msg in peek.get("Messages", []):
                try:
                    parsed = json.loads(msg["Body"])
                    msg_key = parsed.get("key") or ((parsed.get("detail") or {}).get("object") or {}).get("key")
                    if msg_key and str(msg_key).endswith("-corrupt.jpg"):
                        s3.put_object(
                            Bucket=bucket,
                            Key=str(msg_key),
                            Body=_generate_valid_replacement_jpeg(),
                            ContentType="image/jpeg",
                        )
                        repaired_keys.append(str(msg_key))
                except Exception:
                    pass

    invoke_payload: dict[str, Any] = {}
    if body.get("mode") == "single" and body.get("key"):
        invoke_payload = {"bucket": bucket, "key": body["key"]}
    else:
        invoke_payload = {"maxMessages": int(body.get("maxMessages", 10))}

    inv = lmb.invoke(
        FunctionName=reprocessor_fn,
        Payload=json.dumps(invoke_payload).encode("utf-8"),
    )
    result = json.loads(inv["Payload"].read().decode("utf-8"))
    result["repairedKeys"] = repaired_keys
    return _json_response(200, result)


def lambda_handler(
    event: dict[str, Any],
    context: Any = None,
    *,
    s3_client: Any = None,
    sfn_client: Any = None,
    logs_client: Any = None,
    sqs_client: Any = None,
    cw_client: Any = None,
    lambda_client: Any = None,
) -> dict[str, Any]:
    method = (
        (event.get("requestContext") or {}).get("http", {}).get("method")
        or event.get("httpMethod")
        or "GET"
    ).upper()
    raw_path = event.get("rawPath") or event.get("path") or "/"
    query_params = event.get("queryStringParameters") or {}

    if method == "OPTIONS":
        return _json_response(200, {"ok": True})

    try:
        if method == "GET" and raw_path in ("/", "/index.html"):
            return _serve_static("index.html")
        if method == "GET" and raw_path in ("/styles.css", "/app.js", "/favicon.svg"):
            return _serve_static(raw_path.lstrip("/"))

        if method == "POST" and raw_path == "/api/upload-url":
            return handle_upload_url(_parse_body(event), s3_client=s3_client)

        if method == "GET" and raw_path == "/api/executions":
            return handle_list_executions(sfn_client=sfn_client)

        if method == "GET" and raw_path.startswith("/api/status/"):
            image_id = unquote_plus(raw_path.removeprefix("/api/status/").strip("/"))
            return handle_status(image_id, query_params, s3_client=s3_client, sfn_client=sfn_client)

        if method == "GET" and raw_path == "/api/logs":
            return handle_logs(query_params, logs_client=logs_client)

        if method == "GET" and raw_path == "/api/dlq":
            return handle_dlq_status(sqs_client=sqs_client, cw_client=cw_client)

        if method == "POST" and raw_path == "/api/reprocess":
            return handle_reprocess(
                _parse_body(event),
                s3_client=s3_client,
                sqs_client=sqs_client,
                lambda_client=lambda_client,
            )

        return _json_response(404, {"error": f"Ruta no encontrada: {method} {raw_path}"})
    except Exception as exc:
        log_event(
            logger,
            logging.ERROR,
            "Error procesando solicitud en DashboardApiFunction",
            context,
            method=method,
            path=raw_path,
            error=str(exc),
        )
        return _json_response(500, {"error": str(exc)})

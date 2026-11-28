"""Suite de pruebas unitarias e integrales del pipeline Fan-Out / Fan-In + DLQ."""

from __future__ import annotations

import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError
from PIL import Image

from shared.exceptions import ImageNotFoundError, IncompleteFanInError, InvalidImageError

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_lambda_module(relative_path: str, module_name: str):
    full_path = PROJECT_ROOT / relative_path
    spec = importlib.util.spec_from_file_location(module_name, full_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


thumbnail_app = load_lambda_module("src/thumbnail/app.py", "thumbnail_app")
web_app = load_lambda_module("src/web/app.py", "web_app")
mobile_app = load_lambda_module("src/mobile/app.py", "mobile_app")
metadata_app = load_lambda_module("src/metadata/app.py", "metadata_app")
consolidator_app = load_lambda_module("src/consolidator/app.py", "consolidator_app")
reprocessor_app = load_lambda_module("src/reprocessor/app.py", "reprocessor_app")
dashboard_api_app = load_lambda_module("src/api/app.py", "dashboard_api_app")


class InMemoryS3Client:
    """Doble de prueba en memoria para simular lecturas y escrituras concurrentes en S3."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], dict[str, Any]] = {}

    def put_object(self, Bucket: str, Key: str, Body: bytes, ContentType: str = "application/octet-stream") -> dict[str, Any]:
        self.objects[(Bucket, Key)] = {"Body": bytes(Body), "ContentType": ContentType}
        return {"ETag": '"mock-etag"'}

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        if (Bucket, Key) not in self.objects:
            raise ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": "The specified key does not exist."}},
                "GetObject",
            )
        entry = self.objects[(Bucket, Key)]
        return {"Body": BytesIO(entry["Body"]), "ContentType": entry["ContentType"]}


class DummyContext:
    aws_request_id = "req-unit-test-001"


def create_image_bytes(width: int = 1920, height: int = 1080, fmt: str = "JPEG", mode: str = "RGB") -> bytes:
    color = (40, 120, 200, 140) if mode == "RGBA" else (40, 120, 200)
    img = Image.new(mode, (width, height), color=color)
    buf = BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def test_end_to_end_fan_out_and_fan_in_pipeline():
    """Valida las 4 ramas paralelas (Fan-Out) seguidas de la consolidacion JSON (Fan-In)."""
    s3 = InMemoryS3Client()
    bucket = "empresa-productos-bucket"
    key = "uploads/12345.jpg"
    s3.put_object(Bucket=bucket, Key=key, Body=create_image_bytes(1920, 1080, "JPEG"))

    base_event = {
        "bucket": bucket,
        "key": key,
        "executionId": "arn:aws:states:us-east-1:111122223333:execution:pipeline:exec-01",
    }

    workers = [
        thumbnail_app.lambda_handler,
        web_app.lambda_handler,
        mobile_app.lambda_handler,
        metadata_app.lambda_handler,
    ]

    # Ejecucion concurrente identica al estado Parallel de Step Functions
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(fn, dict(base_event), DummyContext(), s3) for fn in workers]
        parallel_results = [f.result() for f in futures]

    assert len(parallel_results) == 4

    fan_in_event = {**base_event, "parallelResults": parallel_results}
    final_report = consolidator_app.lambda_handler(fan_in_event, DummyContext(), s3)

    # Verificacion del esquema exacto solicitado en la rubrica
    assert final_report["imageId"] == "12345"
    assert final_report["status"] == "COMPLETED"
    assert final_report["thumbnail"] == f"s3://{bucket}/processed/thumbnail/12345.jpg"
    assert final_report["web"] == f"s3://{bucket}/processed/web/12345.jpg"
    assert final_report["mobile"] == f"s3://{bucket}/processed/mobile/12345.jpg"
    assert final_report["metadata"]["width"] == 1920
    assert final_report["metadata"]["height"] == 1080
    assert final_report["metadata"]["format"] == "JPEG"

    # Verificar que los 3 derivados de imagen y el JSON consolidado existen y tienen dimensiones esperadas
    thumb_img = Image.open(BytesIO(s3.objects[(bucket, "processed/thumbnail/12345.jpg")]["Body"]))
    web_img = Image.open(BytesIO(s3.objects[(bucket, "processed/web/12345.jpg")]["Body"]))
    mobile_img = Image.open(BytesIO(s3.objects[(bucket, "processed/mobile/12345.jpg")]["Body"]))

    assert thumb_img.width <= 200 and thumb_img.height <= 200
    assert web_img.width == 1280 and web_img.height == 720
    assert mobile_img.width == 640 and mobile_img.height == 360

    stored_json = json.loads(s3.objects[(bucket, "reports/12345.json")]["Body"].decode("utf-8"))
    assert stored_json["imageId"] == "12345"
    assert stored_json["status"] == "COMPLETED"


def test_png_rgba_transparency_and_url_encoded_key():
    """Soporta PNG con canal alfa y claves URL-encoded con espacios."""
    s3 = InMemoryS3Client()
    bucket = "bucket-test"
    real_key = "uploads/zapato deportivo.png"
    encoded_key = "uploads/zapato+deportivo.png"
    s3.put_object(Bucket=bucket, Key=real_key, Body=create_image_bytes(1000, 1000, fmt="PNG", mode="RGBA"))

    res = thumbnail_app.lambda_handler({"bucket": bucket, "key": encoded_key}, DummyContext(), s3)
    assert res["imageId"] == "zapato deportivo"
    assert res["s3Uri"] == "s3://bucket-test/processed/thumbnail/zapato deportivo.jpg"


def test_corrupt_image_raises_invalid_image_error_for_dlq():
    """Un archivo corrupto dispara InvalidImageError (Fail-Fast hacia Catch -> SQS DLQ)."""
    s3 = InMemoryS3Client()
    s3.put_object(Bucket="b", Key="uploads/bad.jpg", Body=b"corrupted-not-an-image")

    with pytest.raises(InvalidImageError):
        web_app.lambda_handler({"bucket": "b", "key": "uploads/bad.jpg"}, DummyContext(), s3)


def test_missing_s3_object_raises_image_not_found_error():
    s3 = InMemoryS3Client()
    with pytest.raises(ImageNotFoundError):
        metadata_app.lambda_handler({"bucket": "b", "key": "uploads/missing.jpg"}, DummyContext(), s3)


def test_consolidator_rejects_incomplete_fan_in():
    s3 = InMemoryS3Client()
    incomplete_event = {
        "bucket": "b",
        "key": "uploads/999.jpg",
        "parallelResults": [
            {"process": "thumbnail", "status": "COMPLETED", "s3Uri": "s3://b/t.jpg"},
        ],
    }
    with pytest.raises(IncompleteFanInError):
        consolidator_app.lambda_handler(incomplete_event, DummyContext(), s3)


def test_reprocessor_drains_dlq_and_triggers_step_functions(monkeypatch):
    """Verifica el reprocesamiento automatico de mensajes fallidos desde SQS DLQ."""
    monkeypatch.setenv("STATE_MACHINE_ARN", "arn:aws:states:us-east-1:123:stateMachine:pipeline")
    monkeypatch.setenv("DLQ_URL", "https://sqs.us-east-1.amazonaws.com/123/dlq")
    monkeypatch.setenv("DEFAULT_BUCKET", "b")

    deleted_handles: list[str] = []
    started_inputs: list[dict[str, Any]] = []

    class FakeSQS:
        def __init__(self) -> None:
            self.called = False

        def receive_message(self, **kwargs):
            if self.called:
                return {"Messages": []}
            self.called = True
            return {
                "Messages": [
                    {
                        "MessageId": "msg-1",
                        "ReceiptHandle": "rh-1",
                        "Body": json.dumps({"bucket": "b", "key": "uploads/12345.jpg"}),
                    },
                    {
                        "MessageId": "msg-2",
                        "ReceiptHandle": "rh-2",
                        "Body": json.dumps(
                            {
                                "detail": {
                                    "bucket": {"name": "b"},
                                    "object": {"key": "uploads/67890.jpg"},
                                }
                            }
                        ),
                    },
                ]
            }

        def delete_message(self, QueueUrl: str, ReceiptHandle: str):
            deleted_handles.append(ReceiptHandle)

    class FakeSFN:
        def start_execution(self, stateMachineArn: str, name: str, input: str):
            started_inputs.append(json.loads(input))
            return {"executionArn": f"{stateMachineArn}:{name}"}

    result = reprocessor_app.lambda_handler(
        {"maxMessages": 5},
        DummyContext(),
        sqs_client=FakeSQS(),
        sfn_client=FakeSFN(),
    )

    assert result["mode"] == "dlq"
    assert result["reprocessedCount"] == 2
    assert result["failedToReprocessCount"] == 0
    assert deleted_handles == ["rh-1", "rh-2"]
    assert started_inputs == [
        {"bucket": "b", "key": "uploads/12345.jpg"},
        {"bucket": "b", "key": "uploads/67890.jpg"},
    ]


def test_consolidator_works_without_pillow_installed(monkeypatch):
    """Garantiza que ConsolidatorFunction no dependa de PillowLayer en tiempo de ejecucion."""
    import sys

    monkeypatch.setitem(sys.modules, "PIL", None)
    reloaded_utils = load_lambda_module("layers/common/python/shared/image_utils.py", "image_utils_no_pil")
    assert reloaded_utils.extract_image_id("uploads/abc.jpg") == "abc"


def test_dashboard_api_serves_spa_and_endpoints(monkeypatch):
    """Valida que DashboardApiFunction sirva la SPA y consulte estado y logs."""
    from datetime import datetime, timedelta, timezone

    monkeypatch.setenv("STACK_NAME", "serverless-image-pipeline")
    monkeypatch.setenv("IMAGES_BUCKET", "bucket-demo")
    monkeypatch.setenv("STATE_MACHINE_ARN", "arn:aws:states:us-east-1:123:stateMachine:pipeline")
    monkeypatch.setenv("DLQ_URL", "https://sqs.us-east-1.amazonaws.com/123/dlq")
    monkeypatch.setenv("DLQ_ALARM_NAME", "dlq-alarm")
    monkeypatch.setenv("REPROCESSOR_FUNCTION_NAME", "reproc-fn")

    # 1. GET / debe retornar el HTML del frontend
    html_res = dashboard_api_app.lambda_handler({"rawPath": "/", "requestContext": {"http": {"method": "GET"}}})
    assert html_res["statusCode"] == 200
    assert "PIPELINE DISTRIBUIDO FAN-OUT" in html_res["body"]

    # 2. POST /api/upload-url modo corrupto
    s3 = InMemoryS3Client()
    corrupt_res = dashboard_api_app.lambda_handler(
        {
            "rawPath": "/api/upload-url",
            "requestContext": {"http": {"method": "POST"}},
            "body": json.dumps({"mode": "corrupt", "imageId": "demo-err"}),
        },
        s3_client=s3,
    )
    assert corrupt_res["statusCode"] == 200
    parsed_corrupt = json.loads(corrupt_res["body"])
    assert parsed_corrupt["imageId"] == "demo-err-corrupt"
    assert ("bucket-demo", "uploads/demo-err-corrupt.jpg") in s3.objects

    # 3. GET /api/status/{imageId}
    t0 = datetime.now(timezone.utc)
    s3.put_object(
        Bucket="bucket-demo",
        Key="reports/12345.json",
        Body=json.dumps(
            {
                "imageId": "12345",
                "status": "COMPLETED",
                "thumbnail": "s3://bucket-demo/processed/thumbnail/12345.jpg",
                "web": "s3://bucket-demo/processed/web/12345.jpg",
                "mobile": "s3://bucket-demo/processed/mobile/12345.jpg",
                "metadata": {"width": 1920, "height": 1080},
            }
        ).encode("utf-8"),
    )

    class FakeS3WithPresign(InMemoryS3Client):
        def __init__(self, base: InMemoryS3Client):
            self.objects = base.objects

        def head_object(self, Bucket: str, Key: str):
            if (Bucket, Key) not in self.objects:
                raise ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject")
            return {"ContentLength": len(self.objects[(Bucket, Key)]["Body"]), "ContentType": "application/json"}

        def generate_presigned_url(self, ClientMethod: str, Params: dict, ExpiresIn: int = 3600):
            return f"https://signed.example/{Params['Key']}"

    class FakeSFNStatus:
        def list_executions(self, **kwargs):
            return {
                "executions": [
                    {
                        "executionArn": "arn:aws:states:us-east-1:123:execution:pipeline:exec-1",
                        "name": "exec-1",
                        "status": "SUCCEEDED",
                        "startDate": t0,
                        "stopDate": t0 + timedelta(seconds=2),
                    }
                ]
            }

        def describe_execution(self, executionArn: str):
            return {
                "executionArn": executionArn,
                "name": "exec-1",
                "status": "SUCCEEDED",
                "startDate": t0,
                "stopDate": t0 + timedelta(seconds=2),
                "input": json.dumps({"bucket": "bucket-demo", "key": "uploads/12345.jpg"}),
            }

        def get_execution_history(self, **kwargs):
            return {
                "events": [
                    {"timestamp": t0 + timedelta(milliseconds=100), "type": "TaskStateEntered", "stateEnteredEventDetails": {"name": "GenerateThumbnail"}},
                    {"timestamp": t0 + timedelta(milliseconds=900), "type": "TaskStateExited", "stateExitedEventDetails": {"name": "GenerateThumbnail"}},
                    {"timestamp": t0 + timedelta(milliseconds=950), "type": "TaskStateEntered", "stateEnteredEventDetails": {"name": "ConsolidateResults"}},
                    {"timestamp": t0 + timedelta(milliseconds=1300), "type": "TaskStateExited", "stateExitedEventDetails": {"name": "ConsolidateResults"}},
                ]
            }

    st_res = dashboard_api_app.lambda_handler(
        {"rawPath": "/api/status/12345", "requestContext": {"http": {"method": "GET"}}},
        s3_client=FakeS3WithPresign(s3),
        sfn_client=FakeSFNStatus(),
    )
    assert st_res["statusCode"] == 200
    st_body = json.loads(st_res["body"])
    assert st_body["status"] == "SUCCEEDED"
    assert st_body["report"]["imageId"] == "12345"
    assert st_body["telemetry"]["branches"][0]["durationMs"] == 800.0



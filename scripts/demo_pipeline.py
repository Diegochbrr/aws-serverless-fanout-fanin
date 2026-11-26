"""Script interactivo de demostracion End-to-End en AWS (Happy Path + Fallo a DLQ + Reprocesamiento).

Ejemplos de uso (una vez desplegado con `sam deploy`):
    py -3.13 scripts/demo_pipeline.py --action happy-path
    py -3.13 scripts/demo_pipeline.py --action error-dlq
    py -3.13 scripts/demo_pipeline.py --action reprocess-dlq
"""

from __future__ import annotations

import argparse
import json
import time
from io import BytesIO
from typing import Any

import boto3
from PIL import Image, ImageDraw


def get_stack_outputs(stack_name: str, region: str) -> dict[str, str]:
    cfn = boto3.client("cloudformation", region_name=region)
    stacks = cfn.describe_stacks(StackName=stack_name)["Stacks"]
    outputs = stacks[0].get("Outputs", [])
    return {item["OutputKey"]: item["OutputValue"] for item in outputs}


def generate_sample_product_jpeg(width: int = 1920, height: int = 1080) -> bytes:
    """Genera una imagen JPEG Full HD de prueba para demostrar el pipeline."""
    img = Image.new("RGB", (width, height), color=(24, 58, 108))
    draw = ImageDraw.Draw(img)
    draw.rectangle([120, 120, width - 120, height - 120], outline=(255, 204, 77), width=12)
    draw.rectangle([260, 260, width - 260, height - 260], fill=(242, 246, 252))
    draw.text((340, 460), "AWS SERVERLESS FAN-OUT / FAN-IN DEMO", fill=(24, 58, 108))
    draw.text((340, 540), f"Original Resolution: {width}x{height} px", fill=(70, 90, 120))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def wait_for_execution(sfn_client: Any, state_machine_arn: str, since_epoch: float, timeout_s: int = 60) -> dict[str, Any]:
    deadline = time.time() + timeout_s
    target_arn: str | None = None

    while time.time() < deadline:
        if target_arn is None:
            listed = sfn_client.list_executions(stateMachineArn=state_machine_arn, maxResults=5)
            for item in listed.get("executions", []):
                if item["startDate"].timestamp() >= since_epoch - 2:
                    target_arn = item["executionArn"]
                    break
        else:
            desc = sfn_client.describe_execution(executionArn=target_arn)
            if desc["status"] in ("SUCCEEDED", "FAILED", "TIMED_OUT", "ABORTED"):
                return desc
        time.sleep(2)

    raise TimeoutError("Tiempo de espera agotado esperando la ejecucion de Step Functions.")


def run_happy_path(outputs: dict[str, str], region: str, image_id: str) -> None:
    s3 = boto3.client("s3", region_name=region)
    sfn = boto3.client("stepfunctions", region_name=region)

    bucket = outputs["ImagesBucketName"]
    sm_arn = outputs["StateMachineArn"]
    upload_key = f"uploads/{image_id}.jpg"

    sample_bytes = generate_sample_product_jpeg(1920, 1080)
    since = time.time()
    print(f"[1/3] Subiendo imagen {upload_key} ({len(sample_bytes)} bytes) a s3://{bucket} ...")
    s3.put_object(Bucket=bucket, Key=upload_key, Body=sample_bytes, ContentType="image/jpeg")

    print("[2/3] Esperando ejecucion paralela Fan-Out y consolidacion Fan-In en Step Functions...")
    result = wait_for_execution(sfn, sm_arn, since_epoch=since)
    print(f"      Estado de ejecucion: {result['status']} ({result['executionArn']})")
    if result["status"] != "SUCCEEDED":
        raise RuntimeError(
            f"La ejecucion termino en estado {result['status']}: {result.get('error')} - {result.get('cause')}"
        )

    report_key = f"reports/{image_id}.json"
    print(f"[3/3] Descargando reporte consolidado s3://{bucket}/{report_key}:")
    report_obj = s3.get_object(Bucket=bucket, Key=report_key)
    print(report_obj["Body"].read().decode("utf-8"))


def run_error_dlq(outputs: dict[str, str], region: str, image_id: str) -> None:
    s3 = boto3.client("s3", region_name=region)
    sfn = boto3.client("stepfunctions", region_name=region)
    sqs = boto3.client("sqs", region_name=region)

    bucket = outputs["ImagesBucketName"]
    sm_arn = outputs["StateMachineArn"]
    dlq_url = outputs["ProcessingDLQUrl"]
    corrupt_key = f"uploads/{image_id}.jpg"

    since = time.time()
    print(f"[1/3] Subiendo archivo CORRUPTO a s3://{bucket}/{corrupt_key} para probar resiliencia...")
    s3.put_object(Bucket=bucket, Key=corrupt_key, Body=b"NOT_A_VALID_JPEG_BINARY", ContentType="image/jpeg")

    print("[2/3] Esperando captura de error (Catch -> SendFailureToDLQ) en Step Functions...")
    result = wait_for_execution(sfn, sm_arn, since_epoch=since)
    print(f"      Estado esperado FAILED confirmado: {result['status']}")

    print("[3/3] Consultando atributos de la cola SQS Dead Letter Queue...")
    attrs = sqs.get_queue_attributes(
        QueueUrl=dlq_url,
        AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"],
    )["Attributes"]
    print(f"      Mensajes en DLQ listos para inspeccion/reprocesamiento: {json.dumps(attrs, indent=2)}")


def run_reprocess_dlq(outputs: dict[str, str], region: str, image_id: str) -> None:
    s3 = boto3.client("s3", region_name=region)
    lambda_client = boto3.client("lambda", region_name=region)

    bucket = outputs["ImagesBucketName"]
    reprocessor_fn = outputs["ReprocessorFunctionName"]
    fixed_key = f"uploads/{image_id}.jpg"

    print(f"[1/2] Reemplazando {fixed_key} con una imagen JPEG valida antes de reprocesar...")
    s3.put_object(
        Bucket=bucket,
        Key=fixed_key,
        Body=generate_sample_product_jpeg(1600, 900),
        ContentType="image/jpeg",
    )

    print(f"[2/2] Invocando Lambda '{reprocessor_fn}' para drenar y reprocesar la DLQ...")
    inv = lambda_client.invoke(
        FunctionName=reprocessor_fn,
        Payload=json.dumps({"maxMessages": 10}).encode("utf-8"),
    )
    payload = json.loads(inv["Payload"].read().decode("utf-8"))
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="Demostracion automatizada del pipeline Serverless AWS")
    parser.add_argument("--stack-name", default="serverless-image-pipeline")
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument(
        "--action",
        choices=["happy-path", "error-dlq", "reprocess-dlq"],
        default="happy-path",
    )
    parser.add_argument("--image-id", default="12345")
    args = parser.parse_args()

    outputs = get_stack_outputs(args.stack_name, args.region)
    if args.action == "happy-path":
        run_happy_path(outputs, args.region, args.image_id)
    elif args.action == "error-dlq":
        run_error_dlq(outputs, args.region, f"{args.image_id}-corrupt")
    elif args.action == "reprocess-dlq":
        run_reprocess_dlq(outputs, args.region, f"{args.image_id}-corrupt")


if __name__ == "__main__":
    main()

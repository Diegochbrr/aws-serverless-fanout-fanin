"""Funciones auxiliares de S3 y procesamiento de imagenes con Pillow."""

from __future__ import annotations

from io import BytesIO
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote_plus

import boto3
from botocore.exceptions import ClientError

from shared.exceptions import ImageNotFoundError, InvalidImageError

if TYPE_CHECKING:
    from PIL import Image


def _load_pil():
    """Carga perezosa de Pillow para que Lambdas sin PillowLayer (Consolidator) usen utilidades S3."""
    from PIL import ExifTags, Image, ImageOps, UnidentifiedImageError

    Image.MAX_IMAGE_PIXELS = 80_000_000
    return ExifTags, Image, ImageOps, UnidentifiedImageError


def get_s3_client(s3_client: Any = None) -> Any:
    """Retorna el cliente S3 inyectado (tests) o crea uno nuevo con boto3."""
    return s3_client if s3_client is not None else boto3.client("s3")


def extract_image_id(s3_key: str) -> str:
    """Extrae el identificador base de una clave S3 (ej. 'uploads/12345.jpg' -> '12345')."""
    decoded_key = unquote_plus(s3_key).strip("/")
    stem = PurePosixPath(decoded_key).stem
    if not stem:
        raise InvalidImageError(f"No se pudo extraer un imageId valido desde la clave '{s3_key}'.")
    return stem


def download_image_bytes(bucket: str, key: str, s3_client: Any = None) -> tuple[bytes, str]:
    """Descarga los bytes de la imagen desde S3 soportando claves crudas o URL-encoded."""
    client = get_s3_client(s3_client)
    candidates = [key]
    decoded = unquote_plus(key)
    if decoded != key:
        candidates.append(decoded)

    last_error: Exception | None = None
    for candidate_key in candidates:
        try:
            response = client.get_object(Bucket=bucket, Key=candidate_key)
            raw_bytes = response["Body"].read()
            if not raw_bytes:
                raise InvalidImageError(
                    f"El archivo s3://{bucket}/{candidate_key} esta vacio (0 bytes)."
                )
            return raw_bytes, candidate_key
        except ClientError as exc:
            error_code = exc.response.get("Error", {}).get("Code", "")
            if error_code in ("NoSuchKey", "404", "NotFound"):
                last_error = exc
                continue
            raise

    raise ImageNotFoundError(
        f"No se encontro la imagen s3://{bucket}/{key}."
    ) from last_error


def open_and_validate_image(raw_bytes: bytes) -> Image.Image:
    """Abre y decodifica completamente la imagen para detectar corrupcion de forma temprana."""
    if not raw_bytes:
        raise InvalidImageError("El contenido binario de la imagen esta vacio.")
    _, Image, _, UnidentifiedImageError = _load_pil()
    try:
        img = Image.open(BytesIO(raw_bytes))
        img.load()
        return img
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        SyntaxError,
        ValueError,
    ) as exc:
        raise InvalidImageError(f"Archivo de imagen invalido o corrupto: {exc}") from exc


def normalize_to_rgb(img: Image.Image) -> Image.Image:
    """Aplica orientacion EXIF y convierte imagenes con transparencia a fondo blanco RGB."""
    _, Image, ImageOps, _ = _load_pil()
    transposed = ImageOps.exif_transpose(img)
    if transposed.mode in ("RGBA", "LA") or (
        transposed.mode == "P" and "transparency" in transposed.info
    ):
        rgba = transposed.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[3])
        return background
    if transposed.mode != "RGB":
        return transposed.convert("RGB")
    return transposed


def resize_and_encode_jpeg(
    raw_bytes: bytes,
    max_width: int,
    max_height: int,
    quality: int,
    progressive: bool = False,
) -> tuple[bytes, int, int]:
    """Redimensiona manteniendo proporcion sin agrandar y codifica como JPEG optimizado."""
    _, Image, _, _ = _load_pil()
    img = open_and_validate_image(raw_bytes)
    rgb_img = normalize_to_rgb(img)
    rgb_img.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)

    buffer = BytesIO()
    rgb_img.save(
        buffer,
        format="JPEG",
        quality=quality,
        optimize=True,
        progressive=progressive,
    )
    return buffer.getvalue(), rgb_img.width, rgb_img.height


def extract_technical_metadata(raw_bytes: bytes) -> dict[str, Any]:
    """Extrae dimensiones, formato, modo de color, peso y metadatos EXIF seguros."""
    ExifTags, _, ImageOps, _ = _load_pil()
    img = open_and_validate_image(raw_bytes)
    original_format = img.format or "UNKNOWN"
    original_mode = img.mode

    # Obtenemos dimensiones reales respetando orientacion EXIF
    oriented = ImageOps.exif_transpose(img)
    width, height = oriented.size

    exif_summary: dict[str, str] = {}
    try:
        raw_exif = img.getexif()
        if raw_exif:
            allowed_tags = {"Make", "Model", "DateTime", "Software", "Orientation"}
            for tag_id, value in raw_exif.items():
                tag_name = str(ExifTags.TAGS.get(tag_id, tag_id))
                if tag_name in allowed_tags and value is not None:
                    exif_summary[tag_name] = str(value)[:120]
    except Exception:
        # Los metadatos EXIF opcionales nunca deben bloquear la extraccion principal
        pass

    metadata: dict[str, Any] = {
        "width": width,
        "height": height,
        "format": original_format,
        "mode": original_mode,
        "sizeBytes": len(raw_bytes),
        "aspectRatio": round(width / height, 4) if height else None,
    }
    if exif_summary:
        metadata["exif"] = exif_summary
    return metadata


def upload_bytes_to_s3(
    bucket: str,
    key: str,
    body: bytes,
    content_type: str,
    s3_client: Any = None,
) -> str:
    """Escribe un objeto en S3 y retorna su URI canonica s3://bucket/key."""
    client = get_s3_client(s3_client)
    client.put_object(
        Bucket=bucket,
        Key=key,
        Body=body,
        ContentType=content_type,
    )
    return f"s3://{bucket}/{key}"

from __future__ import annotations

import base64
from typing import Any


def normalize_image_media_type(media_type: Any) -> str | None:
    if not isinstance(media_type, str):
        return None
    normalized = media_type.strip().lower()
    if not normalized.startswith("image/"):
        return None
    if normalized == "image/jpg":
        return "image/jpeg"
    return normalized


def parse_base64_data_url(value: Any) -> tuple[str | None, str | None]:
    if not isinstance(value, str):
        return None, None
    raw = value.strip()
    if not raw.startswith("data:"):
        return None, None

    header, sep, payload = raw.partition(",")
    if not sep:
        return None, None

    meta = header[5:]
    media_type = meta.split(";", 1)[0].strip().lower() if meta else None
    if ";base64" not in meta.lower():
        return media_type, None
    return media_type, payload


def _decode_base64_sample(data: str) -> bytes:
    compact = "".join(str(data).split())
    if not compact:
        return b""

    sample = compact[:4096]
    sample = sample[: len(sample) - (len(sample) % 4)]
    if not sample:
        return b""

    padded = sample + ("=" * ((4 - (len(sample) % 4)) % 4))
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            return decoder(padded)
        except Exception:
            continue
    return b""


def detect_image_media_type_from_base64(data: Any) -> str | None:
    if not isinstance(data, str) or not data:
        return None

    head = _decode_base64_sample(data)
    if not head:
        return None

    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"GIF87a") or head.startswith(b"GIF89a"):
        return "image/gif"
    if len(head) >= 12 and head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"BM"):
        return "image/bmp"
    if head.startswith(b"\x00\x00\x01\x00"):
        return "image/x-icon"
    if head.startswith(b"II*\x00") or head.startswith(b"MM\x00*"):
        return "image/tiff"

    try:
        text = head.decode("utf-8", errors="ignore").lstrip()
    except Exception:
        return None
    if text.startswith("<svg") or text.startswith("<?xml") and "<svg" in text:
        return "image/svg+xml"
    return None


def resolve_image_media_type(
    *,
    declared_media_type: Any,
    base64_data: Any,
    default_media_type: str = "image/jpeg",
) -> tuple[str, bool]:
    declared = normalize_image_media_type(declared_media_type)
    payload = base64_data
    if isinstance(base64_data, str) and base64_data.strip().startswith("data:"):
        data_url_media_type, data_payload = parse_base64_data_url(base64_data)
        if not declared:
            declared = normalize_image_media_type(data_url_media_type)
        if data_payload:
            payload = data_payload

    detected = detect_image_media_type_from_base64(payload)

    if detected and declared and detected != declared:
        return detected, True
    if detected:
        return detected, False
    if declared:
        return declared, False
    return default_media_type, False


def normalize_image_data_url(
    data_url: Any,
    *,
    default_media_type: str = "image/jpeg",
) -> tuple[str, str | None, bool]:
    if not isinstance(data_url, str):
        return "", None, False

    declared_media_type, payload = parse_base64_data_url(data_url)
    if payload is None:
        return data_url, normalize_image_media_type(declared_media_type), False

    resolved_media_type, mismatch = resolve_image_media_type(
        declared_media_type=declared_media_type,
        base64_data=payload,
        default_media_type=default_media_type,
    )
    declared_normalized = normalize_image_media_type(declared_media_type)
    changed = mismatch or declared_normalized != resolved_media_type

    if changed:
        return f"data:{resolved_media_type};base64,{payload}", resolved_media_type, True
    return data_url, resolved_media_type, False

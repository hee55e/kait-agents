from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import unicodedata
import zipfile
from io import BytesIO
from pathlib import PurePath
from typing import Any
from urllib.parse import quote

from kait_os_main.core.config import Config as CoreConfig
from kait_os_main.core.config import config as app_config

from .contracts import AssetContractError

_ACCESS_ROUTE_PREFIX = "/api/v1/assets/access/"
_PUBLIC_ACCESS_ROUTE_PREFIX = "/api/v1/assets/public/"
_PUBLIC_ACCESS_MODE = "absolute_url"
_SIGNED_ACCESS_MODE = "signed_url"
_MAX_PUBLIC_FILENAME_UTF8_BYTES = 180
_PUBLIC_FILENAME_UNSAFE_CHARS = frozenset('\\/:*?"<>|;%')
_WINDOWS_RESERVED_FILENAMES = frozenset({
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
})
_ZIP_MIME_TYPES = frozenset({"application/zip", "application/x-zip", "application/x-zip-compressed"})
_APK_MIME_TYPE = "application/vnd.android.package-archive"
_GENERIC_BINARY_MIME_TYPES = frozenset({"application/octet-stream"})


def _truncate_utf8(value: str, *, max_bytes: int) -> str:
    kept: list[str] = []
    used = 0
    for char in value:
        encoded_size = len(char.encode("utf-8"))
        if used + encoded_size > max_bytes:
            break
        kept.append(char)
        used += encoded_size
    return "".join(kept)


def normalize_public_asset_filename(filename: str | None) -> str | None:
    raw = str(filename or "").strip().replace("\\", "/")
    basename = PurePath(raw).name if raw else ""
    if not basename:
        return None

    cleaned = "".join(
        "_" if char in _PUBLIC_FILENAME_UNSAFE_CHARS or unicodedata.category(char).startswith("C") else char
        for char in basename
    ).strip(" .")
    if cleaned in {"", ".", ".."}:
        return None

    suffix = PurePath(cleaned).suffix
    if len(suffix.encode("utf-8")) > 20:
        suffix = ""
    stem = cleaned[: -len(suffix)] if suffix else cleaned
    remaining_bytes = _MAX_PUBLIC_FILENAME_UTF8_BYTES - len(suffix.encode("utf-8"))
    bounded_stem = _truncate_utf8(stem, max_bytes=max(1, remaining_bytes)).rstrip(" .") or "asset"
    bounded = f"{bounded_stem}{suffix}".strip(" .")
    if bounded.split(".", 1)[0].upper() in _WINDOWS_RESERVED_FILENAMES:
        bounded = f"asset-{bounded}"
    return _truncate_utf8(bounded, max_bytes=_MAX_PUBLIC_FILENAME_UTF8_BYTES).rstrip(" .") or None


def build_asset_content_disposition(
    filename: str | None,
    *,
    body: bytes | None,
    mime_type: str,
) -> str | None:
    normalized_mime = str(mime_type or "").split(";", 1)[0].strip().lower()
    safe_filename = normalize_public_asset_filename(filename)

    suffix: str | None = None
    fallback_filename: str | None = None
    if normalized_mime == _APK_MIME_TYPE:
        suffix, fallback_filename = ".apk", "asset.apk"
    elif normalized_mime in _GENERIC_BINARY_MIME_TYPES and safe_filename and safe_filename.lower().endswith(".apk"):
        suffix, fallback_filename = ".apk", "asset.apk"
    elif normalized_mime in _ZIP_MIME_TYPES:
        suffix, fallback_filename = ".zip", "asset.zip"
    elif normalized_mime in _GENERIC_BINARY_MIME_TYPES and body is not None and zipfile.is_zipfile(BytesIO(body)):
        suffix, fallback_filename = ".zip", "asset.zip"
    else:
        return None

    safe_filename = safe_filename or fallback_filename
    if not safe_filename.lower().endswith(suffix):
        safe_filename = normalize_public_asset_filename(f"{safe_filename}{suffix}") or fallback_filename

    ascii_name = safe_filename.encode("ascii", errors="ignore").decode("ascii").strip(" .")
    if not ascii_name or ascii_name in {suffix, suffix.lstrip(".")}:
        ascii_name = fallback_filename
    encoded_filename = quote(safe_filename, safe="!#$&+-.^_`|~")
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded_filename}'


class SignedAccessTokenError(AssetContractError):
    pass


class SignedAccessTokenInvalidError(SignedAccessTokenError):
    def __init__(self, message: str = "Invalid signed asset token") -> None:
        super().__init__(message, error_code="token_invalid", status_code=403)


class SignedAccessTokenExpiredError(SignedAccessTokenError):
    def __init__(self, message: str = "Signed asset token has expired") -> None:
        super().__init__(message, error_code="token_expired", status_code=410)


class PublicAccessTokenInvalidError(AssetContractError):
    def __init__(self, message: str = "Invalid public asset token") -> None:
        super().__init__(message, error_code="public_token_invalid", status_code=403)


def _resolve_secret_key_bytes() -> bytes:
    secret = getattr(app_config, "SECRET_KEY", None) or getattr(CoreConfig, "SECRET_KEY", None)
    if not isinstance(secret, str) or not secret.strip():
        raise AssetContractError(
            "SECRET_KEY is not configured for signed access",
            error_code="signing_config_missing",
        )
    if len(secret.strip()) < 16:
        raise AssetContractError(
            "SECRET_KEY is too short for signed access",
            error_code="signing_config_missing",
        )
    return secret.encode("utf-8")


def _encode_base64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode_base64url(value: str) -> bytes:
    padded = value + ("=" * ((4 - len(value) % 4) % 4))
    try:
        decoded = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
    except Exception as exc:
        raise SignedAccessTokenInvalidError() from exc
    # Python's decoder accepts non-canonical trailing bits, and permissive
    # base64url decoding can ignore junk.  Bearer tokens have one canonical
    # textual identity, so require an exact round trip before verification.
    if not decoded or _encode_base64url(decoded) != value:
        raise SignedAccessTokenInvalidError()
    return decoded


def _validate_canonical_url(canonical_url: str) -> str:
    value = str(canonical_url or "").strip()
    if not value.startswith("/"):
        raise AssetContractError(
            "canonical_url must be a relative application path",
            error_code="invalid_canonical_url",
        )
    if not (
        value.startswith("/files/")
        or value.startswith("/api/v1/image-search/assets/")
        or value.startswith("/api/v1/video-search/assets/")
        or value.startswith("/api/v1/audio-search/assets/")
    ):
        raise AssetContractError(
            "canonical_url is not a supported canonical asset route",
            error_code="invalid_canonical_url",
            detail={"canonical_url": value},
        )
    return value


def issue_signed_access_token(
    *,
    canonical_url: str,
    asset_kind: str,
    expires_in_seconds: int,
    consumer: str | None = None,
    content_disposition: str | None = None,
    owner_user_id: str | None = None,
    owner_ai_instance_id: str | None = None,
    asset_role: str | None = None,
    now_ts: int | None = None,
) -> dict[str, Any]:
    secret = _resolve_secret_key_bytes()
    normalized_url = _validate_canonical_url(canonical_url)
    current_ts = int(now_ts if now_ts is not None else time.time())
    expires_at_ts = current_ts + int(expires_in_seconds)
    payload = {
        "canonical_url": normalized_url,
        "asset_kind": str(asset_kind or "file"),
        "exp": expires_at_ts,
    }
    payload["access_mode"] = _SIGNED_ACCESS_MODE
    if consumer:
        payload["consumer"] = str(consumer)
    if content_disposition:
        payload["content_disposition"] = str(content_disposition)
    if owner_user_id:
        payload["owner_user_id"] = str(owner_user_id)
    if owner_ai_instance_id:
        payload["owner_ai_instance_id"] = str(owner_ai_instance_id)
    if asset_role:
        payload["asset_role"] = str(asset_role)

    payload_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    signature = hmac.new(secret, payload_bytes, hashlib.sha256).digest()
    token = f"{_encode_base64url(payload_bytes)}.{_encode_base64url(signature)}"
    return {
        "token": token,
        "canonical_url": normalized_url,
        "asset_kind": payload["asset_kind"],
        "expires_at_timestamp": expires_at_ts,
        "consumer": payload.get("consumer"),
        "content_disposition": payload.get("content_disposition"),
        "owner_user_id": payload.get("owner_user_id"),
        "owner_ai_instance_id": payload.get("owner_ai_instance_id"),
        "asset_role": payload.get("asset_role"),
    }


def issue_public_access_token(
    *,
    canonical_url: str,
    asset_kind: str,
    consumer: str | None = None,
    filename: str | None = None,
    owner_user_id: str | None = None,
    owner_ai_instance_id: str | None = None,
    asset_role: str | None = None,
) -> dict[str, Any]:
    """Issue a stable opaque bearer URL token for absolute_url delivery."""
    secret = _resolve_secret_key_bytes()
    normalized_url = _validate_canonical_url(canonical_url)
    payload = {
        "access_mode": _PUBLIC_ACCESS_MODE,
        "canonical_url": normalized_url,
        "asset_kind": str(asset_kind or "file"),
    }
    if consumer:
        payload["consumer"] = str(consumer)
    normalized_filename = normalize_public_asset_filename(filename)
    if normalized_filename:
        payload["filename"] = normalized_filename
    if owner_user_id:
        payload["owner_user_id"] = str(owner_user_id)
    if owner_ai_instance_id:
        payload["owner_ai_instance_id"] = str(owner_ai_instance_id)
    if asset_role:
        payload["asset_role"] = str(asset_role)

    payload_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    signature = hmac.new(secret, payload_bytes, hashlib.sha256).digest()
    token = f"{_encode_base64url(payload_bytes)}.{_encode_base64url(signature)}"
    result = {
        "token": token,
        "access_path": f"{_PUBLIC_ACCESS_ROUTE_PREFIX}{token}",
        "canonical_url": normalized_url,
        "asset_kind": payload["asset_kind"],
        "consumer": payload.get("consumer"),
        "owner_user_id": payload.get("owner_user_id"),
        "owner_ai_instance_id": payload.get("owner_ai_instance_id"),
        "asset_role": payload.get("asset_role"),
    }
    if normalized_filename:
        result["filename"] = normalized_filename
    return result


def verify_public_access_token(token: str) -> dict[str, Any]:
    raw = str(token or "").strip()
    if not raw or "." not in raw:
        raise PublicAccessTokenInvalidError()

    encoded_payload, encoded_signature = raw.split(".", 1)
    try:
        payload_bytes = _decode_base64url(encoded_payload)
        supplied_signature = _decode_base64url(encoded_signature)
    except SignedAccessTokenInvalidError as exc:
        raise PublicAccessTokenInvalidError() from exc

    expected_signature = hmac.new(_resolve_secret_key_bytes(), payload_bytes, hashlib.sha256).digest()
    if not hmac.compare_digest(supplied_signature, expected_signature):
        raise PublicAccessTokenInvalidError()

    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception as exc:
        raise PublicAccessTokenInvalidError() from exc
    if not isinstance(payload, dict) or payload.get("access_mode") != _PUBLIC_ACCESS_MODE:
        raise PublicAccessTokenInvalidError()

    try:
        canonical_url = _validate_canonical_url(str(payload.get("canonical_url") or ""))
    except AssetContractError as exc:
        raise PublicAccessTokenInvalidError() from exc
    payload["canonical_url"] = canonical_url
    payload["access_path"] = f"{_PUBLIC_ACCESS_ROUTE_PREFIX}{raw}"
    return payload


def verify_signed_access_token(token: str, *, now_ts: int | None = None) -> dict[str, Any]:
    raw = str(token or "").strip()
    if not raw or "." not in raw:
        raise SignedAccessTokenInvalidError()

    encoded_payload, encoded_signature = raw.split(".", 1)
    payload_bytes = _decode_base64url(encoded_payload)
    supplied_signature = _decode_base64url(encoded_signature)
    expected_signature = hmac.new(_resolve_secret_key_bytes(), payload_bytes, hashlib.sha256).digest()
    if not hmac.compare_digest(supplied_signature, expected_signature):
        raise SignedAccessTokenInvalidError()

    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception as exc:
        raise SignedAccessTokenInvalidError() from exc

    if not isinstance(payload, dict):
        raise SignedAccessTokenInvalidError()
    if payload.get("access_mode") not in {None, _SIGNED_ACCESS_MODE}:
        raise SignedAccessTokenInvalidError()

    try:
        canonical_url = _validate_canonical_url(str(payload.get("canonical_url") or ""))
        expires_at_ts = int(payload.get("exp"))
    except (AssetContractError, TypeError, ValueError) as exc:
        raise SignedAccessTokenInvalidError() from exc
    current_ts = int(now_ts if now_ts is not None else time.time())
    if current_ts >= expires_at_ts:
        raise SignedAccessTokenExpiredError()

    payload["canonical_url"] = canonical_url
    payload["expires_at_timestamp"] = expires_at_ts
    payload["access_path"] = f"{_ACCESS_ROUTE_PREFIX}{raw}"
    return payload


__all__ = [
    "build_asset_content_disposition",
    "PublicAccessTokenInvalidError",
    "SignedAccessTokenError",
    "SignedAccessTokenExpiredError",
    "SignedAccessTokenInvalidError",
    "normalize_public_asset_filename",
    "issue_public_access_token",
    "issue_signed_access_token",
    "verify_public_access_token",
    "verify_signed_access_token",
]

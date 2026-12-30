"""Coupang CEA HMAC exact-byte request construction."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Iterable, Mapping
from urllib.parse import quote

COUPANG_BASE_URL = "https://api-gateway.coupang.com"
COUPANG_VENDOR_ID_ENV = "COUPANG_VENDOR_ID"
COUPANG_ACCESS_KEY_ENV = "COUPANG_ACCESS_KEY"
COUPANG_SECRET_KEY_ENV = "COUPANG_SECRET_KEY"
COUPANG_CREDENTIAL_ENV_KEYS = (
    COUPANG_VENDOR_ID_ENV,
    COUPANG_ACCESS_KEY_ENV,
    COUPANG_SECRET_KEY_ENV,
)


@dataclass(frozen=True, slots=True)
class CoupangSignedRequest:
    method: str
    path: str
    raw_query: str
    signed_datetime: str
    authorization: str
    url: str


def format_coupang_datetime(now: datetime | None = None) -> str:
    resolved = now or datetime.now(UTC)
    if resolved.tzinfo is None:
        resolved = resolved.replace(tzinfo=UTC)
    return resolved.astimezone(UTC).strftime("%y%m%dT%H%M%SZ")


def encode_coupang_path_segment(value: Any) -> str:
    return quote(str(value), safe="~-._")


def encode_coupang_query_component(value: Any) -> str:
    return quote(str(value), safe="~-._")


def build_coupang_raw_query(pairs: Iterable[tuple[str, Any]]) -> str:
    rendered: list[str] = []
    for raw_key, raw_value in pairs:
        key = str(raw_key or "")
        if not key:
            raise ValueError("Coupang query keys must not be empty")
        if raw_value is None:
            continue
        rendered.append(
            f"{encode_coupang_query_component(key)}={encode_coupang_query_component(raw_value)}"
        )
    return "&".join(rendered)


def build_coupang_authorization(
    *,
    method: str,
    path: str,
    raw_query: str,
    access_key: str,
    secret_key: str,
    now: datetime | None = None,
) -> tuple[str, str]:
    normalized_method = str(method or "").strip().upper()
    normalized_path = str(path or "")
    if not normalized_method:
        raise ValueError("Coupang method is required")
    if not normalized_path.startswith("/") or "?" in normalized_path or "#" in normalized_path:
        raise ValueError("Coupang path must be an origin-form path without query or fragment")
    normalized_access_key = str(access_key or "").strip()
    normalized_secret_key = str(secret_key or "").strip()
    if not normalized_access_key or not normalized_secret_key:
        raise ValueError("Coupang access key and secret key are required")

    signed_datetime = format_coupang_datetime(now)
    message = f"{signed_datetime}{normalized_method}{normalized_path}{raw_query}"
    signature = hmac.new(
        normalized_secret_key.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    authorization = (
        "CEA algorithm=HmacSHA256, "
        f"access-key={normalized_access_key}, signed-date={signed_datetime}, signature={signature}"
    )
    return authorization, signed_datetime


def freeze_coupang_signed_request(
    *,
    method: str,
    path: str,
    query_pairs: Iterable[tuple[str, Any]],
    access_key: str,
    secret_key: str,
    now: datetime | None = None,
) -> CoupangSignedRequest:
    raw_query = build_coupang_raw_query(query_pairs)
    authorization, signed_datetime = build_coupang_authorization(
        method=method,
        path=path,
        raw_query=raw_query,
        access_key=access_key,
        secret_key=secret_key,
        now=now,
    )
    url = f"{COUPANG_BASE_URL}{path}"
    if raw_query:
        url = f"{url}?{raw_query}"
    return CoupangSignedRequest(
        method=str(method).upper(),
        path=path,
        raw_query=raw_query,
        signed_datetime=signed_datetime,
        authorization=authorization,
        url=url,
    )


def resolve_coupang_query_pairs(
    query_order: Iterable[str],
    params: Mapping[str, Any],
) -> list[tuple[str, Any]]:
    ordered_keys = [str(key) for key in query_order]
    if len(ordered_keys) != len(set(ordered_keys)):
        raise ValueError("Coupang query_order contains duplicate keys")
    unknown = sorted(set(params) - set(ordered_keys))
    if unknown:
        raise ValueError(f"Coupang query parameters are not declared in query_order: {', '.join(unknown)}")
    return [(key, params[key]) for key in ordered_keys if key in params]


__all__ = [
    "COUPANG_ACCESS_KEY_ENV",
    "COUPANG_BASE_URL",
    "COUPANG_CREDENTIAL_ENV_KEYS",
    "COUPANG_SECRET_KEY_ENV",
    "COUPANG_VENDOR_ID_ENV",
    "CoupangSignedRequest",
    "build_coupang_authorization",
    "build_coupang_raw_query",
    "encode_coupang_path_segment",
    "encode_coupang_query_component",
    "format_coupang_datetime",
    "freeze_coupang_signed_request",
    "resolve_coupang_query_pairs",
]

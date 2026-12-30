from __future__ import annotations

from datetime import datetime, timezone
import json
import re
from typing import Any

import httpx

from kait_os_main.core.common.network_url_safety import (
    PublicNetworkAddressError,
    PublicNetworkAsyncHTTPTransport,
)

from .access_control import assert_asset_owner_access_allowed
from .access_signing import build_asset_content_disposition, issue_public_access_token, issue_signed_access_token
from .contracts import (
    DEFAULT_SIGNED_URL_EXPIRES_IN_SECONDS,
    DELIVERY_ABSOLUTE_URL,
    DELIVERY_SIGNED_URL,
    MAX_ASSET_DELIVERY_BYTES,
    AssetContractError,
    ResolvedAssetSource,
    ensure_delivery_type,
)
from .source_resolver import resolve_canonical_url, resolve_external_base_url


def _isoformat_utc(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat().replace("+00:00", "Z")


_PROVISION_PROBE_TIMEOUT_SECONDS = 10.0
_PROVISION_PROBE_ERROR_BODY_BYTES = 4096
_PROVISION_PROBE_HEADERS = {
    "Accept": "*/*",
    "User-Agent": "KAIT-assets-provision-probe/1.0",
}


async def _read_probe_error_body(response: httpx.Response) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        if not chunk:
            continue
        remaining = _PROVISION_PROBE_ERROR_BODY_BYTES - total
        if remaining <= 0:
            break
        chunks.append(chunk[:remaining])
        total += min(len(chunk), remaining)
        if total >= _PROVISION_PROBE_ERROR_BODY_BYTES:
            break
    return b"".join(chunks)


def _extract_probe_error_code(body: bytes) -> str | None:
    if not body:
        return None
    try:
        payload = json.loads(body.decode("utf-8", errors="replace"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    detail = payload.get("detail")
    if isinstance(detail, dict):
        candidate = detail.get("error_code")
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    candidate = payload.get("error_code")
    if isinstance(candidate, str) and candidate.strip():
        return candidate.strip()
    return None


async def _external_probe_request(client: httpx.AsyncClient, *, method: str, url: str) -> dict[str, Any]:
    headers = dict(_PROVISION_PROBE_HEADERS)
    if method == "GET":
        headers["Range"] = "bytes=0-0"
    async with client.stream(method, url, headers=headers) as response:
        body = b""
        if response.status_code >= 400:
            body = await _read_probe_error_body(response)
        error_code = _extract_probe_error_code(body)
        # Only classify the exact bounded edge diagnostic we observed. A generic
        # 530 or arbitrary page mentioning 1033 does not establish this cause.
        if response.status_code == 530 and str(response.headers.get('server') or '').lower() == 'cloudflare':
            text = body.decode('utf-8', errors='replace')
            if (re.search(r'<title>\s*Cloudflare Tunnel error\s*\|', text, re.I)
                    and re.search(r'<h1\b[^>]*>.*?<span>\s*1033\s*</span>.*?</h1>', text, re.I | re.S)):
                error_code = 'cloudflare_tunnel_1033'
        return {
            "method": method,
            "status_code": int(response.status_code),
            "content_type": str(response.headers.get("content-type") or "").split(";", 1)[0].strip() or None,
            "upstream_error_code": error_code,
        }


def _external_probe_reason(*, delivery: str, status_code: int, upstream_error_code: str | None) -> str:
    if upstream_error_code == 'cloudflare_tunnel_1033' and status_code == 530:
        return 'external_tunnel_disconnected'
    if upstream_error_code == "token_expired" or status_code == 410:
        return "signature_expired"
    if upstream_error_code == "token_invalid":
        return "signature_invalid_or_issuer_mismatch"
    if upstream_error_code == "public_token_invalid":
        return "public_token_invalid"
    if status_code == 404:
        return "path_not_public"
    if status_code in {401, 403}:
        return "signed_url_rejected" if delivery == DELIVERY_SIGNED_URL else "auth_required"
    return "unexpected_status"


async def _probe_external_access(*, url: str, delivery: str) -> dict[str, Any]:
    try:
        transport = PublicNetworkAsyncHTTPTransport()
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(_PROVISION_PROBE_TIMEOUT_SECONDS),
            follow_redirects=True,
            trust_env=False,
            transport=transport,
        ) as client:
            probe = await _external_probe_request(client, method="HEAD", url=url)
            if not 200 <= int(probe["status_code"]) < 400:
                probe = await _external_probe_request(client, method="GET", url=url)
    except PublicNetworkAddressError as exc:
        raise AssetContractError(
            "Provisioned URL is not reachable through a public network route",
            error_code="provision_external_access_failed",
            detail={
                "delivery": delivery,
                "reason_code": exc.result.error_code or "external_probe_blocked",
            },
            status_code=502,
        ) from exc
    except (httpx.HTTPError, OSError) as exc:
        raise AssetContractError(
            "Provisioned URL external access verification failed",
            error_code="provision_external_access_failed",
            detail={
                "delivery": delivery,
                "reason_code": "external_probe_failed",
                "exception_type": type(exc).__name__,
            },
            status_code=502,
        ) from exc

    status_code = int(probe["status_code"])
    if not 200 <= status_code < 400:
        reason_code = _external_probe_reason(
            delivery=delivery,
            status_code=status_code,
            upstream_error_code=probe.get("upstream_error_code"),
        )
        raise AssetContractError(
            f"Provisioned {delivery} URL failed external GET verification",
            error_code="provision_external_access_failed",
            detail={
                "delivery": delivery,
                "reason_code": reason_code,
                "external_status_code": status_code,
                "upstream_error_code": probe.get("upstream_error_code"),
                **({
                    "retryable": False,
                    "recovery": {
                        "action": "restore_existing_assets_public_gateway",
                        "component": "assets_public_delivery",
                        "verification_required": True,
                        "instruction": "Restore the configured Assets public gateway/tunnel, then verify the external download. Do not expose the full backend or change signing credentials.",
                    },
                } if reason_code == 'external_tunnel_disconnected' else {}),
            },
            status_code=502,
        )

    return {
        "verified": True,
        "probe_method": probe["method"],
        "status_code": status_code,
        "content_type": probe.get("content_type"),
    }


async def provision_asset(
    *,
    source_kind: str,
    source_value: str,
    resolved_source: ResolvedAssetSource | None = None,
    delivery: str,
    consumer: str | None = None,
    expires_in_seconds: int | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    resolved = resolved_source or await resolve_canonical_url(
        source_value,
        context=context,
        max_bytes=MAX_ASSET_DELIVERY_BYTES,
    )
    canonical_url = resolved.canonical_url
    if not canonical_url:
        raise AssetContractError(
            "Provision requires a canonical asset URL",
            error_code="invalid_canonical_url",
        )

    assert_asset_owner_access_allowed(
        canonical_url=canonical_url,
        asset_metadata=resolved.metadata,
        context=context,
    )

    normalized_delivery = ensure_delivery_type(delivery)
    asset_payload = resolved.asset_payload()
    content_disposition = build_asset_content_disposition(
        resolved.filename,
        body=resolved.payload_bytes,
        mime_type=resolved.mime_type,
    )
    provision: dict[str, Any]

    if normalized_delivery == DELIVERY_ABSOLUTE_URL:
        external_base = resolve_external_base_url(context=context)
        if not external_base:
            raise AssetContractError(
                "ASSETS_EXTERNAL_URL is required for absolute_url delivery (legacy EXTERNAL_URL is accepted as fallback)",
                error_code="provision_config_missing",
                detail={"missing_env_keys": ["ASSETS_EXTERNAL_URL"], "accepted_legacy_fallbacks": ["EXTERNAL_URL"]},
            )
        public_access = issue_public_access_token(
            canonical_url=canonical_url,
            asset_kind=resolved.asset_kind,
            consumer=consumer,
            filename=resolved.filename,
            owner_user_id=resolved.metadata.get("owner_user_id") if isinstance(resolved.metadata, dict) else None,
            owner_ai_instance_id=resolved.metadata.get("owner_ai_instance_id") if isinstance(resolved.metadata, dict) else None,
            asset_role=resolved.metadata.get("asset_role") if isinstance(resolved.metadata, dict) else None,
        )
        url = f"{external_base}{public_access['access_path']}"
        verification = await _probe_external_access(url=url, delivery=DELIVERY_ABSOLUTE_URL)
        provision = {
            "delivery": DELIVERY_ABSOLUTE_URL,
            "url": url,
            "external_access": {
                **verification,
                "auth": "opaque_bearer_url",
                "required_headers": {},
                "required_cookies": False,
            },
        }
    elif normalized_delivery == DELIVERY_SIGNED_URL:
        external_base = resolve_external_base_url(context=context)
        if not external_base:
            raise AssetContractError(
                "ASSETS_EXTERNAL_URL is required for signed_url delivery (legacy EXTERNAL_URL is accepted as fallback)",
                error_code="provision_config_missing",
                detail={"missing_env_keys": ["ASSETS_EXTERNAL_URL"], "accepted_legacy_fallbacks": ["EXTERNAL_URL"]},
            )
        expires = int(expires_in_seconds or DEFAULT_SIGNED_URL_EXPIRES_IN_SECONDS)
        signed = issue_signed_access_token(
            canonical_url=canonical_url,
            asset_kind=resolved.asset_kind,
            expires_in_seconds=expires,
            consumer=consumer,
            content_disposition=content_disposition,
            owner_user_id=resolved.metadata.get("owner_user_id") if isinstance(resolved.metadata, dict) else None,
            owner_ai_instance_id=resolved.metadata.get("owner_ai_instance_id") if isinstance(resolved.metadata, dict) else None,
            asset_role=resolved.metadata.get("asset_role") if isinstance(resolved.metadata, dict) else None,
        )
        access_path = signed["access_path"] if "access_path" in signed else f"/api/v1/assets/access/{signed['token']}"
        url = f"{external_base}{access_path}"
        verification = await _probe_external_access(url=url, delivery=DELIVERY_SIGNED_URL)
        provision = {
            "delivery": DELIVERY_SIGNED_URL,
            "url": url,
            "expires_at": _isoformat_utc(int(signed["expires_at_timestamp"])),
            "external_access": {
                **verification,
                "auth": "signed_url_token",
                "required_headers": {},
                "required_cookies": False,
            },
        }
    else:
        raise AssetContractError(
            f"Unsupported delivery: {delivery}",
            error_code="unsupported_delivery",
        )

    provision["consumer_semantics"] = "metadata_label"
    if consumer:
        provision["consumer"] = consumer

    return {
        "asset": asset_payload,
        "provision": provision,
    }


__all__ = ["provision_asset"]

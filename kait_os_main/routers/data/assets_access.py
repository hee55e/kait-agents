from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from kait_os_main.core.common.profile_image_derivatives import (
    DEFAULT_PROFILE_DERIVATIVE_EDGE,
    ProfileDerivativeUnsupported,
    bucket_profile_derivative_edge,
    ensure_profile_image_derivative,
)
from kait_os_main.services.assets import (
    AssetContractError,
    PublicAccessTokenInvalidError,
    SignedAccessTokenExpiredError,
    SignedAccessTokenInvalidError,
    read_canonical_asset_bytes,
    verify_public_access_token,
    verify_signed_access_token,
)
from kait_os_main.services.assets.access_signing import build_asset_content_disposition
from kait_os_main.services.assets.contracts import MAX_ASSET_DELIVERY_BYTES

router = APIRouter(prefix="/assets", tags=["Assets"])


def _signed_access_error_detail(exc: AssetContractError) -> dict[str, str]:
    if isinstance(exc, SignedAccessTokenExpiredError):
        reason_code = "signature_expired"
    elif isinstance(exc, SignedAccessTokenInvalidError):
        reason_code = "signature_invalid_or_issuer_mismatch"
    elif exc.error_code in {"path_not_found", "invalid_canonical_url", "invalid_source"}:
        reason_code = "path_not_public"
    else:
        reason_code = "asset_access_failed"
    return {
        "error_code": exc.error_code,
        "reason_code": reason_code,
        "error": str(exc),
    }


def _public_access_error_detail(exc: AssetContractError) -> dict[str, str]:
    if isinstance(exc, PublicAccessTokenInvalidError):
        reason_code = "public_token_invalid"
    elif exc.error_code in {"path_not_found", "invalid_canonical_url", "invalid_source"}:
        reason_code = "path_not_public"
    else:
        reason_code = "asset_access_failed"
    return {
        "error_code": exc.error_code,
        "reason_code": reason_code,
        "error": str(exc),
    }


def _download_content_disposition(filename: str | None, *, body: bytes, mime_type: str) -> str | None:
    return build_asset_content_disposition(filename, body=body, mime_type=mime_type)


def _asset_response(*, body: bytes, mime_type: str, consumer: str | None, cache_control: str) -> Response:
    headers: dict[str, str] = {
        "Cache-Control": cache_control,
        "X-Content-Type-Options": "nosniff",
    }
    if mime_type.split(";", 1)[0].strip().lower() == "image/svg+xml":
        from kait_os_main.modules.image_manager.services.storage_image_ops import validate_static_svg_bytes
        from kait_os_main.services.assets.contracts import STATIC_SVG_RESPONSE_HEADERS
        try:
            validate_static_svg_bytes(body)
        except ValueError as exc:
            raise HTTPException(status_code=415, detail="Unsupported static SVG") from exc
        headers.update(STATIC_SVG_RESPONSE_HEADERS)
    if cache_control.startswith("private"):
        headers["Pragma"] = "no-cache"
    # The token retains the full label. Only echo it if it is safe as an HTTP header.
    if isinstance(consumer, str) and consumer:
        if consumer.isascii() and consumer.isprintable() and consumer == consumer.strip():
            headers["X-KAIT-Asset-Consumer"] = consumer
    return Response(content=body, media_type=mime_type, headers=headers)


@router.get("/image-derivative/{family}/{filename}")
async def get_profile_image_derivative(
    family: str,
    filename: str,
    max_edge: int = DEFAULT_PROFILE_DERIVATIVE_EDGE,
):
    """Display-size derivative of a public profile image.

    Profile uploads are stored at full resolution; painting one into a 24-78px
    avatar makes the browser downscale in a single pass and stair-step visibly.
    This serves a pre-reduced copy at roughly the display size instead. The
    derivative is generated once and then read from disk.
    """
    edge = bucket_profile_derivative_edge(max_edge)
    try:
        body, mime_type = ensure_profile_image_derivative(
            family, filename, max_edge=edge
        )
    except ProfileDerivativeUnsupported as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Profile image not found") from exc

    # (family, filename, edge) fully determines the bytes and uploads are
    # immutable, so the derivative can be cached aggressively.
    return Response(
        content=body,
        media_type=mime_type,
        headers={
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/public/{token}")
async def access_public_asset(token: str):
    try:
        payload = verify_public_access_token(token)
        body, mime_type, _asset_kind = await read_canonical_asset_bytes(
            payload["canonical_url"],
            max_bytes=MAX_ASSET_DELIVERY_BYTES,
        )
    except PublicAccessTokenInvalidError as exc:
        raise HTTPException(status_code=exc.status_code, detail=_public_access_error_detail(exc)) from exc
    except AssetContractError as exc:
        raise HTTPException(status_code=exc.status_code, detail=_public_access_error_detail(exc)) from exc

    response = _asset_response(
        body=body,
        mime_type=mime_type,
        consumer=payload.get("consumer"),
        cache_control="public, max-age=3600",
    )
    content_disposition = _download_content_disposition(payload.get("filename"), body=body, mime_type=mime_type)
    if content_disposition:
        response.headers["Content-Disposition"] = content_disposition
    return response


@router.get("/access/{token}")
async def access_signed_asset(token: str):
    try:
        payload = verify_signed_access_token(token)
        body, mime_type, _asset_kind = await read_canonical_asset_bytes(
            payload["canonical_url"],
            max_bytes=MAX_ASSET_DELIVERY_BYTES,
        )
    except SignedAccessTokenExpiredError as exc:
        raise HTTPException(status_code=exc.status_code, detail=_signed_access_error_detail(exc)) from exc
    except SignedAccessTokenInvalidError as exc:
        raise HTTPException(status_code=exc.status_code, detail=_signed_access_error_detail(exc)) from exc
    except AssetContractError as exc:
        raise HTTPException(status_code=exc.status_code, detail=_signed_access_error_detail(exc)) from exc

    response = _asset_response(
        body=body,
        mime_type=mime_type,
        consumer=payload.get("consumer"),
        cache_control="private, no-store, max-age=0",
    )
    if payload.get("content_disposition"):
        response.headers["Content-Disposition"] = str(payload["content_disposition"])
    return response


__all__ = [
    "access_public_asset",
    "access_signed_asset",
    "get_profile_image_derivative",
    "router",
]

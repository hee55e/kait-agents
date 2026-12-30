"""xAI Imagine output projection and lightweight asset descriptors."""

from __future__ import annotations

from typing import Any

from kait_os_main.tools.handlers.common.image_provider_io import asset_url, dedupe_strings, public_asset_descriptor

from .auth import CONNECTOR_ID


def _extract_image_url(item: dict[str, Any]) -> str | None:
    for key in ("url", "image_url"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def extract_images(payload: Any) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    if not isinstance(payload, dict):
        return [], [], []
    raw_items = payload.get("data")
    if not isinstance(raw_items, list):
        raw_items = payload.get("images")
    if not isinstance(raw_items, list):
        raw_items = [payload] if any(key in payload for key in ("url", "image_url", "b64_json")) else []
    images = [item for item in raw_items if isinstance(item, dict)]
    urls = dedupe_strings([_extract_image_url(item) or "" for item in images])
    b64_items = dedupe_strings([str(item.get("b64_json") or "").strip() for item in images if item.get("b64_json")])
    return images, urls, b64_items


def remote_image_descriptor(image_url: str, *, filename: str = "xai-imagine-image.png") -> dict[str, Any]:
    return {
        "asset_kind": "image",
        "reference_kind": "remote_url",
        "mime_type": "image/png",
        "filename": filename,
        "canonical_url": image_url,
        "source_url": image_url,
        "registered_by": CONNECTOR_ID,
        "registration_mode": "descriptor_only",
    }


def remote_video_descriptor(video_url: str, *, filename: str = "xai-imagine-video.mp4") -> dict[str, Any]:
    return {
        "asset_kind": "video",
        "reference_kind": "remote_url",
        "mime_type": "video/mp4",
        "filename": filename,
        "canonical_url": video_url,
        "source_url": video_url,
        "registered_by": CONNECTOR_ID,
        "registration_mode": "descriptor_only",
    }


def image_success_data(
    *,
    response: dict[str, Any],
    request_payload: dict[str, Any],
    resolved_action: str,
    auth_mode: str,
    input_image_count: int,
    assets: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    images, image_urls, b64_items = extract_images(response)
    if not image_urls and not b64_items:
        return None
    public_assets = [public_asset_descriptor(asset) for asset in (assets or []) if isinstance(asset, dict)]
    if not public_assets and image_urls:
        public_assets = [public_asset_descriptor(remote_image_descriptor(url)) for url in image_urls]
    asset_urls = dedupe_strings([asset_url(asset) or "" for asset in public_assets if isinstance(asset, dict)])
    output_urls = asset_urls or image_urls or [f"data:image/png;base64,{item}" for item in b64_items]
    studio_segments = [{"type": "image_generation", "image_url": url} for url in output_urls]
    data: dict[str, Any] = {
        "provider": CONNECTOR_ID,
        "auth_mode": auth_mode,
        "model": response.get("model") or request_payload.get("model"),
        "resolved_action": resolved_action,
        "image_url": output_urls[0],
        "image_urls": output_urls,
        "images": images,
        "base64_image_count": len(b64_items),
        "input_image_count": input_image_count,
        "assets": public_assets,
        "studio_segments": studio_segments,
    }
    revised_prompts = [item.get("revised_prompt") for item in images if isinstance(item, dict) and item.get("revised_prompt")]
    if revised_prompts:
        data["revised_prompts"] = revised_prompts
    usage = response.get("usage") if isinstance(response, dict) else None
    if isinstance(usage, dict) and usage:
        data["usage"] = usage
    return data


def _video_request_mode(request_payload: dict[str, Any]) -> str:
    if request_payload.get("reference_images") or request_payload.get("reference_audios"):
        return "reference-to-video"
    if request_payload.get("image"):
        return "image-to-video"
    return "text-to-video"


def video_success_data(
    *,
    start_response: dict[str, Any],
    completed_response: dict[str, Any] | None,
    request_payload: dict[str, Any],
    request_id: str,
    video_url: str | None,
    auth_mode: str,
    asset: dict[str, Any] | None = None,
) -> dict[str, Any]:
    source_payload = completed_response or start_response
    resolved_asset = asset if isinstance(asset, dict) else (remote_video_descriptor(video_url) if video_url else None)
    if resolved_asset:
        video_url = asset_url(resolved_asset) or video_url
    studio_segments = []
    if video_url:
        studio_segments.append(
            {
                "type": "video_generation",
                "origin": CONNECTOR_ID,
                "mime_type": "video/mp4",
                "url": video_url,
                "video_url": video_url,
                "asset_id": resolved_asset.get("asset_id") if isinstance(resolved_asset, dict) else None,
                "filename": (resolved_asset.get("filename") if isinstance(resolved_asset, dict) else None) or "xai-imagine-video.mp4",
            }
        )
    data: dict[str, Any] = {
        "provider": CONNECTOR_ID,
        "auth_mode": auth_mode,
        "model": source_payload.get("model") or request_payload.get("model"),
        "prompt": request_payload.get("prompt"),
        "request_id": request_id,
        "status": source_payload.get("status") if isinstance(source_payload, dict) else None,
        "video_url": video_url,
        "assets": [public_asset_descriptor(resolved_asset)] if resolved_asset else [],
        "studio_segments": studio_segments,
        "duration_seconds": request_payload.get("duration"),
        "resolution": request_payload.get("resolution"),
        "aspect_ratio": request_payload.get("aspect_ratio"),
        "mode": _video_request_mode(request_payload),
        "reference_image_count": len(request_payload.get("reference_images") or []),
        "reference_audio_count": len(request_payload.get("reference_audios") or []),
    }
    if isinstance(completed_response, dict):
        data["poll_attempts"] = completed_response.get("_poll_attempts")
    return data


__all__ = [
    "extract_images",
    "image_success_data",
    "remote_image_descriptor",
    "remote_video_descriptor",
    "video_success_data",
]

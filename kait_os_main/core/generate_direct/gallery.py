from __future__ import annotations

import mimetypes
import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlparse

from kait_os_main.core.generate_direct.materialize import GenerateOutputMaterializeError


def _context_value(context: Mapping[str, Any] | None, *keys: str) -> Any:
    if not isinstance(context, Mapping):
        return None
    for key in keys:
        value = context.get(key)
        if value not in (None, ""):
            return value
    return None


def _scope_kwargs(context: Mapping[str, Any] | None) -> dict[str, str | None]:
    user = _context_value(context, "user", "current_user")
    user_id = _context_value(context, "user_id", "owner_user_id")
    if user_id in (None, "") and user is not None:
        user_id = getattr(user, "user_id", getattr(user, "id", None))
    ai_instance_id = _context_value(context, "ai_instance_id", "owner_ai_instance_id", "current_ai_instance_id")
    return {
        "user_id": str(user_id) if user_id not in (None, "") else None,
        "owner_ai_instance_id": str(ai_instance_id) if ai_instance_id not in (None, "") else None,
        "created_by_ai_instance_id": str(ai_instance_id) if ai_instance_id not in (None, "") else None,
        "session_id": str(_context_value(context, "session_id")) if _context_value(context, "session_id") not in (None, "") else None,
        "project_id": str(_context_value(context, "project_id")) if _context_value(context, "project_id") not in (None, "") else None,
        "source_execution_id": str(_context_value(context, "execution_id", "source_execution_id"))
        if _context_value(context, "execution_id", "source_execution_id") not in (None, "")
        else None,
        "asset_role": "generated_output",
    }


def _output_url(output: Mapping[str, Any]) -> str | None:
    for key in ("url", "image_url", "video_url", "file_url", "canonical_url"):
        value = output.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _mime_type(output: Mapping[str, Any], *, modality: str, url: str) -> str:
    for key in ("mimeType", "mime_type", "mime", "content_type"):
        value = output.get(key)
        if isinstance(value, str) and value.strip():
            return value.split(";", 1)[0].strip().lower()
    guessed = mimetypes.guess_type(urlparse(url).path)[0]
    if guessed:
        return guessed
    return "video/mp4" if modality == "VIDEO" else "image/png"


def _provider_outputs(
    outputs: object,
    *,
    fallback_url: str | None,
    fallback_modality: str,
) -> list[dict[str, Any]]:
    candidates = list(outputs) if isinstance(outputs, Sequence) and not isinstance(outputs, str | bytes) else []
    if not candidates and fallback_url:
        candidates = [{"url": fallback_url, "modality": fallback_modality}]
    normalized: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for raw in candidates:
        if not isinstance(raw, Mapping):
            continue
        item = dict(raw)
        url = _output_url(item)
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        modality = str(item.get("modality") or fallback_modality).strip().upper()
        if modality not in {"IMAGE", "VIDEO"}:
            modality = fallback_modality
        item["url"] = url
        item["modality"] = modality
        normalized.append(item)
    return normalized


def _canonical_asset(
    *,
    stored: Mapping[str, Any],
    source_url: str,
    modality: str,
    mime_type: str,
    provider_output_id: Any,
    prompt: str | None,
    model: str | None,
) -> dict[str, Any]:
    if modality == "VIDEO":
        asset_id = stored.get("video_id") or stored.get("asset_id") or stored.get("id")
        canonical_url = stored.get("url") or (f"/api/v1/video-search/assets/{asset_id}" if asset_id else None)
        kind_id_key = "video_id"
    else:
        asset_id = stored.get("image_id") or stored.get("asset_id") or stored.get("id")
        canonical_url = stored.get("url") or (f"/api/v1/image-search/assets/{asset_id}" if asset_id else None)
        kind_id_key = "image_id"
    if not asset_id or not isinstance(canonical_url, str) or not canonical_url.strip():
        raise RuntimeError("Gallery storage returned no canonical asset identity")
    asset = {
        "asset_kind": modality.lower(),
        "asset_id": str(asset_id),
        kind_id_key: str(asset_id),
        "url": canonical_url.strip(),
        "canonical_url": canonical_url.strip(),
        "source_url": source_url,
        "mime_type": mime_type,
        "source": "downloaded_image" if modality == "IMAGE" else "downloaded_video",
        "registered_by": "xbrush",
        "registration_mode": "image_storage_download" if modality == "IMAGE" else "video_storage_download",
    }
    if provider_output_id not in (None, ""):
        asset["provider_output_id"] = str(provider_output_id)
    if prompt:
        asset["prompt"] = prompt
    if model:
        asset["model"] = model
    return asset


def _canonical_output(asset: Mapping[str, Any], *, modality: str, provider_output: Mapping[str, Any]) -> dict[str, Any]:
    canonical_url = asset.get("canonical_url")
    output = {
        "id": str(provider_output.get("id") or asset.get("asset_id") or ""),
        "asset_id": asset.get("asset_id"),
        "kind": "runtime_asset_url",
        "value": canonical_url,
        "target_type": modality.lower(),
        "url": canonical_url,
        "canonical_url": canonical_url,
        "source_url": asset.get("source_url"),
        "mimeType": asset.get("mime_type"),
        "modality": modality,
    }
    folder_id = provider_output.get("folderId")
    if folder_id not in (None, ""):
        output["folderId"] = folder_id
    return output


def _studio_segment(asset: Mapping[str, Any], *, modality: str, index: int) -> dict[str, Any]:
    url = str(asset.get("canonical_url") or asset.get("url") or "")
    if modality == "VIDEO":
        return {
            "type": "video_generation",
            "origin": "xbrush",
            "mime_type": asset.get("mime_type") or "video/mp4",
            "url": url,
            "video_url": url,
            "asset_id": asset.get("asset_id"),
            "filename": f"xbrush-video-{index + 1}.mp4",
        }
    return {
        "type": "image_generation",
        "origin": "xbrush",
        "mime_type": asset.get("mime_type") or "image/png",
        "url": url,
        "image_url": url,
        "asset_id": asset.get("asset_id"),
        "filename": f"xbrush-image-{index + 1}.png",
    }


def _image_followup_affordance(outputs: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    sources: list[dict[str, Any]] = []
    for output in outputs:
        if str(output.get("modality") or "").strip().upper() != "IMAGE":
            continue
        value = output.get("value") or output.get("canonical_url") or output.get("url")
        if not isinstance(value, str) or not value.strip():
            continue
        source: dict[str, Any] = {
            "kind": "runtime_asset_url",
            "value": value.strip(),
            "role": "primary" if not sources else "reference",
            "target_type": "image",
        }
        asset_id = output.get("asset_id")
        if asset_id not in (None, ""):
            source["asset_id"] = str(asset_id)
        sources.append(source)
    if not sources:
        return None
    return {
        "sources": sources,
        "edit_transform": "IMAGE->IMAGE",
        "selection_semantics": "These generated assets are available follow-up sources, not automatic dependencies.",
        "suggested_generate_call": {
            "action": "run",
            "from": "IMAGE",
            "to": "IMAGE",
            "sources": [dict(source) for source in sources],
            "prompt": "<describe the requested image edit>",
        },
    }


def _aspect_ratio(value: object) -> tuple[str, int, int] | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    match = re.fullmatch(r"\s*([1-9]\d*)\s*:\s*([1-9]\d*)\s*", value)
    if match is None:
        return None
    width, height = (int(part) for part in match.groups())
    return f"{width}:{height}", width, height


async def _observe_image_aspect(
    storage: Any, *, asset_id: str, index: int, requested: tuple[str, int, int],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Inspect saved bytes, never provider claims or reference-image dimensions."""
    from kait_os_main.modules.image_manager.services.storage_image_ops import extract_image_info

    aspect, requested_width, requested_height = requested
    observation: dict[str, Any] = {"index": index, "size_source": "gallery_image_bytes"}
    try:
        info = extract_image_info(await storage.read_asset_bytes(asset_id))
        width, height = info["width"], info["height"]
        if not all(isinstance(value, int) and not isinstance(value, bool) and value > 0 for value in (width, height)):
            raise ValueError("Image dimensions unavailable")
    except Exception:
        return observation, {
            "code": "output_aspect_ratio_unverified",
            "message": f"Output {index + 1} was saved, but its dimensions could not be verified against requested aspect ratio {aspect}",
        }
    # Allow 1% relative deviation for integer-pixel/codec rounding.
    matches = abs(width * requested_height - height * requested_width) <= 0.01 * height * requested_width
    observation.update({"actual_size": f"{width}x{height}", "matches_requested_aspect_ratio": matches})
    if matches:
        return observation, None
    return observation, {
        "code": "output_aspect_ratio_mismatch",
        "message": f"Output {index + 1} observed dimensions {width}x{height} do not match requested aspect ratio {aspect}; upstream cause is unverified",
    }


async def persist_xbrush_gallery_outputs(
    *,
    outputs: object,
    fallback_url: str | None,
    output_modality: str,
    context: Mapping[str, Any] | None,
    prompt: str | None,
    model: str | None,
    task_id: str,
    requested_aspect_ratio: object = None,
) -> dict[str, Any]:
    """Persist XBRUSH terminal outputs to Gallery with partial-success preservation."""

    modality = str(output_modality or "IMAGE").strip().upper()
    if modality not in {"IMAGE", "VIDEO"}:
        raise GenerateOutputMaterializeError(
            "XBRUSH output modality is not Gallery-persistable",
            code="gallery_persistence_not_supported",
            detail={"task_id": task_id, "output_modality": modality},
        )
    provider_outputs = _provider_outputs(
        outputs,
        fallback_url=fallback_url,
        fallback_modality=modality,
    )
    if not provider_outputs:
        raise GenerateOutputMaterializeError(
            "XBRUSH completed without a Gallery-persistable output URL",
            code="provider_output_missing",
            detail={"task_id": task_id, "output_modality": modality},
        )
    provider_output_count = len(provider_outputs)
    materialized_provider_outputs = provider_outputs[:100]

    from kait_os_main.modules.image_manager.services.storage import StorageService as ImageStorageService
    from kait_os_main.modules.video_manager.services.storage import StorageService as VideoStorageService

    image_storage = ImageStorageService() if any(item["modality"] == "IMAGE" for item in materialized_provider_outputs) else None
    video_storage = VideoStorageService() if any(item["modality"] == "VIDEO" for item in materialized_provider_outputs) else None
    scope = _scope_kwargs(context)
    assets: list[dict[str, Any]] = []
    canonical_outputs: list[dict[str, Any]] = []
    studio_segments: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    requested_aspect = _aspect_ratio(requested_aspect_ratio)
    observations: list[dict[str, Any]] = []

    for index, provider_output in enumerate(materialized_provider_outputs):
        item_modality = str(provider_output["modality"])
        source_url = str(provider_output["url"])
        mime_type = _mime_type(provider_output, modality=item_modality, url=source_url)
        try:
            if item_modality == "VIDEO":
                stored = await video_storage.save_downloaded_video(  # type: ignore[union-attr]
                    video_url=source_url,
                    title=f"XBRUSH Video {index + 1}",
                    description=prompt or "XBRUSH generated video",
                    source="xbrush",
                    prompt=prompt,
                    model=model,
                    **scope,
                )
            else:
                stored = await image_storage.save_downloaded_image(  # type: ignore[union-attr]
                    image_url=source_url,
                    title=f"XBRUSH Image {index + 1}",
                    description=prompt or "XBRUSH generated/edited image",
                    source="xbrush",
                    prompt=prompt,
                    model=model,
                    **scope,
                )
            if not isinstance(stored, Mapping) or stored.get("success") is not True:
                raise RuntimeError("Gallery storage returned an unsuccessful response")
            asset = _canonical_asset(
                stored=stored,
                source_url=source_url,
                modality=item_modality,
                mime_type=mime_type,
                provider_output_id=provider_output.get("id"),
                prompt=prompt,
                model=model,
            )
        except Exception as exc:
            warnings.append(
                {
                    "code": "gallery_output_persistence_failed",
                    "message": f"XBRUSH output {index + 1} could not be saved to Gallery",
                    "output_index": index,
                    "source_url": source_url,
                    "error_type": type(exc).__name__,
                }
            )
            continue
        if item_modality == "IMAGE" and requested_aspect is not None:
            observation, warning = await _observe_image_aspect(
                image_storage, asset_id=asset["asset_id"], index=index, requested=requested_aspect,
            )
            observations.append(observation)
            if warning is not None:
                warnings.append(warning)
        assets.append(asset)
        canonical_outputs.append(_canonical_output(asset, modality=item_modality, provider_output=provider_output))
        studio_segments.append(_studio_segment(asset, modality=item_modality, index=index))

    if not assets:
        raise GenerateOutputMaterializeError(
            "No XBRUSH outputs could be saved to Gallery",
            code="gallery_persistence_failed",
            detail={
                "task_id": task_id,
                "provider_output_count": provider_output_count,
                "warnings": warnings,
            },
        )

    primary_asset = assets[0]
    primary_modality = str(canonical_outputs[0]["modality"])
    primary_url = str(primary_asset["canonical_url"])
    primary_output = {
        "modality": primary_modality,
        "video_url" if primary_modality == "VIDEO" else "image_url": primary_url,
        "asset_id": primary_asset["asset_id"],
        "canonical_url": primary_url,
    }
    payload: dict[str, Any] = {
        "primary_output": primary_output,
        "asset": primary_asset,
        "assets": assets,
        "outputs": canonical_outputs,
        "output_count": len(canonical_outputs),
        "provider_output_count": provider_output_count,
        "studio_segments": studio_segments,
        "warnings": warnings,
    }
    if observations and requested_aspect is not None:
        payload["output_size"] = {"requested_aspect_ratio": requested_aspect[0], "outputs": observations}
    if provider_output_count > len(materialized_provider_outputs):
        payload["total_output_count"] = provider_output_count
        payload["outputs_truncated"] = True
    if modality == "IMAGE":
        followup_affordance = _image_followup_affordance(canonical_outputs)
        if followup_affordance is not None:
            payload["followup_affordance"] = followup_affordance
    return payload


__all__ = ["persist_xbrush_gallery_outputs"]

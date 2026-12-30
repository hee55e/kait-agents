"""Materialize native and final-markdown images through provider-owned storage.

The stream owns dispatch, surfaced identity, dedupe, and final yield order.
Storage/cache/scope and provider normalization remain their existing owners.
Only the image event/result projection and alias isolation are owned here.
"""
from __future__ import annotations

import base64
import io
import logging
import re
from typing import Protocol, cast

from kait_os_main.utils.json_utils import clone_json_value


class ImageStorage(Protocol):
    async def _save_generated_image(self, b64_data: str, mime_type: str = "image/png") -> dict[str, object] | None: ...


class NativeImageProvider(ImageStorage, Protocol):
    def _get_attr_or_item(self, obj: object, key: str, default: object = None) -> object: ...
    def _build_image_generation_native_tool_event(self, item: object, *, phase: str) -> dict[str, object] | None: ...
    def _normalize_image_generation_result(self, raw_result: object) -> object: ...
    def _normalize_image_generation_images(self, raw_images: object) -> list[object]: ...


logger = logging.getLogger("kait_os_main.core.llm_direct.providers.openai.modules.invocation_parts.execution.responses_stream")
_IMAGE_MARKDOWN_DATA_URL_PATTERN = re.compile(r"!\[.*?\]\(data:(image/[^;]+);base64,([^)]+)\)")


async def _build_image_generation_completed_events(
    provider: NativeImageProvider,
    item: object,
) -> list[dict[str, object]]:
    native_tool_event = provider._build_image_generation_native_tool_event(item, phase="done")
    result = provider._normalize_image_generation_result(provider._get_attr_or_item(item, "result"))
    image_payload = result
    if image_payload is None:
        images = provider._normalize_image_generation_images(
            provider._get_attr_or_item(item, "generated_images") or provider._get_attr_or_item(item, "images")
        )
        image_payload = images[0] if images else None

    image_event, b64_data, mime_type = _extract_image_generation_payload(image_payload)
    if isinstance(image_event, dict) and isinstance(image_event.get("image"), dict):
        from kait_os_main.core.common.image_media_type import parse_base64_data_url
        declared_mime, encoded = parse_base64_data_url(image_event["image"].get("url"))
        if declared_mime == "image/gif" and encoded:
            b64_data, mime_type = encoded, declared_mime

    animation: dict[str, object] = {}
    if b64_data and mime_type == "image/gif":
        from PIL import Image
        with Image.open(io.BytesIO(base64.b64decode(cast(str, b64_data), validate=True))) as gif:
            if gif.format != "GIF":
                raise ValueError("Provider GIF payload is not a decoded GIF")
            animation = {"frame_count": gif.n_frames, "loop": gif.info.get("loop")}
            durations: list[int] = []
            for frame in range(gif.n_frames):
                gif.seek(frame)
                gif.load()  # Validate each actual frame; never synthesize one.
                durations.append(gif.info.get("duration", 0))
            animation["frame_durations_ms"] = durations

    if b64_data:
        # Preserve legacy malformed values unchanged; cast is not validation
        # or a claim that the storage owner declares arbitrary-object support.
        saved = await provider._save_generated_image(cast(str, b64_data), mime_type)
        if animation:
            saved_event = saved.get("event") if isinstance(saved, dict) else None
            saved_image = saved_event.get("image") if isinstance(saved_event, dict) else None
            saved_url = saved_image.get("url") if isinstance(saved_image, dict) else None
            if not isinstance(saved_url, str) or not saved_url.startswith("/api/v1/image-search/assets/"):
                raise RuntimeError("GIF persistence failed: a durable Gallery asset is required, not inline or temporary fallback")
        if saved:
            image_event = cast(dict[str, object], saved["event"])
        else:
            image_event = {
                "type": "image_generation",
                "image": {
                    "url": f"data:{mime_type};base64,{b64_data}",
                    "mime_type": mime_type,
                    "source": "openai_native_fallback",
                },
            }

    if animation and isinstance(image_event, dict) and isinstance(image_event.get("image"), dict):
        image_event["image"].update(animation)

    if native_tool_event and isinstance(native_tool_event.get("data"), dict):
        native_data = cast(dict[str, object], native_tool_event["data"])
        image_data = image_event.get("image") if isinstance(image_event, dict) else None
        if isinstance(image_data, dict) and image_data:
            # Persist the post-save image reference as the native tool result. The
            # canonical transcript must point at the durable gallery/static URL,
            # not the raw transient Responses payload that produced it.
            native_data["result"] = cast(dict[str, object], clone_json_value(image_data))
            native_data["image"] = cast(dict[str, object], clone_json_value(image_data))
            native_data["images"] = [cast(dict[str, object], clone_json_value(image_data))]
            native_data["image_count"] = 1
            if isinstance(item, dict):
                # Mutate only the primary result so final-response content uses the durable URL
                # without duplicating the same image through both result and images fields.
                item["result"] = cast(dict[str, object], clone_json_value(image_data))

    events: list[dict[str, object]] = []
    if native_tool_event:
        events.append(native_tool_event)
    if image_event:
        events.append(image_event)
    return events


def _extract_image_generation_payload(
    result: object,
) -> tuple[dict[str, object] | None, object, str]:
    image_event: dict[str, object] | None = None
    b64_data: object = None
    mime_type = "image/png"

    if isinstance(result, str):
        normalized_result = result.strip()
        if normalized_result.startswith(("http://", "https://", "data:image/")):
            mime_type = "image/png"
            if normalized_result.startswith("data:image/"):
                mime_type = normalized_result.split(";", 1)[0].split(":", 1)[-1] or "image/png"
            image_event = {
                "type": "image_generation",
                "image": {
                    "url": normalized_result,
                    "mime_type": mime_type,
                    "source": "openai_native",
                },
            }
        elif normalized_result:
            mime_type = (
                "image/gif" if normalized_result.startswith(("R0lGODdh", "R0lGODlh")) else
                "image/jpeg"
                if normalized_result.startswith("/9j/")
                else "image/webp" if normalized_result.startswith("UklGR") else "image/png"
            )
            b64_data = normalized_result
    elif isinstance(result, dict):
        image_url = result.get("url")
        if not image_url:
            image_url_payload = result.get("image_url")
            if isinstance(image_url_payload, dict):
                image_url = image_url_payload.get("url")
            elif isinstance(image_url_payload, str):
                image_url = image_url_payload
        b64_data = result.get("b64_json") or result.get("data") or result.get("image")
        if image_url:
            resolved_mime_type = "image/png"
            if isinstance(image_url, str) and image_url.startswith("data:image/"):
                resolved_mime_type = image_url.split(";", 1)[0].split(":", 1)[-1] or "image/png"
            image_event = {
                "type": "image_generation",
                "image": {
                    "url": image_url,
                    "mime_type": resolved_mime_type,
                    "source": "openai_native",
                },
            }
        elif b64_data:
            if isinstance(b64_data, str) and b64_data.startswith("data:image/"):
                image_event = {
                    "type": "image_generation",
                    "image": {
                        "url": b64_data,
                        "mime_type": b64_data.split(";", 1)[0].split(":", 1)[-1],
                        "source": "openai_native",
                    },
                }
                b64_data = None
            else:
                mime_type = (
                    "image/gif" if str(b64_data).startswith(("R0lGODdh", "R0lGODlh")) else
                    "image/jpeg"
                    if str(b64_data).startswith("/9j/")
                    else "image/webp" if str(b64_data).startswith("UklGR") else "image/png"
                )

    return image_event, b64_data, mime_type


async def _replace_data_url_images(
    provider: ImageStorage,
    content: str | list[dict[str, object]],
) -> tuple[str | list[dict[str, object]], list[dict[str, object]]]:
    if isinstance(content, str):
        return await _replace_data_url_images_in_text(provider, content)

    if not isinstance(content, list):
        return content, []

    updated_parts = cast(list[dict[str, object]], clone_json_value(content))
    image_events: list[dict[str, object]] = []

    for part in updated_parts:
        if not isinstance(part, dict) or part.get("type") != "text":
            continue
        text = part.get("text")
        if not isinstance(text, str) or not text:
            continue
        updated_text, part_image_events = await _replace_data_url_images_in_text(provider, text)
        part["text"] = updated_text
        image_events.extend(part_image_events)

    return updated_parts, image_events


async def _replace_data_url_images_in_text(
    provider: ImageStorage,
    content: str,
) -> tuple[str, list[dict[str, object]]]:
    updated_content = content
    image_events: list[dict[str, object]] = []

    while True:
        match = _IMAGE_MARKDOWN_DATA_URL_PATTERN.search(updated_content)
        if not match:
            break

        mime_type = match.group(1)
        b64_data = match.group(2)
        saved = await provider._save_generated_image(b64_data, mime_type)
        if not saved:
            break

        updated_content = (
            updated_content[: match.start()] + cast(str, saved["markdown"]) + updated_content[match.end() :]
        )
        image_event = saved.get("event")
        if isinstance(image_event, dict):
            image_events.append(image_event)
        logger.info("[OpenAI Stream] ✅ Saved final response image to file")

    return updated_content, image_events

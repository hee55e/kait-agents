from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

logger = logging.getLogger(__name__)
_IMAGE_URL_KEY_PATTERN = re.compile(r"^url(?:_\d+)?$", re.IGNORECASE)


def transform_download_url(url: str, tool_metadata: dict[str, Any] | None) -> str:
    """
    UTCP metadata의 download_auth.url_transform 설정을 기반으로 URL 변환.
    """
    if not tool_metadata:
        return url

    download_auth = tool_metadata.get("download_auth")
    if not download_auth:
        return url

    url_transform = download_auth.get("url_transform")
    if not url_transform:
        return url

    remove_patterns = url_transform.get("remove_patterns", [])
    for pattern in remove_patterns:
        if pattern in url:
            url = url.replace(pattern, "")
            logger.debug("[ToolHandler] Removed pattern '%s' from URL", pattern)

    base_url_prefix = url_transform.get("base_url_prefix")
    if base_url_prefix and not url.startswith("http"):
        url = f"{base_url_prefix.rstrip('/')}/{url.lstrip('/')}"
        logger.debug("[ToolHandler] Added base_url_prefix to URL")

    add_query_params = url_transform.get("add_query_params", {})
    if add_query_params:
        from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

        parsed = urlparse(url)
        existing_params = parse_qs(parsed.query)
        for key, value in add_query_params.items():
            if key not in existing_params:
                existing_params[key] = [value]
        new_query = urlencode({k: v[0] for k, v in existing_params.items()})
        url = urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, parsed.fragment))
        logger.debug("[ToolHandler] Added query params: %s", add_query_params)

    return url




def _build_media_asset_scope_kwargs(user_id: str | None) -> dict[str, Any]:
    """Build best-effort asset metadata v2 scope from the current tool execution context."""
    try:
        from kait_os_main.tools.tool_context import get_tool_execution_context

        context = get_tool_execution_context() or {}
    except Exception:
        context = {}
    if not isinstance(context, dict):
        context = {}

    owner_user_id = str(user_id or context.get("user_id") or "").strip() or None
    ai_instance_id = str(context.get("ai_instance_id") or "").strip() or None
    session_id = str(context.get("session_id") or "").strip() or None
    execution_id = str(context.get("execution_id") or "").strip() or None

    return {
        "user_id": owner_user_id,
        "owner_ai_instance_id": ai_instance_id,
        "created_by_ai_instance_id": ai_instance_id,
        "session_id": session_id,
        "source_execution_id": execution_id,
    }

def build_download_headers(tool_metadata: dict[str, Any] | None) -> dict[str, str] | None:
    """
    UTCP metadata의 download_auth 설정을 기반으로 다운로드 헤더 구성.
    """
    if not tool_metadata:
        return None

    download_auth = tool_metadata.get("download_auth")
    if not download_auth:
        return None

    header_name = download_auth.get("header_name")
    env_key = download_auth.get("env_key")
    if not header_name or not env_key:
        logger.debug("[ToolHandler] download_auth missing header_name or env_key")
        return None

    env_value = os.environ.get(env_key)
    if not env_value:
        logger.warning("[ToolHandler] Environment variable '%s' not found for download_auth", env_key)
        return None

    logger.debug("[ToolHandler] Built download header: %s=***", header_name)
    return {header_name: env_value}


async def process_image_output(
    result: Any,
    tool_name: str,
    tool_call_id: str,
    user_id: str | None = None,
) -> tuple[Any, list[dict[str, Any]]]:
    """
    output_type=image 도구의 결과를 처리합니다.
    """
    from kait_os_main.modules.image_manager.services.storage import StorageService

    storage = StorageService()
    result_dict = _normalize_result_dict(result)
    image_urls = _extract_image_urls(result_dict)
    base64_images = _extract_base64_images(result_dict)

    if not image_urls and not base64_images:
        image_urls = _extract_image_urls_from_text(result_dict)

    saved_images = await _save_base64_images(
        storage=storage,
        base64_images=base64_images,
        tool_name=tool_name,
        tool_call_id=tool_call_id,
        user_id=user_id,
    )

    if not saved_images and not image_urls:
        logger.warning("[ToolHandler] No images found in result for %s", tool_name)
        return _raw_result_text(result_dict, result), []

    saved_images.extend(
        await _save_image_urls(
            storage=storage,
            image_urls=image_urls,
            tool_name=tool_name,
            tool_call_id=tool_call_id,
            user_id=user_id,
        )
    )

    if not saved_images:
        return "Image generation failed.", []

    return _build_image_ai_result(saved_images), saved_images


def _normalize_result_dict(result: Any) -> dict[str, Any]:
    if isinstance(result, str):
        try:
            parsed = json.loads(result)
            if isinstance(parsed, dict):
                return parsed
            return {"raw_value": parsed}
        except json.JSONDecodeError:
            return {"raw_text": result}
    if isinstance(result, dict):
        return result
    return {"raw_value": result}


def _extract_base64_images(result_dict: dict[str, Any]) -> list[dict[str, str]]:
    base64_images: list[dict[str, str]] = []

    candidates = result_dict.get("candidates")
    if isinstance(candidates, list):
        for candidate in candidates:
            content = candidate.get("content", {}) if isinstance(candidate, dict) else {}
            parts = content.get("parts", []) if isinstance(content, dict) else []
            for part in parts:
                if not isinstance(part, dict):
                    continue
                inline_data = part.get("inlineData") or part.get("inline_data")
                if not isinstance(inline_data, dict):
                    continue
                base64_data = inline_data.get("data")
                mime_type = inline_data.get("mimeType") or inline_data.get("mime_type", "image/png")
                if base64_data:
                    base64_images.append({"base64": base64_data, "mime_type": mime_type, "prompt": ""})

    images = result_dict.get("images")

    data = result_dict.get("data")
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            b64_json = item.get("b64_json")
            if isinstance(b64_json, str) and b64_json.strip():
                base64_images.append(
                    {
                        "base64": b64_json.strip(),
                        "mime_type": str(item.get("mime_type") or "image/png"),
                        "prompt": str(item.get("revised_prompt") or item.get("prompt") or ""),
                    }
                )
    if isinstance(images, list):
        for item in images:
            if not isinstance(item, dict):
                continue
            if "base64" in item:
                base64_images.append(
                    {
                        "base64": item["base64"],
                        "mime_type": item.get("mime_type", "image/png"),
                        "prompt": item.get("prompt", ""),
                    }
                )

    downloaded_data = result_dict.get("downloaded_data")
    if isinstance(downloaded_data, str) and downloaded_data.strip():
        mime_type = str(result_dict.get("downloaded_mime_type") or "image/png").strip() or "image/png"
        if mime_type.startswith("image/"):
            base64_images.append(
                {
                    "base64": downloaded_data.strip(),
                    "mime_type": mime_type,
                    "prompt": str(result_dict.get("prompt") or ""),
                }
            )

    return base64_images


def _extract_image_urls(result_dict: dict[str, Any]) -> list[dict[str, str]]:
    image_urls: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    def _append_image_url(url: Any, prompt: Any = "") -> None:
        if not isinstance(url, str) or not url.strip():
            return
        normalized_url = url.strip()
        if normalized_url in seen_urls:
            return
        seen_urls.add(normalized_url)
        image_urls.append({"url": normalized_url, "prompt": str(prompt or "")})

    def _append_image_entries(items: Any) -> None:
        if not isinstance(items, list):
            return
        for item in items:
            if not isinstance(item, dict):
                continue
            prompt = item.get("revised_prompt", item.get("prompt", ""))
            _append_image_url(item.get("url"), prompt)
            for key, value in item.items():
                if key == "url":
                    continue
                if _IMAGE_URL_KEY_PATTERN.match(str(key)):
                    _append_image_url(value, prompt)

    def _walk(value: Any) -> None:
        if isinstance(value, dict):
            _append_image_entries(value.get("images"))
            _append_image_entries(value.get("series_images"))
            for child in value.values():
                _walk(child)
            return
        if isinstance(value, list):
            for child in value:
                _walk(child)

    _append_image_entries(result_dict.get("images"))

    data = result_dict.get("data")
    if not image_urls and isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and "url" in item:
                _append_image_url(item["url"], item.get("revised_prompt", ""))

    if not image_urls and "url" in result_dict:
        _append_image_url(result_dict["url"], result_dict.get("prompt", ""))

    if not image_urls:
        _walk(result_dict)

    return image_urls


def _collect_searchable_text_fragments(value: Any, *, _depth: int = 0, _out: list[str] | None = None) -> list[str]:
    if _out is None:
        _out = []

    if value is None or _depth > 6 or len(_out) >= 256:
        return _out

    if isinstance(value, str):
        text = value.strip()
        if text:
            _out.append(text)
        return _out

    if isinstance(value, (bytes, bytearray, memoryview)):
        text = bytes(value).decode("utf-8", errors="replace").strip()
        if text:
            _out.append(text)
        return _out

    if isinstance(value, (int, float, bool)):
        _out.append(json.dumps(value, ensure_ascii=False))
        return _out

    if isinstance(value, list):
        for item in value:
            _collect_searchable_text_fragments(item, _depth=_depth + 1, _out=_out)
            if len(_out) >= 256:
                break
        return _out

    if isinstance(value, dict):
        prioritized_keys = ("raw_text", "text", "message", "error", "url", "result", "prompt", "content")
        for key in prioritized_keys:
            if key in value:
                _collect_searchable_text_fragments(value.get(key), _depth=_depth + 1, _out=_out)
                if len(_out) >= 256:
                    return _out
        for key, item in value.items():
            if key in prioritized_keys:
                continue
            _collect_searchable_text_fragments(item, _depth=_depth + 1, _out=_out)
            if len(_out) >= 256:
                break
    return _out


def _extract_image_urls_from_text(result_dict: dict[str, Any]) -> list[dict[str, str]]:
    raw_text = "\n".join(_collect_searchable_text_fragments(result_dict))
    if not raw_text:
        return []
    image_urls: list[dict[str, str]] = []

    md_pattern = r"!\[([^\]]*)\]\(([^)]+)\)"
    for match in re.finditer(md_pattern, raw_text):
        image_urls.append({"url": match.group(2), "prompt": match.group(1)})

    if image_urls:
        return image_urls

    url_pattern = r"https?://[^\s\"\'\\)]+\.(?:jpg|jpeg|png|gif|webp)(?:\?[^\s\"\'\\)]*)?"
    for match in re.finditer(url_pattern, raw_text, re.IGNORECASE):
        image_urls.append({"url": match.group(0), "prompt": ""})
    return image_urls


async def _save_base64_images(
    *,
    storage: Any,
    base64_images: list[dict[str, str]],
    tool_name: str,
    tool_call_id: str,
    user_id: str | None,
) -> list[dict[str, Any]]:
    saved_images: list[dict[str, Any]] = []

    for index, image_info in enumerate(base64_images, start=1):
        try:
            save_result = await storage.save_base64_image(
                b64_data=image_info["base64"],
                source=tool_name,
                title=f"{tool_name}_{tool_call_id}_{index}",
                description=image_info.get("prompt", ""),
                mime_type=image_info.get("mime_type", "image/png"),
                **_build_media_asset_scope_kwargs(user_id),
            )
            if not save_result.get("success"):
                logger.warning("[ToolHandler] Failed to save base64 image %s: %s", index, save_result)
                continue

            saved_images.append(
                {
                    "image_id": save_result["image_id"],
                    "local_path": save_result.get("local_path", ""),
                    "original_url": "",
                    "prompt": image_info.get("prompt", ""),
                    "index": index,
                }
            )
        except Exception as exc:
            logger.error("[ToolHandler] Error saving base64 image %s: %s", index, exc)

    return saved_images


async def _save_image_urls(
    *,
    storage: Any,
    image_urls: list[dict[str, str]],
    tool_name: str,
    tool_call_id: str,
    user_id: str | None,
) -> list[dict[str, Any]]:
    saved_images: list[dict[str, Any]] = []

    for index, image_info in enumerate(image_urls, start=1):
        try:
            save_result = await storage.save_downloaded_image(
                image_url=image_info["url"],
                title=f"{tool_name}_{tool_call_id}_{index}",
                description=image_info.get("prompt", ""),
                source=tool_name,
                **_build_media_asset_scope_kwargs(user_id),
            )
            if not save_result.get("success"):
                logger.warning("[ToolHandler] Failed to save image %s: %s", index, save_result)
                continue

            saved_images.append(
                {
                    "image_id": save_result["image_id"],
                    "local_path": save_result.get("local_path", ""),
                    "original_url": image_info["url"],
                    "prompt": image_info.get("prompt", ""),
                    "index": index,
                }
            )
        except Exception as exc:
            logger.error("[ToolHandler] Error saving image %s: %s", index, exc)

    return saved_images


def _build_image_ai_result(saved_images: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "success": True,
        "message": "Image generation completed",
        "images": [
            {
                "image_id": image.get("image_id"),
                "asset_url": f"/api/v1/image-search/assets/{image['image_id']}",
                "original_url": image.get("original_url", ""),
                "prompt": image.get("prompt", ""),
                "index": image.get("index"),
            }
            for image in saved_images
        ],
    }


def _raw_result_text(result_dict: dict[str, Any], raw_result: Any) -> Any:
    if isinstance(raw_result, dict):
        return raw_result
    if isinstance(raw_result, (str, list)):
        return raw_result
    if isinstance(raw_result, (int, float, bool)) or raw_result is None:
        return raw_result
    if isinstance(raw_result, (bytes, bytearray, memoryview)):
        return bytes(raw_result).decode("utf-8", errors="replace")
    if isinstance(result_dict, dict):
        return result_dict
    return {"unsupported_payload_type": type(raw_result).__name__}


async def process_video_output(
    result: Any,
    tool_name: str,
    tool_call_id: str,
    tool_metadata: dict[str, Any] | None = None,
    user_id: str | None = None,
) -> tuple[Any, list[dict[str, Any]]]:
    """
    output_type=video 도구의 결과를 처리합니다.
    """
    from kait_os_main.modules.video_manager.services.storage import StorageService

    storage = StorageService()
    result_dict = _normalize_result_dict(result)

    base64_result = await _save_base64_video_if_present(
        storage=storage,
        result_dict=result_dict,
        tool_name=tool_name,
        tool_call_id=tool_call_id,
        user_id=user_id,
    )
    if base64_result is not None:
        return base64_result

    video_urls = _extract_video_urls(result_dict)
    if not video_urls:
        logger.warning("[ToolHandler] No video URLs found in result for %s", tool_name)
        return _raw_result_text(result_dict, result), []

    saved_videos = await _save_video_urls(
        storage=storage,
        video_urls=video_urls,
        tool_name=tool_name,
        tool_call_id=tool_call_id,
        tool_metadata=tool_metadata,
        user_id=user_id,
    )
    if not saved_videos:
        return "Video generation failed.", []

    return _build_video_ai_result(saved_videos), saved_videos


async def process_audio_output(
    result: Any,
    tool_name: str,
    tool_call_id: str,
    tool_metadata: dict[str, Any] | None = None,
    user_id: str | None = None,
) -> tuple[Any, list[dict[str, Any]]]:
    """
    output_type=audio 도구의 결과를 처리합니다.
    """
    from kait_os_main.modules.audio_manager.services.storage import StorageService

    storage = StorageService()
    result_dict = _normalize_result_dict(result)

    base64_result = await _save_base64_audio_if_present(
        storage=storage,
        result_dict=result_dict,
        tool_name=tool_name,
        tool_call_id=tool_call_id,
        user_id=user_id,
    )
    if base64_result is not None:
        return base64_result

    audio_urls = _extract_audio_urls(result_dict)
    if not audio_urls:
        logger.warning("[ToolHandler] No audio URLs found in result for %s", tool_name)
        return _raw_result_text(result_dict, result), []

    saved_audios = await _save_audio_urls(
        storage=storage,
        audio_urls=audio_urls,
        tool_name=tool_name,
        tool_call_id=tool_call_id,
        tool_metadata=tool_metadata,
        user_id=user_id,
    )
    if not saved_audios:
        return "Audio generation failed.", []

    return _build_audio_ai_result(saved_audios), saved_audios


async def _save_base64_video_if_present(
    *,
    storage: Any,
    result_dict: dict[str, Any],
    tool_name: str,
    tool_call_id: str,
    user_id: str | None,
) -> tuple[Any, list[dict[str, Any]]] | None:
    downloaded_data = result_dict.get("downloaded_data")
    if not downloaded_data:
        return None

    logger.info("[ToolHandler] Found downloaded_data (base64), saving directly...")
    try:
        import base64

        video_bytes = base64.b64decode(downloaded_data)
        save_result = await storage.save_video_bytes(
            video_bytes=video_bytes,
            source=tool_name,
            title=f"{tool_name}_{tool_call_id}_1",
            description="Generated video (downloaded via LRO)",
            prompt=result_dict.get("prompt", ""),
            **_build_media_asset_scope_kwargs(user_id),
        )
        if not save_result.get("success"):
            logger.warning("[ToolHandler] Failed to save base64 video: %s", save_result)
            return None

        saved_videos = [
            {
                "video_id": save_result["video_id"],
                "local_path": save_result.get("local_path", ""),
                "original_url": result_dict.get("result", ""),
                "prompt": result_dict.get("prompt", ""),
                "index": 1,
            }
        ]
        return {
            "success": True,
            "message": "Video generated and saved successfully",
            "video_id": save_result["video_id"],
        }, saved_videos
    except Exception as exc:
        logger.error("[ToolHandler] Error decoding/saving base64 video: %s", exc)
        return None


def _extract_video_urls(result_dict: dict[str, Any]) -> list[dict[str, str]]:
    video_urls: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    def _append_video_url(url: Any, prompt: Any = "") -> None:
        if not isinstance(url, str):
            return
        normalized_url = url.strip()
        if not normalized_url or normalized_url in seen_urls:
            return
        seen_urls.add(normalized_url)
        video_urls.append({"url": normalized_url, "prompt": str(prompt or "")})

    def _append_video_entries(items: Any) -> None:
        if not isinstance(items, list):
            return
        for item in items:
            if not isinstance(item, dict):
                continue
            prompt = item.get("revised_prompt", item.get("prompt", ""))
            _append_video_url(item.get("url"), prompt)
            for key, value in item.items():
                if key == "url":
                    continue
                if _IMAGE_URL_KEY_PATTERN.match(str(key)):
                    _append_video_url(value, prompt)

    def _walk(value: Any) -> None:
        if isinstance(value, dict):
            _append_video_entries(value.get("videos"))
            for child in value.values():
                _walk(child)
            return
        if isinstance(value, list):
            for child in value:
                _walk(child)

    if result_dict.get("success") and "result" in result_dict:
        _append_video_url(result_dict["result"], result_dict.get("prompt", ""))
        return video_urls

    response = result_dict.get("response")
    if isinstance(response, dict):
        gen_response = response.get("generateVideoResponse", {})
        samples = gen_response.get("generatedSamples", []) if isinstance(gen_response, dict) else []
        for sample in samples:
            if not isinstance(sample, dict):
                continue
            video = sample.get("video", {})
            if isinstance(video, dict) and "uri" in video:
                _append_video_url(video["uri"], "")
        if video_urls:
            return video_urls

    _append_video_entries(result_dict.get("videos"))

    if "video_url" in result_dict:
        _append_video_url(result_dict["video_url"], result_dict.get("prompt", ""))
        return video_urls
    if "url" in result_dict:
        _append_video_url(result_dict["url"], result_dict.get("prompt", ""))
        return video_urls

    if not video_urls:
        # Support async provider payloads such as data.task_result.videos[].url.
        _walk(result_dict)
        if video_urls:
            return video_urls

    raw_text = "\n".join(_collect_searchable_text_fragments(result_dict))
    if not raw_text:
        return video_urls
    url_pattern = r"https?://[^\s\"\'\)]+\.(?:mp4|webm|mov|avi|mkv)(?:\?[^\s\"\'\)]*)?"
    for match in re.finditer(url_pattern, raw_text, re.IGNORECASE):
        _append_video_url(match.group(0), "")

    return video_urls


async def _save_video_urls(
    *,
    storage: Any,
    video_urls: list[dict[str, str]],
    tool_name: str,
    tool_call_id: str,
    tool_metadata: dict[str, Any] | None,
    user_id: str | None,
) -> list[dict[str, Any]]:
    saved_videos: list[dict[str, Any]] = []

    for index, video_info in enumerate(video_urls, start=1):
        try:
            original_url = video_info["url"]
            video_url = transform_download_url(original_url, tool_metadata)
            download_headers = build_download_headers(tool_metadata)

            save_result = await storage.save_downloaded_video(
                video_url=video_url,
                title=f"{tool_name}_{tool_call_id}_{index}",
                description=video_info.get("prompt", ""),
                source=tool_name,
                headers=download_headers,
                **_build_media_asset_scope_kwargs(user_id),
            )
            if not save_result.get("success"):
                logger.warning("[ToolHandler] Failed to save video %s: %s", index, save_result)
                continue

            saved_videos.append(
                {
                    "video_id": save_result["video_id"],
                    "local_path": save_result.get("local_path", ""),
                    "original_url": original_url,
                    "prompt": video_info.get("prompt", ""),
                    "index": index,
                }
            )
        except Exception as exc:
            logger.error("[ToolHandler] Error saving video %s: %s", index, exc)

    return saved_videos


def _build_video_ai_result(saved_videos: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "success": True,
        "message": "Video generation completed",
        "videos": [
            {
                "video_id": video.get("video_id"),
                "asset_url": f"/api/v1/video-search/assets/{video['video_id']}",
                "original_url": video.get("original_url", ""),
                "prompt": video.get("prompt", ""),
                "index": video.get("index"),
            }
            for video in saved_videos
        ],
    }


async def _save_base64_audio_if_present(
    *,
    storage: Any,
    result_dict: dict[str, Any],
    tool_name: str,
    tool_call_id: str,
    user_id: str | None,
) -> tuple[Any, list[dict[str, Any]]] | None:
    downloaded_data = result_dict.get("downloaded_data")
    if not isinstance(downloaded_data, str) or not downloaded_data.strip():
        return None

    mime_type = str(result_dict.get("downloaded_mime_type") or "").strip().lower()
    if mime_type and not mime_type.startswith("audio/"):
        return None

    logger.info("[ToolHandler] Found downloaded audio payload, saving directly...")
    try:
        save_result = await storage.save_base64_audio(
            b64_data=downloaded_data.strip(),
            source=tool_name,
            title=f"{tool_name}_{tool_call_id}_1",
            description="Generated audio (downloaded via LRO)",
            prompt=result_dict.get("prompt", ""),
            mime_type=mime_type or "audio/mpeg",
            **_build_media_asset_scope_kwargs(user_id),
        )
        if not save_result.get("success"):
            logger.warning("[ToolHandler] Failed to save base64 audio: %s", save_result)
            return None

        saved_audios = [
            {
                "audio_id": save_result["audio_id"],
                "local_path": save_result.get("local_path", ""),
                "original_url": result_dict.get("result", ""),
                "prompt": result_dict.get("prompt", ""),
                "index": 1,
                "mime_type": mime_type or "audio/mpeg",
            }
        ]
        return _build_audio_ai_result(saved_audios), saved_audios
    except Exception as exc:
        logger.error("[ToolHandler] Error decoding/saving base64 audio: %s", exc)
        return None


def _extract_audio_urls(result_dict: dict[str, Any]) -> list[dict[str, str]]:
    audio_urls: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    def _append_audio_url(url: Any, prompt: Any = "", mime_type: str | None = None) -> None:
        if not isinstance(url, str):
            return
        normalized_url = url.strip()
        if not normalized_url or normalized_url in seen_urls:
            return
        seen_urls.add(normalized_url)
        entry: dict[str, str] = {
            "url": normalized_url,
            "prompt": str(prompt or ""),
        }
        if mime_type:
            entry["mime_type"] = mime_type
        audio_urls.append(entry)

    def _append_audio_entries(items: Any) -> None:
        if not isinstance(items, list):
            return
        for item in items:
            if not isinstance(item, dict):
                continue
            prompt = item.get("revised_prompt", item.get("prompt", ""))
            if isinstance(item.get("url_mp3"), str) and item["url_mp3"].strip():
                _append_audio_url(item["url_mp3"], prompt, "audio/mpeg")
                continue
            if isinstance(item.get("url_wav"), str) and item["url_wav"].strip():
                _append_audio_url(item["url_wav"], prompt, "audio/wav")
                continue
            _append_audio_url(item.get("audio_url"), prompt, item.get("mime_type"))
            _append_audio_url(item.get("url"), prompt, item.get("mime_type"))

    def _walk(value: Any) -> None:
        if isinstance(value, dict):
            _append_audio_entries(value.get("audios"))
            for child in value.values():
                _walk(child)
            return
        if isinstance(value, list):
            for child in value:
                _walk(child)

    _append_audio_entries(result_dict.get("audios"))

    if "audio_url" in result_dict:
        _append_audio_url(result_dict["audio_url"], result_dict.get("prompt", ""), result_dict.get("mime_type"))
        return audio_urls
    if "url_mp3" in result_dict:
        _append_audio_url(result_dict["url_mp3"], result_dict.get("prompt", ""), "audio/mpeg")
        return audio_urls
    if "url_wav" in result_dict:
        _append_audio_url(result_dict["url_wav"], result_dict.get("prompt", ""), "audio/wav")
        return audio_urls
    if "url" in result_dict:
        candidate_url = str(result_dict["url"]).strip()
        if re.search(r"\.(?:mp3|wav|m4a|aac|ogg|flac)(?:\?.*)?$", candidate_url, re.IGNORECASE):
            _append_audio_url(candidate_url, result_dict.get("prompt", ""), result_dict.get("mime_type"))
            return audio_urls

    if not audio_urls:
        _walk(result_dict)
        if audio_urls:
            return audio_urls

    raw_text = "\n".join(_collect_searchable_text_fragments(result_dict))
    if not raw_text:
        return audio_urls
    url_pattern = r"https?://[^\s\"\'\)]+\.(?:mp3|wav|m4a|aac|ogg|flac)(?:\?[^\s\"\'\)]*)?"
    for match in re.finditer(url_pattern, raw_text, re.IGNORECASE):
        matched_url = match.group(0)
        mime_type = "audio/mpeg" if matched_url.lower().endswith(".mp3") else None
        _append_audio_url(matched_url, "", mime_type)

    return audio_urls


async def _save_audio_urls(
    *,
    storage: Any,
    audio_urls: list[dict[str, str]],
    tool_name: str,
    tool_call_id: str,
    tool_metadata: dict[str, Any] | None,
    user_id: str | None,
) -> list[dict[str, Any]]:
    saved_audios: list[dict[str, Any]] = []

    for index, audio_info in enumerate(audio_urls, start=1):
        try:
            original_url = audio_info["url"]
            audio_url = transform_download_url(original_url, tool_metadata)
            download_headers = build_download_headers(tool_metadata)

            save_result = await storage.save_downloaded_audio(
                audio_url=audio_url,
                title=f"{tool_name}_{tool_call_id}_{index}",
                description=audio_info.get("prompt", ""),
                source=tool_name,
                mime_type=audio_info.get("mime_type"),
                headers=download_headers,
                **_build_media_asset_scope_kwargs(user_id),
            )
            if not save_result.get("success"):
                logger.warning("[ToolHandler] Failed to save audio %s: %s", index, save_result)
                continue

            saved_audios.append(
                {
                    "audio_id": save_result["audio_id"],
                    "local_path": save_result.get("local_path", ""),
                    "original_url": original_url,
                    "prompt": audio_info.get("prompt", ""),
                    "index": index,
                    "mime_type": audio_info.get("mime_type", ""),
                }
            )
        except Exception as exc:
            logger.error("[ToolHandler] Error saving audio %s: %s", index, exc)

    return saved_audios


def _build_audio_ai_result(saved_audios: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "success": True,
        "message": "Audio generation completed",
        "audios": [
            {
                "audio_id": audio.get("audio_id"),
                "asset_url": f"/api/v1/audio-search/assets/{audio['audio_id']}",
                "original_url": audio.get("original_url", ""),
                "prompt": audio.get("prompt", ""),
                "index": audio.get("index"),
                "mime_type": audio.get("mime_type", ""),
            }
            for audio in saved_audios
        ],
    }

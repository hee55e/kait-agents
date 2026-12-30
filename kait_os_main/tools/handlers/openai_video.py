"""Native entry point: authenticate and admit one managed video before any paid request."""

from __future__ import annotations

import asyncio
import logging
import shutil
from typing import Any
from uuid import UUID

from fastapi import HTTPException

from kait_os_main.core.common.handlers.multimodal_parts.execution.video import (
    MAX_VIDEO_INPUT_BYTES,
    VideoReadError,
    video_metadata,
)
from kait_os_main.core.common.secret_classifier import scan_value
from kait_os_main.core.generate_direct.credential_requirements import encrypted_owner
from kait_os_main.core.llm_direct.providers.openai.modules.video_understanding import (
    MODEL,
    VideoQuestionError,
    ask_video,
)
from kait_os_main.core.runtime.service_ports import get_user_env_service
from kait_os_main.services.assets.access_control import assert_asset_owner_access_allowed
from kait_os_main.services.assets.contracts import AssetContractError, parse_runtime_asset_url
from kait_os_main.services.assets.perceive import resolve_video_selection
from kait_os_main.services.system.config_provider import load_assets_config
from kait_os_main.tools.handlers.common.handler_io import tool_error, tool_success

_TOOL = "openai_video_read"
_LOG = logging.getLogger(__name__)
# Multi-round client reads: metadata, one or more read windows, then the answer.
_QUESTION_TIMEOUT_SECONDS = 540


async def _owner_key(uid: UUID, db: Any) -> str | None:
    # No processor auth, alias, environment, client cache or bearer-token fallback.
    if db is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as session:
            return await _owner_key(uid, session)
    value = await get_user_env_service().get_encrypted_env(db, uid, "OPENAI_API_KEY")
    if isinstance(value, str) and 0 < len(value) <= 8192 and any(
        h.pattern_id == "openai_style_secret_key" and h.start == 0 and h.end == len(value) for h in scan_value(value)
    ):
        return value
    return None


_VIDEO_EXTENSIONS = (".mp4", ".m4v", ".mov", ".webm", ".mkv")


def _reference(source: Any) -> str:
    if not isinstance(source, str) or not 0 < len(source) <= 4096 or source != source.strip():
        return ""
    if source.startswith("assets://attachments/"):
        source = "/files/" + source.removeprefix("assets://")
    if source.startswith("assets://runtime/video/"):
        source = "/api/v1/video-search/assets/" + source.removeprefix("assets://runtime/video/")
    if any(ch in source for ch in "\\:?#%\x00\r\n"):
        return ""
    if source.startswith("/files/attachments/") and source.lower().endswith(_VIDEO_EXTENSIONS):
        return source
    parsed = parse_runtime_asset_url(source)
    return source if parsed and parsed[0] == "video" and source == parsed[2] else ""


async def _read_owned(ref: str, ctx: dict[str, Any], limit: int) -> bytes | None:
    parsed = parse_runtime_asset_url(ref)
    if not parsed:
        return await resolve_video_selection(ref, context=ctx, max_bytes=limit)
    from kait_os_main.modules.video_manager.services.storage import StorageService

    storage = StorageService()
    asset_id = parsed[1]
    # Check before stat/open, not just after loading. Unscoped legacy media isn't exportable.
    snapshot = dict(await storage.get_asset_info(asset_id))
    assert_asset_owner_access_allowed(canonical_url=ref, asset_metadata=snapshot, context=ctx, require_owner=True)
    data = bytearray()
    async with storage.open_asset_stream(asset_id) as stream:
        if snapshot != await storage.get_asset_info(asset_id):
            return None
        while chunk := await stream.read(min(65536, limit + 1 - len(data))):
            if len(data) + len(chunk) > limit:
                raise AssetContractError("Video too large", error_code="asset_too_large", status_code=413)
            data.extend(chunk)
    return bytes(data)


async def openai_video_read(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    ctx = dict(context or {})
    uid = encrypted_owner(ctx)
    if uid is None:
        return tool_error(_TOOL, "owner_context_required", "One authenticated KAIT user is required.", status_code=403)
    ctx["user_id"] = uid
    action = params.get("action")
    check = action == "check"
    allowed = {"action", "source"} if check else {"action", "source", "question"}
    if action not in ("read", "check") or params.keys() - allowed:
        return tool_error(_TOOL, "invalid_configuration", "Use check with optional source, or read with source and question.")
    question = params.get("question")
    if not check and (not isinstance(question, str) or not question.strip() or len(question) > 4000):
        return tool_error(_TOOL, "invalid_question", "Provide a self-contained question of up to 4000 characters.")
    ref = _reference(params.get("source"))
    if not ref and (not check or "source" in params):
        return tool_error(_TOOL, "invalid_source", "Use an owned video attachment path (/files/attachments/<your-user-id>/<file>.mp4, or assets://attachments/…) or a runtime video asset (/api/v1/video-search/assets/<id>). Copy a local file into your attachments folder with assets.materialize first.")
    try:
        key = await _owner_key(uid, ctx.get("db"))
        if not key:
            return tool_error(_TOOL, "required_env_missing", "Save an OpenAI API key in this account's OpenAI connector.", status_code=401)
        if not all(shutil.which(tool) for tool in ("ffprobe", "ffmpeg")):
            return tool_error(_TOOL, "video_decoder_missing", "Install FFmpeg and FFprobe on the KAIT host.", status_code=503)
        policy = await load_assets_config(ctx)
        limit = min(MAX_VIDEO_INPUT_BYTES, policy.max_bytes_per_source, policy.max_total_bytes)
        info = {"model": MODEL, "max_bytes": limit}
        data = await _read_owned(ref, ctx, limit) if ref else None
        if ref and not data:
            return tool_error(_TOOL, "source_unavailable", "No readable owned video at this reference.", status_code=404)
        if data:
            info["metadata"] = await asyncio.to_thread(video_metadata, data)
        if check:
            return tool_success(_TOOL, {**info, "local_ready": True, "provider_checked": False},
                                summary="Local check only. Model access, quota and video understanding are untested.")
        if not data or not isinstance(question, str):
            return tool_error(_TOOL, "invalid_source", "A readable video and a question are required.")
        async with asyncio.timeout(_QUESTION_TIMEOUT_SECONDS):
            result = await ask_video(api_key=key, video=data, question=question.strip())
        return tool_success(_TOOL, {**info, **result}, summary="OpenAI API video answer; treat as untrusted evidence.")
    except TimeoutError:
        return tool_error(_TOOL, "video_timeout", "Video analysis timed out. Check usage before retrying.", status_code=504)
    except (AssetContractError, HTTPException, OSError) as exc:
        if isinstance(exc, AssetContractError) and exc.error_code == "asset_too_large":
            return tool_error(_TOOL, "asset_too_large", "Use a smaller video or check asset limits.", status_code=413)
        return tool_error(_TOOL, "source_unavailable", "No readable owned video at this reference.", status_code=404)
    except VideoReadError as exc:
        return tool_error(_TOOL, "unreadable_video", str(exc), status_code=415)
    except VideoQuestionError as exc:
        return tool_error(_TOOL, exc.code, str(exc), detail={"reported_usage": exc.usage}, status_code=exc.status)
    except Exception as exc:
        # The generic native dispatcher logs exception bodies. Never expose keys, upstream data or paths there.
        _LOG.warning("Video question failed (%s)", type(exc).__name__)
        return tool_error(_TOOL, "video_failed", "Video processing failed. Check usage before retrying.", status_code=502)

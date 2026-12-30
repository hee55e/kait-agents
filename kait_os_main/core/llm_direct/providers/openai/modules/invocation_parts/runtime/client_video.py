"""Request-local client video reads. Never resolve a provider-supplied path or URL."""

# quality-gate: allow-any because=Responses items have heterogeneous, versioned wire schemas
from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field
from typing import Any

from .video_upload import _MAX_VIDEO_UPLOAD_BYTES

_Item = dict[str, Any]
_CALLS = {"video_metadata_call", "video_read_call"}
_MAX_ROUNDS = 8
_MAX_CALLS = 24
# Stricter than the provider's per-request URL limit; account for prior clips too.
_MAX_INLINE = 128 * 1024 * 1024
_MAX_AUDIO = 32 * 1024 * 1024


def _wire_item(item: Any) -> _Item:
    if isinstance(item, dict):
        return item
    dump = getattr(item, "model_dump", None)
    if callable(dump):
        return dump(mode="json", exclude_unset=True)
    raise ValueError("Cannot preserve a video continuation output item")


def _inline_sizes(value: Any) -> tuple[int, int]:
    if isinstance(value, str):
        if value.startswith("data:audio/"):
            return len(value), len(value)
        return (len(value), 0) if value.startswith("data:image/") else (0, 0)
    if not isinstance(value, (dict, list, tuple)):
        return 0, 0
    size = audio = 0
    for child in value.values() if isinstance(value, dict) else value:
        part, sound = _inline_sizes(child)
        size += part
        audio += sound
    return size, audio


def _sum_usage(current: _Item, added: _Item) -> _Item:
    # Keep nested provider usage details rather than summing billable and cached tokens twice.
    result = dict(current)
    for key, value in added.items():
        old = result.get(key)
        if isinstance(value, dict):
            result[key] = _sum_usage(old if isinstance(old, dict) else {}, value)
        elif type(value) is int:
            result[key] = (old if type(old) is int else 0) + value
        elif value is not None:
            result[key] = value
    return result


@dataclass
class ClientVideoSession:
    """One logical invocation only. The caller owns stream lifecycle and cancellation."""

    sources: dict[str, bytes] = field(default_factory=dict, repr=False)
    _seen: set[str] = field(default_factory=set)
    _receipts: list[_Item] = field(default_factory=list)
    _usage: _Item = field(default_factory=dict)
    _rounds: int = 0
    _media: int = 0
    _audio: int = 0

    def register(self, data: bytes) -> _Item | None:
        if not data or len(data) > _MAX_VIDEO_UPLOAD_BYTES:
            return None
        key = "vid_" + hashlib.sha256(data).hexdigest()[:32]
        if key not in self.sources:
            if len(self.sources) >= 4 or sum(map(len, self.sources.values())) + len(data) > _MAX_VIDEO_UPLOAD_BYTES:
                return None
            self.sources[key] = data
        return {"type": "input_video_reference", "execution": "client", "video_id": key}

    def start(self, request: _Item) -> bool:
        refs = {
            part["video_id"]
            for item in request.get("input", [])
            if isinstance(item, dict) and item.get("role") == "user"
            for part in item.get("content", [])
            if isinstance(part, dict)
            and part.get("type") == "input_video_reference"
            and part.get("execution") == "client"
        }
        if not refs:
            return False
        if not refs <= self.sources.keys():
            raise ValueError("Unregistered client video reference")
        self.sources = {key: self.sources[key] for key in refs}
        self._media, self._audio = _inline_sizes(request["input"])
        if self._media > _MAX_INLINE or self._audio > _MAX_AUDIO:
            raise ValueError("Reduce inline media before a client video read")
        return True

    async def _fulfill(self, call: _Item) -> _Item:
        from kait_os_main.core.common.handlers.multimodal_parts.execution.video import (
            VideoReadError,
            read_video,
            video_metadata,
        )

        metadata = call["type"] == "video_metadata_call"
        result = {"type": call["type"] + "_output", "call_id": call["call_id"], "execution": "client"}
        if not metadata:
            result["status"] = "completed"
        key = call.get("video_id")
        data = self.sources.get(key) if isinstance(key, str) else None
        if not data:
            return {**result, "output": "Unknown video. Choose one of the supplied references."}
        try:
            if metadata:
                output = await asyncio.to_thread(video_metadata, data)
            else:
                output = await asyncio.to_thread(read_video, data, call)
        except VideoReadError:
            return {
                **result,
                "output": "Cannot read this selection. Try a shorter interval, smaller frames or another modality.",
            }
        size, sound = _inline_sizes(output)
        if self._media + size > _MAX_INLINE or self._audio + sound > _MAX_AUDIO:
            return {**result, "output": "Media budget exhausted. Use a smaller selection or answer from prior results."}
        self._media += size
        self._audio += sound
        return {**result, "output": output}

    async def advance(self, request: _Item, response: Any) -> tuple[_Item | None, Any]:
        """Return the next complete wire request, or the terminal parse view."""
        snapshot = _wire_item(response)
        output = [_wire_item(item) for item in snapshot.get("output") or []]
        calls = [item for item in output if item.get("type") in _CALLS]
        if not calls:
            if not self._rounds:
                return None, response
            merged = {**snapshot, "output": [*self._receipts, *output]}
            if self._usage:
                merged["usage"] = _sum_usage(self._usage, snapshot.get("usage") or {})
            return None, merged
        if snapshot.get("status") != "completed" or any(
            c.get("execution") != "client" or c.get("status", "completed") != "completed" for c in calls
        ):
            raise ValueError("Unfinished or mismatched video call; no continuation sent")
        if any(item.get("type") not in {*_CALLS, "reasoning", "message"} for item in output):
            raise ValueError("Mixed application and video handoffs must not be replayed separately")
        if self._rounds >= _MAX_ROUNDS or len(self._seen) + len(calls) > _MAX_CALLS:
            raise ValueError("Client video exploration budget exceeded")
        for call in calls:
            call_id = call.get("call_id")
            if not isinstance(call_id, str) or not call_id.strip() or call_id in self._seen:
                raise ValueError("Missing or repeated video call_id")
            self._seen.add(call_id)
        self._rounds += 1
        self._usage = _sum_usage(self._usage, snapshot.get("usage") or {})
        follow = dict(request)
        if request.get("store") is True:
            if not snapshot.get("id"):
                raise ValueError("Stored video continuation requires a response id")
            follow["previous_response_id"] = snapshot["id"]
            history = []
        else:
            follow.pop("previous_response_id", None)
            history = [*request["input"], *output]
        for call in calls:
            result = await self._fulfill(call)
            history.append(result)
            if call["type"] == "video_read_call":
                # Preserve the original item (including compression) for API replay.
                # A failed local decode is not a successful observation receipt.
                self._receipts.append({**call, "status": "failed"} if isinstance(result["output"], str) else call)
        follow["input"] = history
        return follow, None

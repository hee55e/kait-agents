from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Callable, Protocol, runtime_checkable

MAX_STRUCTURED_JSON_BYTES = 16_000_000
MAX_RUNTIME_TEXT_CHARS = 200_000
MAX_RUNTIME_IMAGE_BASE64_CHARS = 45_000_000
ALLOWED_RUNTIME_IMAGE_MIME_TYPES = frozenset({"image/png"})


@dataclass(frozen=True, slots=True)
class RuntimeContentBlock:
    """Normalized text or image content returned by a computer-use runtime."""

    kind: str
    text: str | None = None
    data: str | None = None
    mime_type: str | None = None


@dataclass(frozen=True, slots=True)
class NormalizedRuntimeResult:
    """Transport-neutral result. Action dispatch is not effect verification."""

    tool_name: str
    content: tuple[RuntimeContentBlock, ...]
    structured_content: dict[str, Any]
    is_error: bool
    error_message: str | None = None

    @property
    def ok(self) -> bool:
        return not self.is_error


class ComputerUseRuntimeError(RuntimeError):
    """Base error for a computer-use runtime adapter contract failure."""


class RuntimeManifestError(ComputerUseRuntimeError):
    """The pinned runtime manifest is absent, invalid, or has drifted."""


class RuntimeToolNotAllowedError(ComputerUseRuntimeError):
    """The requested backend tool is outside the reviewed allowlist."""


class RuntimeArgumentsError(ComputerUseRuntimeError):
    """Backend arguments violate the narrow adapter contract."""


class RuntimeCallTimeoutError(ComputerUseRuntimeError):
    """A bounded runtime operation exceeded its deadline."""


def json_object_copy(value: Mapping[str, Any], *, label: str) -> dict[str, Any]:
    """Validate and detach a finite JSON object."""
    try:
        serialized = json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise RuntimeArgumentsError(f"{label} must contain only finite JSON values") from exc
    if len(serialized.encode("utf-8")) > MAX_STRUCTURED_JSON_BYTES:
        raise RuntimeArgumentsError(f"{label} exceeds the bounded runtime payload size")
    copied = json.loads(serialized)
    if not isinstance(copied, dict) or any(not isinstance(key, str) for key in copied):
        raise RuntimeArgumentsError(f"{label} must be a JSON object with string keys")
    return copied


def normalize_mcp_tool_result(
    tool_name: str,
    raw_result: Any,
    *,
    error_prefix: str = "[MCP Error]",
) -> NormalizedRuntimeResult:
    """Normalize the limited text/image MCP result surface used by runtimes."""
    if isinstance(raw_result, str):
        message = raw_result[:MAX_RUNTIME_TEXT_CHARS]
        if message.startswith(error_prefix):
            message = message[len(error_prefix) :].strip()
        return NormalizedRuntimeResult(
            tool_name=tool_name,
            content=(RuntimeContentBlock(kind="text", text=message),),
            structured_content={},
            is_error=True,
            error_message=message,
        )
    if not isinstance(raw_result, Mapping):
        raise ComputerUseRuntimeError("Computer-use runtime returned a non-object MCP result")

    raw_error = raw_result.get("isError", False)
    if not isinstance(raw_error, bool):
        raise ComputerUseRuntimeError("Computer-use runtime result isError must be boolean")
    raw_structured = raw_result.get("structuredContent", {})
    if raw_structured is None:
        raw_structured = {}
    if not isinstance(raw_structured, Mapping):
        raise ComputerUseRuntimeError("Computer-use runtime structuredContent must be an object")
    structured = json_object_copy(dict(raw_structured), label="structuredContent")

    raw_content = raw_result.get("content", [])
    if raw_content is None:
        raw_content = []
    if not isinstance(raw_content, list):
        raise ComputerUseRuntimeError("Computer-use runtime content must be an array")
    content = tuple(_normalize_content_block(block) for block in raw_content)
    error_message = next(
        (block.text for block in content if block.kind == "text" and block.text),
        None,
    )
    if raw_error and error_message is None:
        error_message = next(
            (
                value
                for key in ("message", "error", "code")
                if isinstance((value := structured.get(key)), str) and value
            ),
            None,
        )
    return NormalizedRuntimeResult(
        tool_name=tool_name,
        content=content,
        structured_content=structured,
        is_error=raw_error,
        error_message=error_message if raw_error else None,
    )


def _normalize_content_block(raw_block: Any) -> RuntimeContentBlock:
    if not isinstance(raw_block, Mapping):
        raise ComputerUseRuntimeError("Computer-use runtime content block must be an object")
    kind = raw_block.get("type")
    if kind == "text":
        text = raw_block.get("text")
        if not isinstance(text, str):
            raise ComputerUseRuntimeError("Computer-use runtime text block must contain string text")
        if len(text) > MAX_RUNTIME_TEXT_CHARS:
            raise ComputerUseRuntimeError("Computer-use runtime text block exceeds its size limit")
        return RuntimeContentBlock(kind="text", text=text)
    if kind == "image":
        data = raw_block.get("data")
        mime_type = raw_block.get("mimeType", raw_block.get("mime_type"))
        if not isinstance(data, str) or not isinstance(mime_type, str):
            raise ComputerUseRuntimeError("Computer-use runtime image block is missing data or mime type")
        if mime_type.casefold() not in ALLOWED_RUNTIME_IMAGE_MIME_TYPES:
            raise ComputerUseRuntimeError("Computer-use runtime image MIME type is not allowed")
        if len(data) > MAX_RUNTIME_IMAGE_BASE64_CHARS:
            raise ComputerUseRuntimeError("Computer-use runtime image block exceeds its size limit")
        return RuntimeContentBlock(kind="image", data=data, mime_type=mime_type)
    raise ComputerUseRuntimeError(f"Unsupported computer-use content block type: {kind!r}")


@runtime_checkable
class MCPRPCManager(Protocol):
    async def execute_rpc(
        self,
        user_id: str,
        server_name: str,
        server_config: dict[str, Any],
        method: str,
        params: dict[str, Any] | None = None,
        db: Any | None = None,
    ) -> Any: ...

    async def execute_rpc_with_process_lease(
        self,
        user_id: str,
        server_name: str,
        server_config: dict[str, Any],
        method: str,
        params: dict[str, Any] | None = None,
        db: Any | None = None,
        *,
        lease_observer: Callable[[Any], None] | None = None,
        startup_outcome_observer: Callable[[str], None] | None = None,
    ) -> Any: ...

    async def close_server_process(self, user_id: str, server_name: str) -> bool: ...

    async def close_server_process_lease(
        self,
        user_id: str,
        server_name: str,
        lease: Any,
    ) -> bool: ...


@runtime_checkable
class ComputerUseRuntimeAdapter(Protocol):
    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
    ) -> NormalizedRuntimeResult: ...

    def revoke_command(self, session_id: str) -> tuple[str, ...]: ...

    async def revoke_session(self, session_id: str) -> None: ...

    def ownership_metadata(self) -> dict[str, Any]: ...

    async def close(self) -> None: ...

"""
Terminal Router - REST + SSE endpoints for Runtime-Centric Terminal.

Endpoints:
- POST /terminal/spawn - Create new terminal
- DELETE /terminal/{id} - Close terminal
- POST /terminal/{id}/send - Send input
- POST /terminal/{id}/send-key - Send named keyboard key/chord
- GET /terminal/{id}/stream - SSE output stream
- GET /terminal/{id}/read - Read buffered output (polling)
- GET /terminal/list - List user's terminals
- POST /terminal/{id}/resize - Resize terminal
"""

import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator

from kait_os_main.services.terminal import (
    TerminalConfig,
    TerminalRuntimeService,
    get_terminal_runtime,
    TerminalCapacityError,
    TerminalSpawnError,
)
from kait_os_main.services.terminal.ansi_parser import ANSIMode
from kait_os_main.services.terminal.input_normalizer import normalize_terminal_send_request
from kait_os_main.services.system.authn import get_current_active_user, get_current_active_user_sse
from kait_os_main.utils.sse_helper import sse
from kait_os_main.db_models.user import User

logger = logging.getLogger(__name__)

router = APIRouter()


# ==================== Request/Response Models ====================


class TerminalSpawnRequest(BaseModel):
    """Request to spawn a new terminal."""

    shell: str | None = Field(None, description="Shell to use (auto-detect if empty)")
    shell_mode: str | None = Field(None, description="Standard shell mode (powershell, command_prompt, git_bash, wsl)")
    working_dir: str | None = Field(None, description="Initial working directory")
    cols: int = Field(120, ge=10, le=500, description="Terminal columns")
    rows: int = Field(40, ge=5, le=200, description="Terminal rows")
    ansi_mode: ANSIMode = Field(ANSIMode.INTERPRETED, description="ANSI output mode")


class TerminalSpawnResponse(BaseModel):
    """Response after spawning terminal."""

    terminal_id: str
    status: str
    stream_url: str
    message: str = "Terminal spawned successfully"


class TerminalInputRequest(BaseModel):
    """Request to send text/raw/hex input to terminal."""

    input: str | None = Field(None, description="Input to send")
    hex_input: str | None = Field(None, description="Hex-encoded raw PTY payload")
    raw_mode: bool = Field(False, description="When true, send input literally without newline normalization")
    add_newline: bool | None = Field(
        None,
        description="Add newline after input. Valid only for text mode (input with raw_mode=false)",
    )

    @model_validator(mode="after")
    def _validate_terminal_send_request(self) -> "TerminalInputRequest":
        normalize_terminal_send_request(
            has_input=self.input is not None,
            input_value=self.input,
            has_hex_input=self.hex_input is not None,
            hex_input_value=self.hex_input,
            raw_mode_value=self.raw_mode,
            add_newline_value=self.add_newline,
        )
        return self


class TerminalInputResponse(BaseModel):
    """Response after sending input."""

    success: bool
    message: str = ""


class TerminalKeyInputRequest(BaseModel):
    """Request to send a named keyboard key/chord to terminal."""

    key: str = Field(..., min_length=1, description="Named key/chord such as enter, up, ctrl+c, f5")
    repeat: int = Field(1, ge=1, le=1000, description="Repeat count for the key sequence")


class TerminalReadResponse(BaseModel):
    """Response with buffered output."""

    terminal_id: str
    data: str
    offset: int
    status: str
    is_alive: bool


class TerminalResizeRequest(BaseModel):
    """Request to resize terminal."""

    cols: int = Field(..., ge=10, le=500)
    rows: int = Field(..., ge=5, le=200)


class TerminalInfoResponse(BaseModel):
    """Terminal information."""

    terminal_id: str
    user_id: str
    status: str
    shell: str
    working_dir: str | None
    cols: int
    rows: int
    ansi_mode: str
    created_at: float
    started_at: float | None
    exited_at: float | None
    last_activity: float
    exit_code: int | None
    is_alive: bool
    connected_clients: int
    buffer_size: int
    buffer_offset: int


class TerminalListResponse(BaseModel):
    """List of user's terminals."""

    terminals: list[TerminalInfoResponse]
    count: int


# ==================== Dependencies ====================


def get_runtime() -> TerminalRuntimeService:
    """Get terminal runtime service."""
    return get_terminal_runtime()


# ==================== Endpoints ====================


@router.post("/spawn", response_model=TerminalSpawnResponse)
async def spawn_terminal(
    request: TerminalSpawnRequest,
    runtime: TerminalRuntimeService = Depends(get_runtime),
    current_user: User = Depends(get_current_active_user),
):
    """
    Spawn a new terminal session.

    Returns terminal_id immediately. Process starts in background
    and survives client disconnection (UI-independent).
    """
    config = TerminalConfig(
        shell=request.shell or "",
        shell_mode=str(request.shell_mode or "auto"),
        working_dir=request.working_dir,
        cols=request.cols,
        rows=request.rows,
        ansi_mode=request.ansi_mode,
    )

    try:
        session = await runtime.spawn_terminal(user_id=current_user.user_id, config=config)
    except TerminalCapacityError as e:
        raise HTTPException(status_code=429, detail=str(e)) from e
    except TerminalSpawnError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    return TerminalSpawnResponse(
        terminal_id=str(session.terminal_id),
        status=session.status.value,
        stream_url=f"/api/terminal/{session.terminal_id}/stream?ansi_mode=raw",
    )


@router.delete("/{terminal_id}")
async def close_terminal(
    terminal_id: UUID,
    force: bool = Query(False, description="Force kill without graceful shutdown"),
    runtime: TerminalRuntimeService = Depends(get_runtime),
    current_user: User = Depends(get_current_active_user),
):
    """Close terminal and kill process."""
    success = await runtime.close_terminal(
        terminal_id=terminal_id,
        user_id=current_user.user_id,
        force=force,
    )

    if not success:
        raise HTTPException(status_code=404, detail="Terminal not found")

    return {"message": "Terminal closed", "terminal_id": str(terminal_id)}


@router.post("/{terminal_id}/send", response_model=TerminalInputResponse)
async def send_input(
    terminal_id: UUID,
    request: TerminalInputRequest,
    runtime: TerminalRuntimeService = Depends(get_runtime),
    current_user: User = Depends(get_current_active_user),
):
    """Send text/raw/hex input to terminal stdin/PTY."""
    send_request = normalize_terminal_send_request(
        has_input=request.input is not None,
        input_value=request.input,
        has_hex_input=request.hex_input is not None,
        hex_input_value=request.hex_input,
        raw_mode_value=request.raw_mode,
        add_newline_value=request.add_newline,
    )

    try:
        if send_request.mode == "raw":
            success = await runtime.send_raw_input(
                terminal_id=terminal_id,
                data=send_request.text_payload or "",
                user_id=current_user.user_id,
            )
        elif send_request.mode == "bytes":
            success = await runtime.send_bytes(
                terminal_id=terminal_id,
                payload=send_request.bytes_payload or b"",
                user_id=current_user.user_id,
            )
        else:
            success = await runtime.send_input(
                terminal_id=terminal_id,
                data=send_request.text_payload or "",
                user_id=current_user.user_id,
            )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if not success:
        raise HTTPException(status_code=404, detail="Terminal not found or not alive")

    return TerminalInputResponse(success=True, message="Input sent")


@router.post("/{terminal_id}/send-key", response_model=TerminalInputResponse)
async def send_key(
    terminal_id: UUID,
    request: TerminalKeyInputRequest,
    runtime: TerminalRuntimeService = Depends(get_runtime),
    current_user: User = Depends(get_current_active_user),
):
    """Send a named raw keyboard key/chord to terminal stdin."""
    try:
        success = await runtime.send_key(
            terminal_id=terminal_id,
            key=request.key,
            repeat=request.repeat,
            user_id=current_user.user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if not success:
        raise HTTPException(status_code=404, detail="Terminal not found or not alive")

    return TerminalInputResponse(success=True, message="Key sent")


@router.get("/{terminal_id}/stream")
async def stream_terminal(
    terminal_id: UUID,
    offset: int = Query(0, ge=0, description="Starting offset for reconnection"),
    ansi_mode: ANSIMode = Query(ANSIMode.RAW, description="ANSI parsing mode"),
    runtime: TerminalRuntimeService = Depends(get_runtime),
    current_user: User = Depends(get_current_active_user_sse),
):
    """
    SSE stream of terminal output.

    Reconnection flow:
    1. Client disconnects (network issue)
    2. Process continues running (UI-independent)
    3. Client reconnects with last offset
    4. Missed output is replayed via terminal_reconnect event
    5. Live streaming resumes
    """
    session = await runtime.get_terminal(terminal_id, current_user.user_id)
    if not session:
        raise HTTPException(status_code=404, detail="Terminal not found")

    async def event_generator():
        """Generate SSE events."""
        async for event in runtime.stream_output(
            terminal_id=terminal_id,
            offset=offset,
            ansi_mode=ansi_mode,
            user_id=current_user.user_id,
        ):
            event_type = event.get("event", "terminal_output")
            data = event.get("data", {})

            # Format as SSE
            if event_type == "terminal_output":
                yield sse.terminal_output(
                    terminal_id=str(terminal_id),
                    data=data.get("data", ""),
                    offset=data.get("offset", 0),
                    is_stderr=data.get("is_stderr", False),
                    ansi_mode=data.get("ansi_mode", "interpreted"),
                )
            elif event_type == "terminal_reconnect":
                yield sse.terminal_reconnect(
                    terminal_id=str(terminal_id),
                    data=data.get("data", ""),
                    offset=data.get("offset", 0),
                    ansi_mode=data.get("ansi_mode", "interpreted"),
                )
            elif event_type == "terminal_exit":
                yield sse.terminal_exit(
                    terminal_id=str(terminal_id),
                    exit_code=data.get("exit_code", -1),
                    status=data.get("status", "exited"),
                )
                break
            elif event_type == "terminal_keepalive":
                yield sse.terminal_keepalive(str(terminal_id))
            elif event_type == "terminal_error":
                yield sse.terminal_error(
                    terminal_id=str(terminal_id),
                    message=data.get("message", "Unknown error"),
                )
                break

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # Disable nginx buffering
        },
    )


@router.get("/{terminal_id}/read", response_model=TerminalReadResponse)
async def read_output(
    terminal_id: UUID,
    offset: int = Query(0, ge=0, description="Starting offset"),
    wait_ms: int = Query(0, ge=0, le=300000, description="Optional long-poll wait for new output (milliseconds)"),
    runtime: TerminalRuntimeService = Depends(get_runtime),
    current_user: User = Depends(get_current_active_user),
):
    """
    Read buffered output from offset (polling fallback).

    For reconnection: pass last known offset to get missed data.
    """
    result = await runtime.read_output(
        terminal_id=terminal_id,
        offset=offset,
        wait_ms=wait_ms,
        user_id=current_user.user_id,
    )

    if result is None:
        raise HTTPException(status_code=404, detail="Terminal not found")

    data, next_offset = result

    session = await runtime.get_terminal(terminal_id, current_user.user_id)

    return TerminalReadResponse(
        terminal_id=str(terminal_id),
        data=data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data,
        offset=next_offset,
        status=session.status.value if session else "unknown",
        is_alive=session.is_alive if session else False,
    )


@router.get("/list", response_model=TerminalListResponse)
async def list_terminals(
    runtime: TerminalRuntimeService = Depends(get_runtime),
    current_user: User = Depends(get_current_active_user),
):
    """List user's active terminals."""
    terminals = await runtime.list_terminals(current_user.user_id)

    return TerminalListResponse(
        terminals=[TerminalInfoResponse(**t) for t in terminals],
        count=len(terminals),
    )


@router.post("/{terminal_id}/resize")
async def resize_terminal(
    terminal_id: UUID,
    request: TerminalResizeRequest,
    runtime: TerminalRuntimeService = Depends(get_runtime),
    current_user: User = Depends(get_current_active_user),
):
    """Resize terminal window."""
    success = await runtime.resize_terminal(
        terminal_id=terminal_id,
        cols=request.cols,
        rows=request.rows,
        user_id=current_user.user_id,
    )

    if not success:
        raise HTTPException(status_code=404, detail="Terminal not found")

    return {"message": "Terminal resized", "cols": request.cols, "rows": request.rows}


@router.get("/{terminal_id}/info", response_model=TerminalInfoResponse)
async def get_terminal_info(
    terminal_id: UUID,
    runtime: TerminalRuntimeService = Depends(get_runtime),
    current_user: User = Depends(get_current_active_user),
):
    """Get terminal information."""
    session = await runtime.get_terminal(terminal_id, current_user.user_id)

    if not session:
        raise HTTPException(status_code=404, detail="Terminal not found")

    return TerminalInfoResponse(**session.to_dict())


@router.get("/stats")
async def get_terminal_stats(
    runtime: TerminalRuntimeService = Depends(get_runtime),
    current_user: User = Depends(get_current_active_user),
):
    """Get terminal service statistics (admin only)."""
    return runtime.get_stats()

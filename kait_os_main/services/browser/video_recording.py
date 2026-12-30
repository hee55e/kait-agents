"""Bounded, process-local recording of one already-authorized browser session.

The adapter supplies a cancellation-cooperative async PNG capture callback bound
to the *exact* managed session/tab, never a desktop/global active-tab capture.
Keep one instance per session, await ``start()``, poll ``status()``, and await
``stop()`` to finalize. On session close/disconnect (including error paths), await
``close_session(session.session_id)`` BEFORE tearing down its capture transport.
Only ingest ``path`` when ``state == 'completed'`` and ``playable`` is true.
Completed artifacts survive close; partial frames/outputs never do. No browser
connections, tab discovery, artifact registration, or session authorization live
here. The caller owns those boundaries and must not serialize this object.

PNG storage and encoded output are each capped by max_bytes. Temporary PNGs are
inside the existing recording artifact owner and removed at every terminal state.
Output is constant-frame-rate: slow captures skip ticks (never burst/catch up),
so video_duration_seconds can be shorter than elapsed_seconds. There is no audio.

WebM/MP4 need an installed ffmpeg. GIF is encoded in-process with Pillow (no
ffmpeg): at most 300 frames, downscaled to 800 px wide, 64 MiB output, and it is
published only after a re-decode confirms the full frame duration.
"""
from __future__ import annotations

import asyncio
import math
import os
from pathlib import Path
import shutil
import struct
import tempfile
import threading
import time
from typing import Awaitable, Callable

CapturePNG = Callable[[], Awaitable[bytes]]
_TERMINAL = frozenset({"completed", "failed", "cancelled"})
_MAX_BYTES = 256 * 1024 * 1024
_MAX_FRAME_BYTES = 16 * 1024 * 1024
_MAX_PIXELS = 16_777_216
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
GIF_MAX_FRAMES = 300
_GIF_MAX_WIDTH = 800
_GIF_MAX_OUTPUT_BYTES = 64 * 1024 * 1024
_OUTPUT_SUFFIXES = frozenset({".webm", ".mp4", ".gif"})


class VideoRecordingError(RuntimeError):
    """Capture, encoder, verification, or resource-budget failure."""


def gif_frame_duration_ms(fps: int) -> int:
    # GIF delays are centiseconds and browsers clamp delays below 20 ms.
    return max(20, int(round(1000 / fps / 10)) * 10)


def _encode_verified_gif(frame_paths: list[Path], output: Path, *, fps: int, cancelled: threading.Event) -> int:
    """Encode PNG frames to an animated GIF, then re-decode it; runs in a worker thread."""
    from PIL import Image

    frame_ms = gif_frame_duration_ms(fps)

    def frames():
        for path in frame_paths:
            if cancelled.is_set():
                raise VideoRecordingError("GIF encoding cancelled")
            with Image.open(path) as image:
                rgb = image.convert("RGB")
            if rgb.width > _GIF_MAX_WIDTH:
                height = max(1, round(rgb.height * _GIF_MAX_WIDTH / rgb.width))
                rgb = rgb.resize((_GIF_MAX_WIDTH, height), Image.Resampling.LANCZOS)
            yield rgb.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG)

    iterator = frames()
    first = next(iterator)
    first.save(output, format="GIF", save_all=True, append_images=iterator, duration=frame_ms, loop=0, optimize=False)
    size = output.stat().st_size
    if not 0 < size <= _GIF_MAX_OUTPUT_BYTES:
        raise VideoRecordingError("Encoded GIF is empty or exceeds the 64 MiB limit")
    # Pillow merges identical consecutive frames and sums their delays, so the
    # decoded total duration (not the frame count) proves every frame was kept.
    total_ms = 0
    with Image.open(output) as decoded:
        if decoded.format != "GIF":
            raise VideoRecordingError("Encoded output is not a GIF")
        for index in range(getattr(decoded, "n_frames", 1)):
            decoded.seek(index)
            decoded.load()
            total_ms += int(decoded.info.get("duration") or 0)
    if total_ms != frame_ms * len(frame_paths):
        raise VideoRecordingError("Encoded GIF failed frame-duration verification")
    return size


def discover_ffmpeg(explicit: str | os.PathLike[str] | None = None) -> str:
    """Resolve an existing executable only; never download/install anything."""
    candidate = os.fspath(explicit) if explicit is not None else "ffmpeg"
    resolved = shutil.which(candidate)
    if not resolved:
        raise FileNotFoundError(f"ffmpeg executable not found: {candidate}")
    return resolved


class BrowserVideoRecorder:
    """One-shot recorder. Methods must run on the same asyncio event loop.

    ``artifact_root`` is a trusted service/test injection, NOT a user tool param.
    Its default is the same recordings/<safe-session> owner as both adapters.
    Start/status success means the operation is healthy, NOT a playable artifact;
    only completed/playable means encoding and a real frame decode both passed.
    """

    def __init__(
        self,
        *,
        session_id: str,
        capture_png: CapturePNG,
        output_path: str | os.PathLike[str],
        artifact_root: str | os.PathLike[str] | None = None,
        fps: int = 5,
        duration_seconds: float = 60,
        max_frames: int = 4500,
        max_bytes: int = _MAX_BYTES,
        ffmpeg_path: str | os.PathLike[str] | None = None,
        capture_timeout_seconds: float = 10,
        encode_timeout_seconds: float = 60,
    ) -> None:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be an exact, nonempty session identifier")
        if not callable(capture_png):
            raise TypeError("capture_png must be an async callable returning PNG bytes")
        for name, value, upper in (("fps", fps, 15), ("max_frames", max_frames, 4500), ("max_bytes", max_bytes, _MAX_BYTES)):
            if type(value) is not int or not 1 <= value <= upper:
                raise ValueError(f"{name} must be an integer between 1 and {upper}")
        for name, value, upper in (("duration_seconds", duration_seconds, 300), ("capture_timeout_seconds", capture_timeout_seconds, 30), ("encode_timeout_seconds", encode_timeout_seconds, 120)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 < value <= upper:
                raise ValueError(f"{name} must be finite, greater than zero and at most {upper}")
        if artifact_root is None:
            from kait_os_main.services.browser.runtime_artifacts import _safe_session_id, _screenshot_root

            artifact_root = _screenshot_root() / "recordings" / _safe_session_id(session_id)
        self._root = Path(artifact_root).resolve()
        self._output = Path(output_path).resolve()
        if not self._output.is_relative_to(self._root) or self._output == self._root:
            raise ValueError("output_path must be inside the recording artifact owner")
        if self._output.suffix.lower() not in _OUTPUT_SUFFIXES:
            raise ValueError("output_path must end in .webm, .mp4 or .gif")
        if self._output.suffix.lower() == ".gif" and max_frames > GIF_MAX_FRAMES:
            raise ValueError(f"GIF recordings support at most {GIF_MAX_FRAMES} frames")
        self.session_id = session_id
        self.fps = fps
        self.duration_seconds = float(duration_seconds)
        self.max_frames = max_frames
        self.max_bytes = max_bytes
        self._capture: CapturePNG | None = capture_png
        self._ffmpeg_path = ffmpeg_path
        self._capture_timeout = float(capture_timeout_seconds)
        self._encode_timeout = float(encode_timeout_seconds)
        self._state = "new"
        self._reason: str | None = None
        self._error: str | None = None
        self._frames = 0
        self._input_bytes = 0
        self._output_bytes = 0
        self._started: float | None = None
        self._capture_ended: float | None = None
        self._task: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()
        self._cancel_reason = "cancelled"

    @property
    def is_gif(self) -> bool:
        return self._output.suffix.lower() == ".gif"

    def status(self) -> dict[str, object]:
        elapsed =0.0 if self._started is None else (self._capture_ended or time.perf_counter()) - self._started
        return {
            "type": "gif" if self.is_gif else "video", "session_id": self.session_id, "state": self._state,
            "success": self._state not in {"failed", "cancelled"},
            "active": self._state in {"starting", "recording", "encoding"},
            "playable": self._state == "completed",
            "path": str(self._output) if self._state == "completed" else None,
            "output_path": str(self._output), "format": self._output.suffix[1:].lower(),
            "fps": self.fps, "duration_limit_seconds": self.duration_seconds,
            "max_frames": self.max_frames, "max_bytes": self.max_bytes,
            "frames": self._frames, "input_bytes": self._input_bytes,
            "output_bytes": self._output_bytes, "elapsed_seconds": round(elapsed, 3),
            "video_duration_seconds": round(self._frames / self.fps, 3),
            "stop_reason": self._reason, "error": self._error,
        }

    async def start(self) -> dict[str, object]:
        """Start a paced task; return only after a valid first frame or failure."""
        if self._state != "new":
            raise RuntimeError("This recorder has already been started or closed")
        self._state = "starting"
        self._task = asyncio.create_task(self._run(), name=f"browser-video:{self.session_id}")
        try:
            await self._ready.wait()
        except asyncio.CancelledError:
            await self.cancel(reason="start_cancelled")
            raise
        return self.status()

    async def stop(self) -> dict[str, object]:
        """Stop capturing and await encode/verification. Safe to call repeatedly."""
        if self._state == "new":
            raise RuntimeError("Recording has not been started")
        if self._state in _TERMINAL:
            return self.status()
        self._stop.set()
        if self._task is not None:
            await asyncio.shield(self._task)
        return self.status()

    async def cancel(self, *, reason: str = "cancelled") -> dict[str, object]:
        """Abort without publishing; a completed artifact is never deleted."""
        if self._state in _TERMINAL:
            return self.status()
        self._cancel_reason = reason
        self._stop.set()
        if self._task is None:
            self._state, self._reason = "cancelled", reason
            self._capture = None
            self._ready.set()
        else:
            # Repeated close calls must not interrupt the first cancellation's cleanup.
            if not self._task.cancelling():
                self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            if self._state not in _TERMINAL:  # cancelled before _run's first instruction
                self._state, self._reason = "cancelled", reason
                self._capture = None
                self._ready.set()
        return self.status()

    async def close_session(self, session_id: str) -> bool:
        """Exact-match lifecycle hook; never stops another session's recorder."""
        if session_id != self.session_id:
            return False
        await self.cancel(reason="session_closed")
        return True

    async def _next_frame(self, deadline: float) -> bytes | None:
        assert self._capture is not None
        capture = asyncio.ensure_future(self._capture())
        stopped = asyncio.create_task(self._stop.wait())
        try:
            capture_deadline = min(deadline, time.perf_counter() + self._capture_timeout)
            done = set()
            while not done and time.perf_counter() < capture_deadline:
                done, _ = await asyncio.wait(
                    (capture, stopped),
                    timeout=max(capture_deadline - time.perf_counter(), time.get_clock_info("monotonic").resolution),
                    return_when=asyncio.FIRST_COMPLETED,
                )
            if stopped in done:
                return None
            if capture not in done:
                if time.perf_counter() >= deadline and self._frames:
                    self._reason = "duration_limit"
                    return None
                raise VideoRecordingError("PNG capture timed out before producing a frame")
            frame = capture.result()
            if not isinstance(frame, bytes) or not frame:
                # None is reserved for a requested stop/duration boundary, never
                # accepted as a successful capture after earlier valid frames.
                raise VideoRecordingError("Capture returned empty or non-bytes PNG data")
            return frame
        finally:
            for task in (capture, stopped):
                if not task.done():
                    task.cancel()
            await asyncio.gather(capture, stopped, return_exceptions=True)

    @staticmethod
    def _validate_png(frame: bytes) -> tuple[int, int]:
        if not isinstance(frame, bytes) or not frame:
            raise VideoRecordingError("Capture returned empty or non-bytes PNG data")
        if len(frame) > _MAX_FRAME_BYTES:
            raise VideoRecordingError("PNG frame exceeds the 16 MiB per-frame limit")
        if len(frame) < 45 or frame[:8] != _PNG_SIGNATURE or frame[8:16] != b"\x00\x00\x00\rIHDR" or frame[-12:] != b"\x00\x00\x00\x00IEND\xaeB`\x82":
            raise VideoRecordingError("Capture did not return a complete PNG image")
        width, height = struct.unpack(">II", frame[16:24])
        if not width or not height or width > 8192 or height > 8192 or width * height > _MAX_PIXELS:
            raise VideoRecordingError("PNG dimensions exceed the frame pixel limit")
        return width, height

    async def _run(self) -> None:
        temporary: tempfile.TemporaryDirectory[str] | None = None
        try:
            ffmpeg = None if self.is_gif else discover_ffmpeg(self._ffmpeg_path)
            if os.path.lexists(self._output):
                raise FileExistsError("Recording output already exists; refusing to overwrite")
            if self._output.parent.resolve() != self._output.parent:
                raise VideoRecordingError("Recording output parent changed")
            self._output.parent.mkdir(parents=True, exist_ok=True)
            if self._output.parent.resolve() != self._output.parent:
                raise VideoRecordingError("Recording output parent changed")
            temporary = tempfile.TemporaryDirectory(prefix=".video-", dir=self._output.parent)
            directory = Path(temporary.name)
            self._started = time.perf_counter()
            deadline = self._started + self.duration_seconds
            dimensions = None
            self._state = "recording"
            while not self._stop.is_set() and time.perf_counter() < deadline:
                frame_started = time.perf_counter()
                frame = await self._next_frame(deadline)
                if frame is None:
                    break
                current_dimensions = self._validate_png(frame)
                if dimensions is not None and dimensions != current_dimensions:
                    raise VideoRecordingError("PNG dimensions changed during recording")
                dimensions = current_dimensions
                if self._input_bytes + len(frame) > self.max_bytes:
                    self._reason = "byte_limit"
                    break
                (directory / f"frame-{self._frames:06d}.png").write_bytes(frame)
                self._input_bytes += len(frame)
                self._frames += 1
                self._ready.set()
                if self._frames >= self.max_frames:
                    self._reason = "frame_limit"
                    break
                # No catch-up bursts. Recheck the high-resolution deadline after
                # each wake: Windows asyncio timers may fire a clock-tick early.
                next_frame = min(deadline, frame_started + 1 / self.fps)
                while not self._stop.is_set() and time.perf_counter() < next_frame:
                    delay = max(next_frame - time.perf_counter(), time.get_clock_info("monotonic").resolution)
                    try:
                        await asyncio.wait_for(self._stop.wait(), timeout=delay)
                    except TimeoutError:
                        pass
            self._capture_ended = time.perf_counter()
            self._reason = self._reason or ("stopped" if self._stop.is_set() else "duration_limit")
            if not self._frames:
                raise VideoRecordingError("No PNG frames captured within recording limits")
            self._state = "encoding"
            self._capture = None
            encoded = directory / ("encoded" + self._output.suffix.lower())
            if ffmpeg is None:
                self._output_bytes = await self._encode_gif(directory, encoded)
                if self._output.parent.resolve() != self._output.parent:
                    raise VideoRecordingError("Recording output parent changed")
                os.link(encoded, self._output)
                self._state = "completed"
                return
            codec =(["-c:v", "libvpx", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "2M"]
                     if encoded.suffix == ".webm" else
                     ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-movflags", "+faststart"])
            await self._run_ffmpeg(ffmpeg, [
                "-err_detect", "explode", "-threads", "1", "-framerate", str(self.fps),
                "-start_number", "0", "-i", str(directory / "frame-%06d.png"), "-an",
                "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2,format=yuv420p", *codec,
                "-threads", "2", "-frames:v", str(self._frames), "-fs", str(self.max_bytes), str(encoded),
            ])
            size = encoded.stat().st_size
            if not 0 < size <= self.max_bytes:
                raise VideoRecordingError("Encoded video is empty or exceeds the byte limit")
            # Decode/count every frame: exit zero and a valid first frame could
            # conceal partial output (e.g. ffmpeg's -fs early cutoff).
            decoded = await self._run_ffmpeg(ffmpeg, [
                "-i", str(encoded), "-map", "0:v:0", "-frames:v", str(self._frames + 1), "-an",
                "-vf", "scale=2:2", "-pix_fmt", "rgb24", "-threads", "1", "-f", "rawvideo", "pipe:1",
            ], read_frame=True)
            if len(decoded) != 12 * self._frames:
                raise VideoRecordingError("Encoded video failed frame-read/count verification")
            if self._output.parent.resolve() != self._output.parent:
                raise VideoRecordingError("Recording output parent changed")
            # Same-filesystem link publishes atomically and fails if a rival won;
            # unlike os.replace it can never overwrite another artifact.
            os.link(encoded, self._output)
            self._output_bytes = size
            self._state = "completed"
        except asyncio.CancelledError:
            self._state, self._reason = "cancelled", self._cancel_reason
        except Exception as exc:
            self._state = "failed"
            self._error = f"{type(exc).__name__}: {exc}"[:2000]
        finally:
            self._capture_ended = self._capture_ended or time.perf_counter()
            self._capture = None
            try:
                if temporary is not None:
                    temporary.cleanup()
            except OSError as exc:
                self._state = "failed"
                self._error = f"Temporary recording cleanup failed: {exc}"[:2000]
            self._ready.set()

    async def _encode_gif(self, directory: Path, encoded: Path) -> int:
        cancelled = threading.Event()
        frame_paths = [directory / f"frame-{index:06d}.png" for index in range(self._frames)]
        encode = asyncio.ensure_future(asyncio.to_thread(
            _encode_verified_gif, frame_paths, encoded, fps=self.fps, cancelled=cancelled,
        ))
        try:
            return await asyncio.wait_for(asyncio.shield(encode), timeout=self._encode_timeout)
        except BaseException:
            # A worker thread cannot be killed: signal it, then wait so temporary
            # cleanup never races a thread still writing inside the directory.
            cancelled.set()
            await asyncio.gather(encode, return_exceptions=True)
            raise

    async def _run_ffmpeg(self, executable: str, arguments: list[str], *, read_frame: bool = False) -> bytes:
        # Cancellation during spawn must still reap the newly created process.
        spawn = asyncio.create_task(asyncio.create_subprocess_exec(
            executable, "-hide_banner", "-loglevel", "error", "-nostdin", "-xerror", *arguments,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE if read_frame else asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        ))
        try:
            process = await asyncio.shield(spawn)
        except asyncio.CancelledError:
            process = await spawn
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.communicate()
            raise
        stderr_tail = bytearray()

        async def drain_errors() -> None:
            assert process.stderr is not None
            while chunk := await process.stderr.read(4096):
                stderr_tail.extend(chunk)
                del stderr_tail[:-4096]

        async def read_decoded() -> bytes:
            assert process.stdout is not None
            data = bytearray()
            while chunk := await process.stdout.read(4096):
                data.extend(chunk)
                if len(data) > (self._frames + 1) * 12:
                    raise VideoRecordingError("Decoded frame verification exceeded its bound")
            return bytes(data)

        errors = asyncio.create_task(drain_errors())
        output = asyncio.create_task(read_decoded()) if process.stdout is not None else None
        try:
            await asyncio.wait_for(process.wait(), timeout=self._encode_timeout)
            await errors
            frame = await output if output is not None else b""
            if process.returncode:
                detail = stderr_tail.decode("utf-8", errors="replace").strip()
                raise VideoRecordingError(f"ffmpeg exited {process.returncode}: {detail}")
            return frame
        finally:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
            await asyncio.gather(errors, *([output] if output is not None else []), return_exceptions=True)


# The registry is an exact session-object attribute, never serialized session.state
# or a process-global session-id map (ids can collide across authority scopes).
_REGISTRY_ATTRIBUTE = "_browser_video_recorder"
_CLOSED_ATTRIBUTE = "_browser_video_recording_closed"


def recording_artifact_payload(record: dict[str, object]) -> dict[str, object]:
    """Project completed recordings through the existing served-file owner."""
    from kait_os_main.services.browser.runtime_artifacts import _file_path_to_files_url

    if not record.get("path") or record.get("active") or record.get("state") != "completed":
        return {}
    path = Path(str(record["path"]))
    if not path.is_file():
        return {}
    mime = {".mp4": "video/mp4", ".webm": "video/webm", ".gif": "image/gif"}.get(path.suffix.lower(), "application/x-ndjson")
    file_uri = path.resolve().as_uri()
    files_url = _file_path_to_files_url(path)
    segment = {"type": "file", "url": files_url or file_uri, "mime_type": mime}
    return {"path": str(path), "saved": str(path), "file_uri": file_uri,
            "files_url": files_url, "mime_type": mime, "media_type": mime,
            "size_bytes": path.stat().st_size, "content": [dict(segment)],
            "output_segments": [segment]}


def session_video_recording_status(session: object) -> dict[str, object] | None:
    recorder = getattr(session, _REGISTRY_ATTRIBUTE, None)
    if not isinstance(recorder, BrowserVideoRecorder):
        return None
    record = recorder.status()
    return {**record, **recording_artifact_payload(record)}


async def manage_session_video_recording(
    session: object, operation: str, params: dict[str, object], *,
    capture_png: CapturePNG, output_path: Callable[[], Path], kind: str = "video",
) -> dict[str, object]:
    """Shared adapter dispatch; register synchronously before the first await.

    ``kind`` is ``video`` (WebM via ffmpeg) or ``gif`` (Pillow). A session has at
    most one visual recorder; stop/status must name that recorder's kind.
    """
    if operation not in {"start", "stop", "status"}:
        raise ValueError("record operation must be start, stop, status, or list")
    if kind not in {"video", "gif"}:
        raise ValueError("visual record kind must be video or gif")
    recorder = getattr(session, _REGISTRY_ATTRIBUTE, None)
    if isinstance(recorder, BrowserVideoRecorder) and operation != "start" and ("gif" if recorder.is_gif else "video") != kind:
        active_kind = "gif" if recorder.is_gif else "video"
        return {"kind": kind, "operation": operation, "success": False,
                "error": f"This session's visual recording is kind={active_kind}; use kind={active_kind}"}
    if operation == "start":
        if getattr(session, _CLOSED_ATTRIBUTE, False):
            return {"kind": kind, "operation": operation, "success": False, "error": "Browser session is closing or closed"}
        if isinstance(recorder, BrowserVideoRecorder) and recorder.status()["active"]:
            return {"kind": kind, "operation": operation, "success": False,
                    "error": "A visual recording is already active", "recording": recorder.status()}
        fps = 5 if params.get("fps") is None else params["fps"]
        duration_seconds = 60 if params.get("duration_seconds") is None else params["duration_seconds"]
        max_frames = 4500
        if kind == "gif":
            if isinstance(fps, int) and isinstance(duration_seconds, (int, float)) and fps * duration_seconds > GIF_MAX_FRAMES:
                return {"kind": kind, "operation": operation, "success": False,
                        "error": f"gif supports at most {GIF_MAX_FRAMES} frames (fps x duration_seconds); lower fps or duration_seconds"}
            max_frames = GIF_MAX_FRAMES
        recorder = BrowserVideoRecorder(
            session_id=str(getattr(session, "session_id")), capture_png=capture_png,
            output_path=output_path(), fps=fps, duration_seconds=duration_seconds, max_frames=max_frames,
        )
        setattr(session, _REGISTRY_ATTRIBUTE, recorder)
        await recorder.start()
    elif operation == "stop":
        if not isinstance(recorder, BrowserVideoRecorder):
            return {"kind": kind, "operation": operation, "success": False,
                    "stopped": False, "error": "Visual recording has not been started"}
        await recorder.stop()
    # A concurrent stop may remove the registry while start is awaiting its
    # first frame; report this operation's recorder, never a replacement/idle.
    record = recorder.status() if isinstance(recorder, BrowserVideoRecorder) else None
    if record:
        record.update(recording_artifact_payload(record))
    result = {"kind": kind, "operation": operation,
              "success": record.get("success", True) if record else True,
              "recording": record, "active": bool(record and record["active"])}
    if operation == "stop":
        result["stopped"] = bool(record and not record["active"])
    if record:
        result.update(recording_artifact_payload(record))
        if record.get("error"):
            result["error"] = record["error"]
    return result


async def close_session_video_recording(session: object) -> None:
    """Call before transport destruction, even on empty/error session teardown.

    Shield cleanup from caller cancellation; do not let transport destruction
    race an encoder or in-flight capture. Never cancel a same-id other session.
    """
    setattr(session, _CLOSED_ATTRIBUTE, True)
    recorder = getattr(session, _REGISTRY_ATTRIBUTE, None)
    if not isinstance(recorder, BrowserVideoRecorder):
        return
    cleanup = asyncio.create_task(recorder.close_session(str(getattr(session, "session_id"))))
    try:
        await asyncio.shield(cleanup)
    except asyncio.CancelledError:
        await cleanup
        raise
    finally:
        if getattr(session, _REGISTRY_ATTRIBUTE, None) is recorder:
            delattr(session, _REGISTRY_ATTRIBUTE)

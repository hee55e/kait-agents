from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

from kait_os_main.core.common.env_flags import is_truthy_env_var
from kait_os_main.utils.subprocess_text import run_subprocess_text
from ..base import ParserResult

logger = logging.getLogger(__name__)

_GO_ENABLED_ENV = "KAIT_WEB_PARSER_GO_ENABLED"
_GO_BINARY_ENV = "KAIT_GO_WEB_PARSER_BIN"
_GO_AUTO_BUILD_ENV = "KAIT_GO_WEB_PARSER_AUTO_BUILD"
_GO_TIMEOUT_ENV = "KAIT_GO_WEB_PARSER_TIMEOUT_SECONDS"

_DEFAULT_TIMEOUT_SECONDS = 15.0
_MAX_TIMEOUT_SECONDS = 120.0
_DEFAULT_MAX_BYTES = 2 * 1024 * 1024

_GO_BUILD_LOCK = threading.Lock()
_GO_BUILD_ATTEMPTED = False
_GO_BUILT_BINARY: Path | None = None


def _env_flag(name: str, default: bool) -> bool:
    return is_truthy_env_var(name, default="true" if default else "false")


def _coerce_timeout_seconds() -> float:
    raw = os.getenv(_GO_TIMEOUT_ENV, "")
    if not raw.strip():
        return _DEFAULT_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return _DEFAULT_TIMEOUT_SECONDS
    if value <= 0:
        return _DEFAULT_TIMEOUT_SECONDS
    return min(value, _MAX_TIMEOUT_SECONDS)


def _binary_name() -> str:
    return "go_web_parser.exe" if os.name == "nt" else "go_web_parser"


def _binary_name_candidates() -> list[str]:
    primary = _binary_name()
    candidates = [primary]
    if primary != "go_web_parser":
        candidates.append("go_web_parser")
    if primary != "go_web_parser.exe":
        candidates.append("go_web_parser.exe")
    return candidates


def _module_dir() -> Path:
    return Path(__file__).resolve().parent


def _source_dir() -> Path:
    return _module_dir() / "go_web_parser"


def _default_binary_path() -> Path:
    return _source_dir() / "bin" / _binary_name()


def _candidate_binary_paths() -> list[Path]:
    candidates: list[Path] = []

    env_path = os.getenv(_GO_BINARY_ENV, "").strip()
    if env_path:
        candidates.append(Path(env_path).expanduser())

    source_dir = _source_dir()
    for name in _binary_name_candidates():
        candidates.append(source_dir / "bin" / name)
    for name in _binary_name_candidates():
        candidates.append(source_dir / name)
    return candidates


def _resolve_existing_binary() -> Path | None:
    for path in _candidate_binary_paths():
        try:
            resolved = path.resolve()
        except Exception:
            continue
        if resolved.is_file():
            return resolved
    return None


def _auto_build_enabled() -> bool:
    return _env_flag(_GO_AUTO_BUILD_ENV, True)


def _to_windows_path(path: Path) -> str | None:
    resolved = path.resolve()
    if os.name == "nt":
        return str(resolved)

    posix_path = resolved.as_posix()
    match = re.match(r"^/mnt/([a-zA-Z])/(.*)$", posix_path)
    if not match:
        return None

    drive = match.group(1).upper()
    rest = match.group(2).replace("/", "\\")
    return f"{drive}:\\{rest}"


def _run_go_build_native(source_dir: Path, output_path: Path) -> Path | None:
    if shutil.which("go") is None:
        return None

    output_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["go", "build", "-o", str(output_path), "."]
    try:
        proc = run_subprocess_text(
            cmd,
            cwd=str(source_dir),
            capture_output=True,
            timeout=60.0,
            check=False,
        )
    except Exception as exc:
        logger.warning("[GoWebParserBridge] go build failed: %s", exc)
        return None

    if proc.returncode != 0:
        stderr_preview = (proc.stderr or "").strip()
        if stderr_preview:
            logger.warning("[GoWebParserBridge] go build non-zero exit: %s", stderr_preview)
        return None
    if not output_path.is_file():
        return None
    return output_path


def _run_go_build_via_cmd(source_dir: Path) -> Path | None:
    if shutil.which("cmd.exe") is None:
        return None

    source_win = _to_windows_path(source_dir)
    if not source_win:
        return None

    output_path = source_dir / "bin" / "go_web_parser.exe"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cmdline = f'cd /d "{source_win}" && go build -o "bin\\go_web_parser.exe" .'

    try:
        proc = run_subprocess_text(
            ["cmd.exe", "/c", cmdline],
            capture_output=True,
            timeout=60.0,
            check=False,
        )
    except Exception as exc:
        logger.warning("[GoWebParserBridge] cmd/go build failed: %s", exc)
        return None

    if proc.returncode != 0:
        stderr_preview = (proc.stderr or "").strip()
        if stderr_preview:
            logger.warning("[GoWebParserBridge] cmd/go build non-zero exit: %s", stderr_preview)
        return None
    if not output_path.is_file():
        return None
    return output_path


def _run_parser_process(binary: Path, payload_json: str, timeout_seconds: float) -> subprocess.CompletedProcess[str]:
    run_kwargs = {
        "input": payload_json,
        "capture_output": True,
        "timeout": timeout_seconds,
        "check": False,
    }

    caught_error: OSError | None = None
    try:
        return run_subprocess_text([str(binary)], **run_kwargs)
    except OSError as exc:
        caught_error = exc

    if binary.suffix.lower() == ".exe" and shutil.which("cmd.exe"):
        binary_win = _to_windows_path(binary)
        if binary_win:
            return run_subprocess_text(["cmd.exe", "/c", f'"{binary_win}"'], **run_kwargs)

    if caught_error is not None:
        raise caught_error
    raise RuntimeError("failed to execute go parser")


def _build_go_binary_once() -> Path | None:
    global _GO_BUILD_ATTEMPTED, _GO_BUILT_BINARY

    with _GO_BUILD_LOCK:
        if _GO_BUILT_BINARY is not None and _GO_BUILT_BINARY.is_file():
            return _GO_BUILT_BINARY
        if _GO_BUILD_ATTEMPTED:
            return None
        _GO_BUILD_ATTEMPTED = True

        source_dir = _source_dir()
        main_go = source_dir / "main.go"
        if not source_dir.is_dir() or not main_go.is_file():
            return None

        built = _run_go_build_native(source_dir, _default_binary_path())
        if built is None:
            built = _run_go_build_via_cmd(source_dir)
        if built is None:
            logger.info("[GoWebParserBridge] go toolchain is unavailable; using Python fallback")
            return None

        _GO_BUILT_BINARY = built
        logger.info("[GoWebParserBridge] Built go parser binary: %s", built)
        return built


def resolve_go_parser_binary() -> Path | None:
    if not _env_flag(_GO_ENABLED_ENV, True):
        return None

    existing = _resolve_existing_binary()
    if existing is not None:
        return existing

    if not _auto_build_enabled():
        return None

    return _build_go_binary_once()


def _normalize_result_payload(payload: dict[str, Any], url: str) -> ParserResult | None:
    text = str(payload.get("text") or "").strip()
    if not text:
        return None

    mime_hint = str(payload.get("mime_hint") or "text/html").strip() or "text/html"

    metadata_raw = payload.get("metadata")
    metadata = metadata_raw if isinstance(metadata_raw, dict) else {}
    metadata = dict(metadata)
    metadata.setdefault("source", url)
    metadata.setdefault("engine", "go_web_parser")

    return ParserResult(text=text, mime_hint=mime_hint, metadata=metadata)


def parse_web_url_with_go(url: str) -> ParserResult | None:
    binary = resolve_go_parser_binary()
    if binary is None:
        return None

    payload = {
        "url": url,
        "timeout_seconds": _coerce_timeout_seconds(),
        "max_bytes": _DEFAULT_MAX_BYTES,
    }

    try:
        proc = _run_parser_process(
            binary=binary,
            payload_json=json.dumps(payload, ensure_ascii=False),
            timeout_seconds=payload["timeout_seconds"] + 2.0,
        )
    except Exception as exc:
        logger.debug("[GoWebParserBridge] parser execution failed: %s", exc)
        return None

    if proc.returncode != 0:
        stderr_preview = (proc.stderr or "").strip()
        if stderr_preview:
            logger.debug("[GoWebParserBridge] non-zero exit (%s): %s", proc.returncode, stderr_preview)
        return None

    stdout = (proc.stdout or "").strip()
    if not stdout:
        return None

    try:
        response_payload = json.loads(stdout)
    except Exception:
        return None
    if not isinstance(response_payload, dict):
        return None
    if response_payload.get("error"):
        return None

    return _normalize_result_payload(response_payload, url=url)


__all__ = ["parse_web_url_with_go", "resolve_go_parser_binary"]

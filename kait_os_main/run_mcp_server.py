# 파일명: run_mcp_server.py
# KAIT AI OS MCP 서버 실행 스크립트

"""Entrypoint for KAIT MCP server."""

from __future__ import annotations

import os
from ipaddress import ip_address

from kait_os_main.config.bootstrap import load_env

# 환경변수 로드 (단일 진입점)
load_env()

from kait_os_main.mcp_tools import mcp, resolve_mcp_user_id  # noqa: E402
from kait_os_main.services.runtime import resolve_server_graceful_shutdown_timeout  # noqa: E402
from kait_os_main.startup.server_launch import run_uvicorn_server  # noqa: E402
from kait_os_main.utils.logger import get_logger  # noqa: E402

# config import 시도
try:
    from kait_os_main.core.config import config

    use_config = True
except ImportError:
    use_config = False

logger = get_logger("mcp_server")


def _is_loopback_host(host: str) -> bool:
    normalized = str(host or "").strip().lower()
    if normalized == "localhost":
        return True
    if normalized.startswith("[") and normalized.endswith("]"):
        normalized = normalized[1:-1]
    try:
        return ip_address(normalized).is_loopback
    except ValueError:
        return False


def _validate_http_exposure(host: str) -> None:
    """Keep the current configured-principal server on the local machine."""
    if not _is_loopback_host(host):
        logger.error("Blocked non-loopback KAIT MCP HTTP bind: host=%s", host)
        raise RuntimeError(
            "KAIT MCP HTTP transport may bind only to a loopback host; "
            "set MCP_HOST=127.0.0.1"
        )


def _normalize_mcp_path(path: str) -> str:
    normalized = str(path or "").strip()
    if not normalized.startswith("/") or "://" in normalized:
        raise ValueError("MCP_PATH must be an absolute URL path such as /mcp")
    return normalized


def run_mcp_server(*, transport: str = "") -> None:
    """Run MCP server in HTTP or stdio mode."""
    if use_config:
        host = config.MCP_HOST
        port = config.MCP_PORT
        path = config.MCP_PATH
        user_id = config.MCP_USER_ID
        transport_value = config.MCP_TRANSPORT
    else:
        host = os.getenv("MCP_HOST", "127.0.0.1")
        port = int(os.getenv("MCP_PORT", "8003"))
        path = os.getenv("MCP_PATH", "/mcp")
        user_id = os.getenv("MCP_USER_ID", "")
        transport_value = os.getenv("MCP_TRANSPORT", "http")

    transport = (transport or transport_value).strip().lower()
    if transport not in {"http", "stdio"}:
        logger.error("Unsupported MCP transport: %s", transport)
        raise ValueError(f"Unsupported MCP transport: {transport}")

    # Fail at startup rather than allowing the first tool call to discover a
    # missing or malformed execution principal.
    resolve_mcp_user_id(user_id)

    if transport == "http":
        path = _normalize_mcp_path(path)
        _validate_http_exposure(host)

        # HTTP 모드로 MCP 서버 실행
        # FastMCP의 내장 HTTP 앱 사용
        logger.info("Starting MCP HTTP server on %s:%s%s", host, port, path)
        shutdown_timeout = resolve_server_graceful_shutdown_timeout(reload_enabled=False)

        # FastMCP 3.x exposes an ASGI application factory. Materialize the app
        # before handing it to Uvicorn; the bound factory itself is not ASGI.
        run_uvicorn_server(
            app=mcp.http_app(path=path),
            host=host,
            port=port,
            reload=False,
            log_level="info",
            shutdown_timeout=shutdown_timeout,
            factory=False,
        )
    else:
        # Stdio 모드로 MCP 서버 실행
        mcp.run(transport="stdio")


if __name__ == "__main__":
    run_mcp_server()

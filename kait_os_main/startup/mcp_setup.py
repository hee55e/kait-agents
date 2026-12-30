from __future__ import annotations

from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version

from fastapi import FastAPI

from kait_os_main.startup.runtime_contracts import APP_VERSION


@lru_cache(maxsize=1)
def _resolve_fastmcp_version() -> str:
    try:
        return version("fastmcp")
    except PackageNotFoundError:
        return "unavailable"


def setup_mcp(app: FastAPI, logger) -> None:
    """MCP 통합 설정."""
    try:
        fastmcp_version = _resolve_fastmcp_version()
        logger.info("MCP server will run on a separate port with FastMCP %s", fastmcp_version)

        @app.get("/mcp/info")
        def get_mcp_info():
            return {
                "server_name": "KAIT AI Operating System",
                "mcp_version": f"FastMCP {fastmcp_version}",
                "master_tool": "execute_cognitive_pipeline",
                "available_tools": [
                    "execute_cognitive_pipeline",
                    "get_os_version",
                    "get_system_status",
                    "list_ai_instances",
                    "get_ai_instance_details",
                ],
                "transport": ["http", "stdio"],
                "capabilities": {
                    "progress_reporting": True,
                    "state_management": True,
                    "logging": True,
                    "real_time_monitoring": True,
                },
                "description": "Universal Gateway to KAIT AI OS Cognitive Assembly Line",
                "version": APP_VERSION,
            }

        logger.info("MCP integration completed successfully")

    except Exception as exc:
        logger.error("Failed to setup MCP: %s", exc)
        logger.warning("Continuing without MCP integration")

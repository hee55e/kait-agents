# MCP to UTCP Converter
"""
MCP 도구를 자동으로 UTCP 형식으로 변환
사용자가 MCP 서버를 연결하면 자동으로 UTCP 도구로 등록
"""

import json
import logging
from pathlib import Path
from typing import Any

from kait_os_main.core.system.path_provider import get_package_root

from .mcp_to_utcp_conversion_core import build_utcp_tool_definition

logger = logging.getLogger(__name__)


class MCPToUTCPConverter:
    """MCP 도구를 UTCP 형식으로 변환"""

    def __init__(self, utcp_dir: str | Path | None = None):
        """
        Args:
            utcp_dir: UTCP 도구를 저장할 디렉토리
        """
        self.utcp_dir = (
            Path(utcp_dir)
            if utcp_dir is not None
            else get_package_root() / "utcp" / "extensions" / "mcp"
        )

    def convert_mcp_to_utcp(
        self, mcp_server_name: str, mcp_tools: list[dict[str, Any]], mcp_config: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """
        MCP 도구 목록을 UTCP 형식으로 변환

        Args:
            mcp_server_name: MCP 서버 이름
            mcp_tools: MCP 도구 목록
            mcp_config: MCP 서버 설정

        Returns:
            UTCP 도구 정의 목록
        """
        return [
            build_utcp_tool_definition(
                mcp_server_name=mcp_server_name,
                tool=tool,
                mcp_config=mcp_config,
            )
            for tool in mcp_tools
        ]

    def save_utcp_tools(self, mcp_server_name: str, utcp_tools: list[dict[str, Any]]) -> list[str]:
        """
        UTCP 도구를 파일로 저장

        Args:
            mcp_server_name: MCP 서버 이름
            utcp_tools: UTCP 도구 정의 목록

        Returns:
            저장된 파일 경로 목록
        """
        saved_files = []
        server_dir = self.utcp_dir / mcp_server_name.replace(" ", "_").lower()
        server_dir.mkdir(parents=True, exist_ok=True)

        for tool in utcp_tools:
            # 파일명 생성
            filename = f"{tool['name']}.json"
            filepath = server_dir / filename

            # JSON 파일로 저장
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(tool, f, indent=2, ensure_ascii=False)

            saved_files.append(str(filepath))
            logger.info(f"Saved UTCP tool: {filepath}")

        # 서버 메타데이터 파일 생성
        metadata = {
            "server_name": mcp_server_name,
            "tool_count": len(utcp_tools),
            "tools": [tool["name"] for tool in utcp_tools],
            "auto_generated": True,
        }

        metadata_file = server_dir / "_metadata.json"
        with open(metadata_file, "w", encoding="utf-8") as f:
            json.dump(metadata, f, indent=2, ensure_ascii=False)

        return saved_files

    def register_with_utcp_system(self, utcp_tools: list[dict[str, Any]]):
        """
        UTCP 시스템에 도구 등록 (런타임)

        Args:
            utcp_tools: UTCP 도구 정의 목록
        """
        try:
            from kait_os_main.tools.tool_registry import set_request_custom_tools

            # 현재 요청에 대해 커스텀 도구 설정
            set_request_custom_tools(utcp_tools)
            logger.info(f"Registered {len(utcp_tools)} MCP tools with UTCP system")

        except ImportError:
            logger.warning("Could not import tool_registry, tools saved to files only")

    def auto_convert_and_register(
        self,
        mcp_server_name: str,
        mcp_tools: list[dict[str, Any]],
        mcp_config: dict[str, Any],
        save_to_file: bool = True,
        register_runtime: bool = True,
    ) -> dict[str, Any]:
        """
        MCP 도구를 자동으로 변환하고 등록

        Args:
            mcp_server_name: MCP 서버 이름
            mcp_tools: MCP 도구 목록
            mcp_config: MCP 서버 설정
            save_to_file: 파일로 저장할지 여부
            register_runtime: 런타임에 등록할지 여부

        Returns:
            변환 결과
        """
        # 1. MCP → UTCP 변환
        utcp_tools = self.convert_mcp_to_utcp(mcp_server_name, mcp_tools, mcp_config)

        result = {
            "server_name": mcp_server_name,
            "tool_count": len(utcp_tools),
            "utcp_tools": utcp_tools,
            "saved_files": [],
            "runtime_registered": False,
        }

        # 2. 파일로 저장 (선택적)
        if save_to_file:
            result["saved_files"] = self.save_utcp_tools(mcp_server_name, utcp_tools)

        # 3. 런타임 등록 (선택적)
        if register_runtime:
            self.register_with_utcp_system(utcp_tools)
            result["runtime_registered"] = True

        return result


# 사용 예시
if __name__ == "__main__":
    # MCP 도구 예시
    mcp_tools = [
        {
            "name": "read_file",
            "description": "Read a file",
            "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        }
    ]

    # MCP 서버 설정
    mcp_config = {"transport": "stdio", "command": "npx", "args": ["@modelcontextprotocol/server-filesystem", "E:/"]}

    # 변환기 생성
    converter = MCPToUTCPConverter()

    # 자동 변환 및 등록
    result = converter.auto_convert_and_register("filesystem_test", mcp_tools, mcp_config)

    print(f"Converted {result['tool_count']} tools")
    print(f"Saved to: {result['saved_files']}")

"""
MCP (Model Context Protocol) configuration settings

이 파일은 core/mcp 모듈을 래핑하여 호환성을 제공합니다.
실제 상수와 설정은 core/mcp/constants.py에서 관리됩니다.

MCP 스펙 참조: https://modelcontextprotocol.io/specification
GitHub: https://github.com/modelcontextprotocol
"""

# core/mcp에서 상수 import (단일 원천)
from kait_os_main.core.mcp import (
    MCP_CLIENT_INFO,
    MCP_DEFAULT_CAPABILITIES,
    MCP_PROTOCOL_VERSION,
    MCP_SUPPORTED_VERSIONS,
    MCPPoolConfig,
    MCPTimeout,
    create_initialize_params,
)


class MCPConfig:
    """
    MCP 프로토콜 설정 (core/mcp 래퍼)

    실제 값은 core/mcp/constants.py에서 관리됩니다.
    이 클래스는 기존 코드와의 호환성을 위해 유지됩니다.
    """

    # 프로토콜 버전 (core/mcp에서 가져옴)
    PROTOCOL_VERSION: str = MCP_PROTOCOL_VERSION
    SUPPORTED_VERSIONS: list = MCP_SUPPORTED_VERSIONS

    # 클라이언트 정보 (core/mcp에서 가져옴)
    CLIENT_NAME: str = MCP_CLIENT_INFO["name"]
    CLIENT_VERSION: str = MCP_CLIENT_INFO["version"]

    # 타임아웃 설정 (core/mcp에서 가져옴)
    DEFAULT_TIMEOUT: int = MCPTimeout.DEFAULT
    INIT_TIMEOUT: int = MCPTimeout.INITIALIZE
    HTTP_TIMEOUT: int = MCPTimeout.HTTP_REQUEST

    # 프로세스 관리 (core/mcp에서 가져옴)
    MAX_PROCESSES_PER_USER: int = MCPPoolConfig.MAX_PROCESSES_PER_USER
    PROCESS_TTL_SECONDS: int = MCPPoolConfig.PROCESS_TTL_SECONDS
    POOL_TTL_SECONDS: int = MCPPoolConfig.POOL_TTL_SECONDS
    MAX_POOLS: int = MCPPoolConfig.MAX_POOLS

    # SSE/HTTP 클라이언트 관리
    SSE_CLIENT_TTL_SECONDS: int = MCPPoolConfig.SSE_CLIENT_TTL_SECONDS
    SSE_PING_INTERVAL: int = MCPPoolConfig.SSE_PING_INTERVAL
    HTTP_CLIENT_TTL_SECONDS: int = MCPPoolConfig.HTTP_CLIENT_TTL_SECONDS
    CLEANUP_INTERVAL: int = MCPPoolConfig.CLEANUP_INTERVAL
    MAX_RECONNECT_ATTEMPTS: int = 3

    @classmethod
    def get_default_capabilities(cls) -> dict:
        """기본 클라이언트 capabilities 반환"""
        return MCP_DEFAULT_CAPABILITIES.copy()

    @classmethod
    def get_client_info(cls) -> dict:
        """클라이언트 정보 반환"""
        return MCP_CLIENT_INFO.copy()

    @classmethod
    def get_init_params(cls, extra_params: dict | None = None) -> dict:
        """initialize 요청용 파라미터 반환"""
        return create_initialize_params(extra_capabilities=extra_params)

    @classmethod
    def to_dict(cls) -> dict:
        """설정을 딕셔너리로 변환"""
        return {
            key: getattr(cls, key) for key in dir(cls) if not key.startswith("_") and not callable(getattr(cls, key))
        }


# 편의를 위한 전역 상수 (호환성)
MCP_DEFAULT_TIMEOUT = MCPConfig.DEFAULT_TIMEOUT

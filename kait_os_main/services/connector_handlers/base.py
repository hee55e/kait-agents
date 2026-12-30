"""
Connector Handler 기본 인터페이스

모든 커넥터 타입(MCP, REST, API Key 등)의 핸들러가 구현해야 하는 인터페이스.
각 핸들러는 특정 connector_type에 대한 도구 발견, 등록, 삭제 등의 로직을 담당.
"""

from abc import ABC, abstractmethod
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession


class NoConnectorToolsDiscoveredError(ValueError):
    """Tool registration was requested but discovery found nothing to register."""


class ConnectorHandler(ABC):
    """
    커넥터 타입별 핸들러 기본 클래스

    책임:
    - 도구 발견 (discover_tools)
    - 도구 등록/삭제 (register_tool, remove_tool)
    - 사용자 정의 커넥터 생성 (create_connector)
    - 커넥터 상세 조회 (get_detail)

    manifest 관리와 토큰 관리는 ConnectorRegistry가 담당.
    """

    @property
    @abstractmethod
    def connector_type(self) -> str:
        """
        이 핸들러가 처리하는 커넥터 타입

        Returns:
            "mcp", "rest", "api_key", "oauth1" 등
        """
        pass

    @abstractmethod
    async def register_tools(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> None:
        """
        커넥터의 모든 도구를 사용자에게 등록

        OAuth 인증 완료 후 호출되어 커넥터가 제공하는 도구들을
        UserTool로 저장합니다.

        Args:
            db: 데이터베이스 세션
            user_id: 사용자 ID
            connector_id: 커넥터 ID (예: "google_drive", "user-mcp-xxx")
            config: manifest 또는 사용자 정의 설정
        """
        pass

    @abstractmethod
    async def discover_tools(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """
        커넥터가 제공하는 도구 목록 조회 (등록 여부 포함)

        Args:
            db: 데이터베이스 세션
            user_id: 사용자 ID
            connector_id: 커넥터 ID
            config: manifest 또는 사용자 정의 설정

        Returns:
            도구 목록 [{"name": "...", "description": "...", "registered": bool, ...}]
        """
        pass

    @abstractmethod
    async def register_single_tool(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        tool_name: str,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        """
        단일 도구 등록

        Args:
            db: 데이터베이스 세션
            user_id: 사용자 ID
            connector_id: 커넥터 ID
            tool_name: 등록할 도구 이름
            config: manifest 또는 사용자 정의 설정

        Returns:
            등록된 도구 정보
        """
        pass

    @abstractmethod
    async def remove_tool(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        tool_name: str,
    ) -> dict[str, Any]:
        """
        등록된 도구 삭제

        Args:
            db: 데이터베이스 세션
            user_id: 사용자 ID
            connector_id: 커넥터 ID
            tool_name: 삭제할 도구 이름

        Returns:
            삭제 결과
        """
        pass

    @abstractmethod
    async def create_connector(
        self,
        db: AsyncSession,
        user_id: UUID,
        display_name: str,
        description: str | None = None,
        icon_url: str | None = None,
        **kwargs,
    ) -> dict[str, Any]:
        """
        사용자 정의 커넥터 생성

        Args:
            db: 데이터베이스 세션
            user_id: 사용자 ID
            display_name: 표시 이름
            description: 설명
            icon_url: 아이콘 URL
            **kwargs: 타입별 추가 설정 (transport, command, args 등)

        Returns:
            생성된 커넥터 정보 {"connector_id": "...", "tools": [...]}
        """
        pass

    @abstractmethod
    async def get_detail(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        """
        커넥터 상세 정보 조회

        Args:
            db: 데이터베이스 세션
            user_id: 사용자 ID
            connector_id: 커넥터 ID
            config: manifest 또는 사용자 정의 설정

        Returns:
            커넥터 상세 정보
        """
        pass

    async def update_metadata(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        display_name: str | None = None,
        description: str | None = None,
        icon_url: str | None = None,
    ) -> dict[str, Any]:
        """
        사용자 정의 커넥터 메타데이터 수정

        기본 구현은 미지원. 필요한 핸들러에서 오버라이드.

        Returns:
            수정 결과
        """
        raise NotImplementedError(f"{self.connector_type} handler does not support metadata update")

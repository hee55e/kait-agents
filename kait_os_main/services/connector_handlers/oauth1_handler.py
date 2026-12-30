"""OAuth1 Connector Handler.

Trello와 같은 OAuth1 기반 서비스를 위한 핸들러.
OAuth1 Manual 모드: 사용자가 직접 API Key와 Token을 입력
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.services.system import app_paths

from .base import ConnectorHandler

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)


class OAuth1ConnectorHandler(ConnectorHandler):
    """OAuth1 기반 커넥터 핸들러 (Manual Token 입력 방식)"""

    @property
    def connector_type(self) -> str:
        return "oauth1"

    async def discover_tools(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """OAuth1 커넥터의 도구 발견 - 템플릿 기반"""
        template = self._load_template(connector_id)
        if not template:
            logger.warning(f"No template found for OAuth1 connector: {connector_id}")
            return []

        tools = []
        for tool_def in template.get("tools", []):
            tools.append(
                {
                    "name": tool_def.get("name"),
                    "description": tool_def.get("description"),
                    "inputSchema": tool_def.get("inputs", {"type": "object", "properties": {}}),
                }
            )

        logger.info(f"Discovered {len(tools)} tools for OAuth1 connector {connector_id}")
        return tools

    async def register_tools(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        """OAuth1 커넥터의 도구 등록"""
        from kait_os_main.crud.user import crud_user_tools

        template = self._load_template(connector_id)
        if not template:
            return {"registered": 0, "skipped": 0, "errors": ["No template found"]}

        registered = 0
        skipped = 0
        errors = []

        for tool_def in template.get("tools", []):
            try:
                tool_name = tool_def.get("name")
                if not tool_name:
                    continue

                # 이미 등록된 도구인지 확인
                existing = await crud_user_tools.get_user_tool_by_name(db, user_id, tool_name)
                if existing:
                    skipped += 1
                    continue

                # UTCP 형식으로 변환
                payload = self._build_user_tool_payload(connector_id, config, template, tool_def)
                if not payload:
                    continue

                await crud_user_tools.create_user_tool(db, user_id, payload)
                registered += 1

            except Exception as e:
                logger.error(f"Failed to register tool {tool_def.get('name')}: {e}")
                errors.append(str(e))

        return {
            "registered": registered,
            "skipped": skipped,
            "errors": errors,
        }

    async def get_tools(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """OAuth1 커넥터의 도구 목록 조회"""
        from kait_os_main.crud.user import crud_user_tools

        # 등록된 도구 조회
        registered_tools = await crud_user_tools.get_user_tools(db, user_id=user_id, connector_id=connector_id)
        registered_names = {t.name for t in registered_tools}

        # 템플릿에서 전체 도구 로드
        template = self._load_template(connector_id)
        if not template:
            return []

        tools = []
        for tool_def in template.get("tools", []):
            tool_name = tool_def.get("name")
            tools.append(
                {
                    "name": tool_name,
                    "description": tool_def.get("description", ""),
                    "registered": tool_name in registered_names,
                    "input_schema": tool_def.get("inputs", {"type": "object", "properties": {}}),
                    "raw": tool_def,
                }
            )

        return tools

    async def get_detail(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        """OAuth1 커넥터 상세 정보"""
        from .registry import connector_registry

        is_connected = await connector_registry.is_connected(db, user_id, connector_id)

        detail = connector_registry._serialize_connector(
            connector_id,
            config,
            is_connected=is_connected,
            is_ready=connector_registry._is_connector_ready(config, connector_id),
        )
        detail["metadata"] = {
            "auth_type": config.get("auth_type"),
            "api_key_env": config.get("api_key_env"),
            "app_name": config.get("app_name"),
            "connector_type": config.get("connector_type"),
            "manual_setup_required": True,
        }
        return detail

    async def disconnect(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
    ) -> dict[str, Any]:
        """OAuth1 커넥터 연결 해제"""
        from kait_os_main.crud.user import crud_user_connector, crud_user_tools

        # 등록된 도구 삭제
        deleted_count = await crud_user_tools.delete_user_tools_by_connector(db, user_id, connector_id)

        # UserConnector 레코드 삭제
        try:
            await crud_user_connector.delete_connector(db, user_id, connector_id)
        except Exception as e:
            logger.warning(f"Failed to delete UserConnector record: {e}")

        return {
            "connector_id": connector_id,
            "deleted_tools": deleted_count,
            "status": "disconnected",
        }

    async def get_custom_connector(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
    ) -> dict[str, Any] | None:
        """OAuth1은 사용자 정의 커넥터를 지원하지 않음"""
        return None

    async def update_metadata(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        display_name: str | None = None,
        description: str | None = None,
        icon_url: str | None = None,
    ) -> dict[str, Any]:
        """OAuth1은 메타데이터 수정을 지원하지 않음"""
        raise NotImplementedError("OAuth1 connectors are manifest-based. Metadata cannot be modified.")

    async def create_connector(
        self,
        db: AsyncSession,
        user_id: UUID,
        display_name: str,
        description: str | None = None,
        icon_url: str | None = None,
        **kwargs,
    ) -> dict[str, Any]:
        """OAuth1은 사용자 정의 커넥터 생성을 지원하지 않음 (manifest 기반)"""
        raise NotImplementedError("OAuth1 connectors are manifest-based. Custom connector creation is not supported.")

    async def register_single_tool(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        tool_name: str,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        """단일 도구 등록"""
        from kait_os_main.crud.user import crud_user_tools

        # 이미 등록된 도구인지 확인
        existing = await crud_user_tools.get_user_tool_by_name(db, user_id, tool_name)
        if existing:
            return {"status": "already_registered", "tool_name": tool_name}

        # 템플릿에서 도구 정의 찾기
        template = self._load_template(connector_id)
        if not template:
            raise ValueError(f"Template not found for connector: {connector_id}")

        tool_def = None
        for t in template.get("tools", []):
            if t.get("name") == tool_name:
                tool_def = t
                break

        if not tool_def:
            raise ValueError(f"Tool '{tool_name}' not found in template for {connector_id}")

        payload = self._build_user_tool_payload(connector_id, config, template, tool_def)
        if not payload:
            raise ValueError(f"Failed to build tool payload for {tool_name}")

        await crud_user_tools.create_user_tool(db, user_id, payload)
        return {"status": "registered", "tool_name": tool_name}

    async def remove_tool(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        tool_name: str,
    ) -> dict[str, Any]:
        """등록된 도구 삭제"""
        from kait_os_main.crud.user import crud_user_tools

        deleted = await crud_user_tools.delete_user_tool_by_name(db, user_id, tool_name)
        if deleted:
            return {"status": "deleted", "tool_name": tool_name}
        return {"status": "not_found", "tool_name": tool_name}

    # ========================================
    # 내부 헬퍼 메서드
    # ========================================

    def _load_template(self, connector_id: str) -> dict[str, Any] | None:
        """템플릿 파일 로드"""
        template_path = (
            app_paths.get_package_root()
            / "connectors"
            / "external"
            / "rest"
            / connector_id
            / "template.json"
        )

        if not template_path.exists():
            return None

        try:
            with template_path.open("r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Failed to load template for {connector_id}: {e}")
            return None

    def _build_user_tool_payload(
        self,
        connector_id: str,
        config: dict[str, Any],
        template: dict[str, Any],
        tool_def: dict[str, Any],
    ):
        """OAuth1 도구 정의를 UTCP UserToolCreate로 변환"""
        from kait_os_main.schemas.user_tools import UserToolCreate

        tool_name = tool_def.get("name")
        if not tool_name:
            return None

        # API Key 환경변수 이름
        api_key_env = config.get("api_key_env", f"{connector_id.upper()}_API_KEY")
        token_env = f"{connector_id.upper()}_TOKEN"

        # UTCP 형식의 도구 정의 생성
        utcp_definition = {
            "name": tool_name,
            "description": tool_def.get("description", ""),
            "inputs": tool_def.get("inputs", {"type": "object", "properties": {}}),
            "tool_provider": {
                "provider_type": "http",
                "config": {
                    "base_url": template.get("base_url", ""),
                    "endpoint": tool_def.get("endpoint", ""),
                    "method": tool_def.get("method", "GET"),
                    "headers": self._build_headers(template, config, api_key_env, token_env),
                    "body_template": tool_def.get("body_template"),
                    "response_path": tool_def.get("response_path"),
                },
            },
            "metadata": {
                "connector_id": connector_id,
                "connector_type": "oauth1",
                "original_tool_name": tool_name,
                "source": "connector",
                "auto_generated": True,
            },
        }

        return UserToolCreate(
            name=tool_name,
            display_name=tool_def.get("display_name", tool_name),
            description=tool_def.get("description", ""),
            category="connector",
            definition=utcp_definition,
            tags=[connector_id, "oauth1", "connector"],
        )

    def _build_headers(
        self,
        template: dict[str, Any],
        config: dict[str, Any],
        api_key_env: str,
        token_env: str,
    ) -> dict[str, str]:
        """HTTP 헤더 구성 (OAuth1 / API Key 방식)"""
        headers = {
            "Content-Type": "application/json",
        }

        # Trello 등은 Query Parameter로 인증하므로 헤더는 최소화
        # 실제 인증은 URL에 key=...&token=... 형태로 추가됨

        # 추가 헤더
        extra_headers = template.get("headers", {})
        headers.update(extra_headers)

        return headers

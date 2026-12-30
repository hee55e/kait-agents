"""
REST Connector Handler

REST API 기반 커넥터를 위한 핸들러.
Slack, Notion, Discord 등 REST API를 사용하는 서비스 연동.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.services.connector_auth_runtime import (
    AUTH_MODE_COUPANG_HMAC,
    AUTH_MODE_STATIC_CREDENTIAL_PAIR,
    get_connector_credential_env_pair,
    get_connector_credential_fields,
    normalize_connector_auth_mode,
)
from kait_os_main.services.system import app_paths
from kait_os_main.utils.json_utils import clone_json_value

from .base import ConnectorHandler
from .public_metadata import is_strict_rest_connector, project_public_connector_metadata
from .tool_reconcile import (
    SYNC_CONFLICT,
    SYNC_REMOVED,
    SYNC_UNCHANGED,
    SYNC_UPDATED,
    attach_connector_provenance,
    classify_existing_tool,
    classify_removal_target,
    get_definition_hash,
)

if TYPE_CHECKING:
    from uuid import UUID

logger = logging.getLogger(__name__)

# 템플릿 디렉토리 경로
_TEMPLATES_PATH = app_paths.get_package_root() / "connectors" / "external" / "rest"


class RESTConnectorHandler(ConnectorHandler):
    """
    REST API 커넥터 핸들러

    manifest.json의 connector_type: "rest" 커넥터를 처리.
    템플릿 기반으로 도구를 정의하고 HTTP API를 호출.
    """

    @property
    def connector_type(self) -> str:
        return "rest"

    # ========================================
    # 템플릿 로딩
    # ========================================

    def _get_template_path(self, connector_id: str) -> Path:
        """커넥터의 템플릿 경로 반환"""
        return _TEMPLATES_PATH / connector_id / "template.json"

    def _is_explicitly_disabled_without_template(self, connector_id: str) -> bool:
        """Return whether the leaf manifest intentionally disables REST execution."""
        manifest_path = _TEMPLATES_PATH / connector_id / "manifest.json"
        if not manifest_path.exists():
            return False
        try:
            with manifest_path.open("r", encoding="utf-8") as manifest_file:
                manifest = json.load(manifest_file)
        except (OSError, json.JSONDecodeError):
            return False
        return manifest.get("is_ready") is False

    def _load_template(self, connector_id: str) -> dict[str, Any] | None:
        """커넥터 템플릿 로드"""
        template_path = self._get_template_path(connector_id)

        if not template_path.exists():
            if self._is_explicitly_disabled_without_template(connector_id):
                logger.info(
                    "REST template intentionally absent for disabled connector '%s' at %s",
                    connector_id,
                    template_path,
                )
            else:
                logger.warning("REST template not found for connector '%s' at %s", connector_id, template_path)
            return None

        try:
            with template_path.open("r", encoding="utf-8") as f:
                return json.load(f)
        except json.JSONDecodeError as exc:
            logger.error("Invalid JSON in REST template for '%s': %s", connector_id, exc)
            return None

    # ========================================
    # 핵심 메서드 - ConnectorHandler 구현
    # ========================================

    async def register_tools(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> None:
        """커넥터의 모든 도구를 사용자에게 등록"""
        from kait_os_main.crud.user import crud_user_tools

        template = self._load_template(connector_id)
        if not template:
            logger.info("No REST template for connector '%s'; skipping tool registration", connector_id)
            return

        tools_def = template.get("tools", [])
        if not tools_def:
            logger.info("No tools defined in REST template for '%s'", connector_id)
            return

        for tool_def in tools_def:
            tool_payload = self._build_user_tool_payload_from_template_entry(
                connector_id=connector_id,
                config=config,
                template=template,
                tool_def=tool_def,
            )
            if not tool_payload:
                continue

            result = await self._reconcile_tool_payload(
                db=db,
                user_id=user_id,
                connector_id=connector_id,
                tool_payload=tool_payload,
                crud_user_tools=crud_user_tools,
            )
            logger.info(
                "REST tool reconcile status=%s tool='%s' connector='%s'",
                result["status"],
                tool_payload.name,
                connector_id,
            )

    async def discover_tools(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """커넥터가 제공하는 도구 목록 조회"""
        from kait_os_main.crud.user import crud_user_tools

        template = self._load_template(connector_id)
        if not template:
            return []

        tools_def = template.get("tools", [])
        registered_tools = await crud_user_tools.get_user_tools(db, user_id, connector_id=connector_id)
        registered_names = {t.name for t in registered_tools}
        registered_by_name = {t.name: t for t in registered_tools}

        result = []
        for tool_def in tools_def:
            tool_summary = self._build_tool_summary_from_template_entry(
                connector_id=connector_id,
                config=config,
                tool_def=tool_def,
                registered_names=registered_names,
            )
            if tool_summary:
                existing_tool = registered_by_name.get(tool_summary.get("name"))
                if existing_tool:
                    tool_summary["definition_hash"] = get_definition_hash(
                        getattr(existing_tool, "definition", None)
                    )
                    tool_summary["sync_status"] = "registered"
                else:
                    tool_summary["sync_status"] = "unregistered"
                result.append(tool_summary)

        return result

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

        template = self._load_template(connector_id)
        if not template:
            raise ValueError(f"No REST template for connector '{connector_id}'")

        tools_def = template.get("tools", [])
        tool_def = self._find_template_tool_entry(tools_def, tool_name)

        if not tool_def:
            raise ValueError(f"Tool '{tool_name}' not found in REST template for '{connector_id}'")

        tool_payload = self._build_user_tool_payload_from_template_entry(
            connector_id=connector_id,
            config=config,
            template=template,
            tool_def=tool_def,
        )
        if not tool_payload:
            raise ValueError(f"Failed to build REST connector tool payload for '{tool_name}'")

        result = await self._reconcile_tool_payload(
            db=db,
            user_id=user_id,
            connector_id=connector_id,
            tool_payload=tool_payload,
            crud_user_tools=crud_user_tools,
        )
        if result["status"] == SYNC_CONFLICT:
            return result
        result["status"] = {
            "created": "registered",
            SYNC_UPDATED: "updated",
            SYNC_UNCHANGED: "already_registered",
        }.get(result["status"], result["status"])
        return result

    async def remove_tool(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        tool_name: str,
    ) -> dict[str, Any]:
        """등록된 도구 삭제"""
        from kait_os_main.crud.user import crud_user_tools

        existing = await crud_user_tools.get_user_tool_by_name(db, user_id, tool_name)
        if not existing:
            raise ValueError(f"Tool '{tool_name}' not found")

        removal_status = classify_removal_target(
            existing=existing,
            connector_id=connector_id,
            connector_type="rest",
            original_tool_name=tool_name,
        )
        if removal_status == SYNC_CONFLICT:
            raise ValueError(f"Tool '{tool_name}' does not belong to connector '{connector_id}'")

        await crud_user_tools.delete_user_tool(db, user_id, existing.tool_id)

        return {
            "status": SYNC_REMOVED,
            "tool_id": str(existing.tool_id),
            "tool_name": tool_name,
            "definition_hash": get_definition_hash(existing.definition),
        }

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
        REST 커넥터는 manifest 기반이므로 사용자 정의 생성을 지원하지 않음.
        OAuth 인증 후 자동으로 연결됨.
        """
        raise NotImplementedError(
            "REST connectors are manifest-based. Use OAuth flow to connect instead of direct creation."
        )

    async def get_detail(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        """커넥터 상세 정보 조회"""
        from .registry import connector_registry

        is_connected = await connector_registry.is_connected(db, user_id, connector_id)
        template = self._load_template(connector_id)
        tools_count = len(template.get("tools", [])) if template else 0
        detail = connector_registry._serialize_connector(
            connector_id,
            config,
            is_connected=is_connected,
            is_ready=template is not None,
        )

        metadata = project_public_connector_metadata(config)
        metadata.update(
            {
                "connector_type": config.get("connector_type", "rest"),
                "auth_modes": detail.get("available_auth_modes", []),
                "tools_available": tools_count,
            }
        )
        if is_strict_rest_connector(config):
            metadata["scopes"] = config.get("scopes", [])
        else:
            metadata.update(
                {
                    "authorization_url": config.get("authorization_url"),
                    "token_url": config.get("token_url"),
                    "scopes": config.get("scopes", []),
                }
            )
        if template and template.get("base_url"):
            metadata["base_url"] = template.get("base_url")

        detail["metadata"] = metadata
        return detail

    async def get_custom_connector(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
    ) -> dict[str, Any] | None:
        """REST는 사용자 정의 커넥터를 지원하지 않음"""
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
        """REST는 메타데이터 수정을 지원하지 않음 (manifest 기반)"""
        raise NotImplementedError("REST connectors are manifest-based. Metadata cannot be modified.")

    async def _reconcile_tool_payload(
        self,
        *,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        tool_payload: Any,
        crud_user_tools: Any,
    ) -> dict[str, Any]:
        """Create/update/no-op/conflict a generated REST tool by exact provenance."""
        from kait_os_main.schemas.user_tools import UserToolUpdate

        existing = await crud_user_tools.get_user_tool_by_name(db, user_id, tool_payload.name)
        desired_hash = get_definition_hash(tool_payload.definition)
        if not existing:
            created = await crud_user_tools.create_user_tool(db, user_id, tool_payload)
            return {
                "status": "created",
                "tool_id": str(created.tool_id),
                "tool_name": tool_payload.name,
                "definition_hash": desired_hash,
            }

        classification = classify_existing_tool(
            existing=existing,
            connector_id=connector_id,
            desired_definition=tool_payload.definition,
        )
        if classification == SYNC_CONFLICT:
            return {
                "status": SYNC_CONFLICT,
                "tool_id": str(existing.tool_id),
                "tool_name": tool_payload.name,
                "definition_hash": desired_hash,
                "message": "Existing tool is not owned by this connector definition",
            }
        if classification == SYNC_UNCHANGED:
            return {
                "status": SYNC_UNCHANGED,
                "tool_id": str(existing.tool_id),
                "tool_name": tool_payload.name,
                "definition_hash": desired_hash,
            }

        await crud_user_tools.update_user_tool(
            db,
            user_id,
            existing.tool_id,
            UserToolUpdate(
                display_name=tool_payload.display_name,
                description=tool_payload.description,
                category=tool_payload.category,
                icon_url=tool_payload.icon_url,
                definition=tool_payload.definition,
                tags=tool_payload.tags,
                output_type=tool_payload.output_type,
                slot_config=tool_payload.slot_config,
            ),
        )
        return {
            "status": SYNC_UPDATED,
            "tool_id": str(existing.tool_id),
            "tool_name": tool_payload.name,
            "definition_hash": desired_hash,
        }

    # ========================================
    # 내부 헬퍼 메서드
    # ========================================

    @staticmethod
    def _normalize_template_tool_name(tool_def: Any) -> str:
        if isinstance(tool_def, str):
            return tool_def.strip()
        if isinstance(tool_def, dict):
            return str(tool_def.get("name") or "").strip()
        return ""

    def _find_template_tool_entry(self, tools_def: Any, tool_name: str) -> Any | None:
        requested = str(tool_name or "").strip()
        if not requested or not isinstance(tools_def, list):
            return None
        return next(
            (entry for entry in tools_def if self._normalize_template_tool_name(entry) == requested),
            None,
        )

    def _load_system_tool_manual(self, tool_name: str) -> dict[str, Any] | None:
        try:
            from kait_os_main.tools.tool_registry import get_utcp_manual

            manual = get_utcp_manual(tool_name, enforce_policy=False)
            return manual if isinstance(manual, dict) else None
        except Exception as exc:
            logger.warning("Failed to load system UTCP manual for REST connector tool ref '%s': %s", tool_name, exc)
            return None

    def _build_system_tool_ref_payload(
        self,
        connector_id: str,
        config: dict[str, Any],
        tool_name: str,
    ):
        from kait_os_main.schemas.user_tools import UserToolCreate

        manual = self._load_system_tool_manual(tool_name)
        if not manual:
            logger.warning("REST connector '%s' references missing system UTCP tool '%s'", connector_id, tool_name)
            return None

        # System UTCP manuals are loaded from JSON and then mutated for the
        # connector binding, so clone the JSON-shaped definition at this boundary.
        definition = clone_json_value(manual)
        definition["name"] = tool_name

        metadata = definition.get("metadata") if isinstance(definition.get("metadata"), dict) else {}
        metadata = dict(metadata)
        metadata.update(
            {
                "connector_id": connector_id,
                "connector_type": "rest",
                "original_tool_name": tool_name,
                "source": "connector",
                "auto_generated": True,
                "system_tool_ref": True,
            }
        )
        if config.get("display_name"):
            metadata.setdefault("connector_display_name", config.get("display_name"))
        definition["metadata"] = metadata

        attach_connector_provenance(
            definition,
            connector_id=connector_id,
            connector_type="rest",
            original_tool_name=tool_name,
        )

        env_keys: list[str] = []
        for candidate in (definition.get("env_keys"),):
            if isinstance(candidate, list):
                for item in candidate:
                    if isinstance(item, str):
                        normalized = item.strip()
                        if normalized and normalized not in env_keys:
                            env_keys.append(normalized)
        token_env = config.get("token_env")
        if isinstance(token_env, str) and token_env.strip():
            normalized_token_env = token_env.strip()
            if normalized_token_env not in env_keys:
                env_keys.append(normalized_token_env)
        if env_keys:
            definition["env_keys"] = env_keys

        tags: list[str] = [connector_id, "rest", "connector", "system_tool_ref"]
        raw_tags = metadata.get("tags")
        if isinstance(raw_tags, list):
            for tag in raw_tags:
                if isinstance(tag, str) and tag and tag not in tags:
                    tags.append(tag)

        return UserToolCreate(
            name=tool_name,
            display_name=str(manual.get("display_name") or tool_name),
            description=str(manual.get("description") or ""),
            category="connector",
            icon_url=manual.get("icon_url") if isinstance(manual.get("icon_url"), str) else None,
            definition=definition,
            tags=tags,
        )

    def _build_user_tool_payload_from_template_entry(
        self,
        connector_id: str,
        config: dict[str, Any],
        template: dict[str, Any],
        tool_def: Any,
    ):
        if isinstance(tool_def, str):
            tool_name = tool_def.strip()
            return self._build_system_tool_ref_payload(connector_id, config, tool_name) if tool_name else None
        if isinstance(tool_def, dict):
            return self._build_user_tool_payload(
                connector_id=connector_id,
                config=config,
                template=template,
                tool_def=tool_def,
            )
        logger.warning("Unsupported REST connector tool definition type for '%s': %s", connector_id, type(tool_def).__name__)
        return None

    def _build_tool_summary_from_template_entry(
        self,
        connector_id: str,
        config: dict[str, Any],
        tool_def: Any,
        registered_names: set[str],
    ) -> dict[str, Any] | None:
        tool_name = self._normalize_template_tool_name(tool_def)
        if not tool_name:
            logger.warning("REST connector '%s' has a tool entry without a name", connector_id)
            return None

        if isinstance(tool_def, str):
            manual = self._load_system_tool_manual(tool_name)
            if not manual:
                return {
                    "name": tool_name,
                    "toolName": tool_name,
                    "canonicalName": tool_name,
                    "utcpName": tool_name,
                    "description": "",
                    "inputSchema": {"type": "object", "properties": {}},
                    "registered": tool_name in registered_names,
                    "connector_id": connector_id,
                    "connector_type": "rest",
                    "raw": {"registration_mode": "system_tool_ref", "missing_manual": True},
                }
            return {
                "name": tool_name,
                "toolName": tool_name,
                "canonicalName": tool_name,
                "utcpName": tool_name,
                "description": manual.get("description", ""),
                "inputSchema": manual.get("inputs", {"type": "object", "properties": {}}),
                "registered": tool_name in registered_names,
                "connector_id": connector_id,
                "connector_type": "rest",
                "connector_display_name": config.get("display_name"),
                "raw": {
                    "registration_mode": "system_tool_ref",
                    "manual_name": manual.get("name", tool_name),
                    "metadata": manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {},
                },
            }

        if not isinstance(tool_def, dict):
            logger.warning("Unsupported REST connector tool definition type for '%s': %s", connector_id, type(tool_def).__name__)
            return None

        return {
            "name": tool_name,
            "description": tool_def.get("description", ""),
            "inputSchema": tool_def.get("inputs", {"type": "object", "properties": {}}),
            "registered": tool_name in registered_names,
            "connector_id": connector_id,
            "connector_type": "rest",
        }

    def _build_user_tool_payload(
        self,
        connector_id: str,
        config: dict[str, Any],
        template: dict[str, Any],
        tool_def: dict[str, Any],
    ):
        """REST 도구 정의를 UTCP UserToolCreate로 변환"""
        from kait_os_main.schemas.user_tools import UserToolCreate

        tool_name = tool_def.get("name")
        if not tool_name:
            logger.warning("Tool definition missing 'name' field")
            return None

        base_url = str(template.get("base_url") or "").rstrip("/")
        endpoint = str(tool_def.get("endpoint") or "").strip()
        if endpoint.startswith(("http://", "https://")):
            url_template = endpoint
        else:
            if not endpoint.startswith("/"):
                endpoint = f"/{endpoint}" if endpoint else ""
            url_template = f"{base_url}{endpoint}"

        provider_config: dict[str, Any] = {
            "provider_type": "http",
            "url_template": url_template,
            "http_method": tool_def.get("method", "GET"),
            "headers": self._build_headers(template, config, tool_def),
        }

        if tool_def.get("body_template") is not None:
            provider_config["body_template"] = tool_def.get("body_template")
        if tool_def.get("response_path") is not None:
            provider_config["response_path"] = tool_def.get("response_path")

        strict_contract = is_strict_rest_connector(config) and template.get("contract_version") == 1
        safety_contract = clone_json_value(tool_def.get("safety")) if isinstance(tool_def.get("safety"), dict) else None
        output_contract = clone_json_value(tool_def.get("output")) if isinstance(tool_def.get("output"), dict) else None
        error_contract = clone_json_value(tool_def.get("error")) if isinstance(tool_def.get("error"), dict) else None
        pagination_contract = (
            clone_json_value(tool_def.get("pagination")) if isinstance(tool_def.get("pagination"), dict) else None
        )
        if strict_contract:
            provider_config["strict_contract_version"] = 1
            provider_config["allowed_origins"] = clone_json_value(template.get("allowed_origins", []))
            provider_config["output_contract"] = output_contract
            provider_config["error_contract"] = error_contract
            provider_config["pagination_contract"] = pagination_contract
            if output_contract and output_contract.get("mode") == "extract":
                provider_config["response_path"] = output_contract.get("response_path")
            if error_contract and error_contract.get("mode") == "json_contract":
                provider_config["json_error_contract"] = clone_json_value(error_contract.get("json_error_contract"))

        # Template-level + tool-level HTTP options passthrough (tool-level 우선)
        passthrough_keys = (
            "query",
            "query_params",
            "query_param_serializers",
            "payload",
            "content_type",
            "body_preprocessor",
            "multipart_file_fields",
            "async_operation",
            "treat_ok_false_as_error",
            "error_status_map",
            "api_error_hints",
            "authorization_strategy",
            "query_order",
            "omit_body",
        )
        for key in passthrough_keys:
            if key in tool_def:
                provider_config[key] = tool_def.get(key)
            elif key in template:
                provider_config[key] = template.get(key)

        env_keys: list[str] = []
        for candidate in (
            tool_def.get("env_keys"),
            template.get("env_keys"),
        ):
            if isinstance(candidate, list):
                for item in candidate:
                    if isinstance(item, str):
                        normalized = item.strip()
                        if normalized and normalized not in env_keys:
                            env_keys.append(normalized)
        token_env = config.get("token_env")
        if isinstance(token_env, str) and token_env.strip():
            normalized_token_env = token_env.strip()
            if normalized_token_env not in env_keys:
                env_keys.append(normalized_token_env)

        auth_mode = normalize_connector_auth_mode(config.get("auth_type"), config.get("connector_type"))
        if auth_mode == AUTH_MODE_STATIC_CREDENTIAL_PAIR:
            client_id_env, client_secret_env = get_connector_credential_env_pair(
                config,
                allow_legacy_fields=False,
            )
            for credential_env_key in (client_id_env, client_secret_env):
                if credential_env_key and credential_env_key not in env_keys:
                    env_keys.append(credential_env_key)
        elif auth_mode == AUTH_MODE_COUPANG_HMAC:
            provider_config["authorization_strategy"] = "coupang_cea_hmac"
            for field in get_connector_credential_fields(config):
                credential_env_key = str(field.get("env") or "").strip()
                if credential_env_key and credential_env_key not in env_keys:
                    env_keys.append(credential_env_key)

        # UTCP 형식의 도구 정의 생성
        tool_metadata: dict[str, Any] = {
            "connector_id": connector_id,
            "connector_type": "rest",
            "original_tool_name": tool_name,
            "source": "connector",
            "auto_generated": True,
        }
        if strict_contract:
            tool_metadata.update(
                {
                    "rest_api_contract_version": 1,
                    "schema_validation_mode": "strict",
                    "risk_level": safety_contract.get("risk_level") if safety_contract else None,
                    "effect": safety_contract.get("effect") if safety_contract else None,
                    "requires_confirmation": safety_contract.get("requires_confirmation") if safety_contract else None,
                    "idempotency": safety_contract.get("idempotency") if safety_contract else None,
                    "audit_receipt": safety_contract.get("audit_receipt") if safety_contract else None,
                    "output_contract": output_contract,
                    "error_contract": error_contract,
                    "pagination_contract": pagination_contract,
                }
            )

        utcp_definition = {
            "name": tool_name,
            "description": tool_def.get("description", ""),
            "inputs": tool_def.get("inputs", {"type": "object", "properties": {}}),
            "tool_provider": provider_config,
            "metadata": tool_metadata,
        }
        if env_keys:
            utcp_definition["env_keys"] = env_keys

        attach_connector_provenance(
            utcp_definition,
            connector_id=connector_id,
            connector_type="rest",
            original_tool_name=tool_name,
        )

        return UserToolCreate(
            name=tool_name,
            display_name=tool_def.get("display_name", tool_name),
            description=tool_def.get("description", ""),
            category="connector",
            definition=utcp_definition,
            tags=[connector_id, "rest", "connector"],
        )

    def _build_headers(
        self,
        template: dict[str, Any],
        config: dict[str, Any],
        tool_def: dict[str, Any] | None = None,
    ) -> dict[str, str]:
        """HTTP 헤더 구성"""
        headers = {
            "Content-Type": "application/json",
        }

        authorization_strategy = str(
            template.get("authorization_strategy") or "bearer_access_token"
        ).strip().lower()
        if authorization_strategy == "none":
            # Static credential pairs and other fixed-header schemes author the
            # complete secret placeholders in template headers. Never synthesize
            # an Authorization/Bearer header for this strategy.
            headers = {}
        elif authorization_strategy == "coupang_cea_hmac":
            # Credential and Authorization injection belongs exclusively to the
            # exact-byte Coupang send boundary in HTTPHandler.
            headers = {}
        elif authorization_strategy == "bearer_access_token":
            auth_header = template.get("auth_header", "Authorization")
            auth_prefix = template.get("auth_prefix", "Bearer ")
            headers[auth_header] = f"{auth_prefix}${{ACCESS_TOKEN}}"

        else:
            raise ValueError(f"Unsupported REST authorization strategy: {authorization_strategy}")

        # 추가 헤더
        extra_headers = template.get("headers", {})
        headers.update(extra_headers)
        tool_headers = tool_def.get("headers", {}) if isinstance(tool_def, dict) else {}
        if isinstance(tool_headers, dict):
            headers.update(tool_headers)

        return headers

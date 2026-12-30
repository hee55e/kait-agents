"""
AI Instance Creator Handler

목표:
- 현재 실행 컨텍스트의 user_id 범위에서 새 AI 인스턴스를 생성
- 이름(name), 카테고리(category), 설명(description), 목적(purpose)을 입력으로 사용
- AI 인스턴스 생성 후 Organic Sync/Memory indexing까지 일관되게 처리
- 단일 도구(operation=create)에서 생성 경계를 명확히 유지
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID


from kait_os_main.contracts.ai_profile_limits import (
    AI_PROFILE_CATEGORY_MAX_LENGTH,
    AI_PROFILE_DESCRIPTION_MAX_LENGTH,
    AI_PROFILE_NAME_MAX_LENGTH,
    AI_PROFILE_PURPOSE_MAX_LENGTH,
)
from kait_os_main.core.common.state_emitter import StateEmitter, get_global_channel
from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.memory import enqueue_ai_instance_indexing
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.schemas.cognitive_architecture import AIInstanceCreate
from kait_os_main.tools.handlers.ai_builder.ai_manager_policy import enforce_ai_manager_action_policy
from kait_os_main.tools.handlers.ai_builder.shared import RuntimeContextMixin
from kait_os_main.tools.handlers.base import BaseHandler, HandlerContext

logger = logging.getLogger(__name__)


class AiInstanceCreatorHandler(RuntimeContextMixin, BaseHandler):
    """현재 실행 컨텍스트의 사용자 범위에서 새 AI 인스턴스를 생성하는 핸들러."""

    PROVIDER_TYPES: set[str] = {"ai_instance_creator"}
    CATEGORY: str = "context"
    REQUIRED_EXTRAS: set[str] = set()

    async def execute(
        self, provider: dict[str, Any], args: dict[str, Any], manual: dict[str, Any], context: HandlerContext
    ) -> str:
        del provider, manual

        operation = self._resolve_operation(args)
        if operation != "create":
            return self._error("operation은 create만 허용됩니다.", "invalid_operation")

        ctx = self._get_context_with_fallback(context)
        request_db = ctx.get("db")
        if request_db is None:
            return self._error("데이터베이스 세션이 필요합니다.", "missing_db")

        user_id = coerce_uuid(ctx.get("user_id"))
        if user_id is None:
            return self._error("유효한 user_id 컨텍스트가 필요합니다.", "missing_user_id")

        _config, policy_error = await enforce_ai_manager_action_policy(
            action="ai_create",
            args=args,
            context=ctx,
            tool_name="ai_create",
        )
        if policy_error is not None:
            return self._error(policy_error["error"], policy_error["error_code"])

        db = request_db
        try:
            payload = self._build_create_payload(args)
            instance_data = AIInstanceCreate(**payload)
            ai_instance = await crud_cognitive_architecture.create_ai_instance(
                db=db,
                user_id=user_id,
                ai_data=instance_data,
            )
            # CRUD has flushed/refreshed this row. Snapshot its verified identity
            # and JSON-safe receipt before commit can expire ORM attributes.
            created_id = coerce_uuid(ai_instance.ai_instance_id)
            if created_id is None:
                raise ValueError("Created AI instance has no valid identifier.")
            receipt = self._to_ai_instance_payload(ai_instance)
            receipt["ai_instance_id"] = str(created_id)
            receipt = json.loads(json.dumps(receipt, ensure_ascii=False))
            await db.commit()
        except Exception as e:
            error_code = "invalid_request" if isinstance(e, ValueError) else "internal_error"
            if error_code == "internal_error":
                logger.error("[AiInstanceCreator] create failed: %s", e, exc_info=True)
            try:
                await db.rollback()
            except Exception as rollback_error:
                return self._error(
                    f"{e}; transaction rollback failed: {rollback_error}",
                    "transaction_rollback_failed",
                )
            return self._error(str(e), error_code)

        # A successful commit is irreversible here. Optional readback/projection
        # and delivery failures must not be reported as failed creation.
        warnings: list[str] = []
        refreshed = False
        try:
            await db.refresh(ai_instance)
            refreshed = True
        except Exception:
            logger.warning("[AiInstanceCreator] post-commit refresh failed", exc_info=True)
            warnings.append("AI creation committed; refresh failed; returning pre-commit receipt.")

        if refreshed:
            try:
                projection = self._to_ai_instance_payload(ai_instance)
                if coerce_uuid(projection.get("ai_instance_id")) != created_id:
                    raise ValueError("Refreshed AI identity differs from committed receipt.")
                projection["ai_instance_id"] = str(created_id)
                receipt = json.loads(json.dumps(projection, ensure_ascii=False))
            except Exception:
                refreshed = False
                logger.warning("[AiInstanceCreator] post-commit projection failed", exc_info=True)
                warnings.append("AI creation committed; projection failed; returning pre-commit receipt.")

        try:
            await enqueue_ai_instance_indexing(created_id, "upsert")
        except Exception:
            logger.warning("[AiInstanceCreator] post-commit indexing failed", exc_info=True)
            warnings.append("AI creation committed; indexing delivery failed.")
        if refreshed:
            try:
                await self._emit_created_event(user_id=user_id, ai_instance=ai_instance)
            except Exception:
                logger.warning("[AiInstanceCreator] post-commit event delivery failed", exc_info=True)
                warnings.append("AI creation committed; event delivery failed.")
        else:
            warnings.append("AI creation committed; event delivery skipped because readback was not verified.")

        return self._ok({
            "operation": "create",
            "ai_instance": receipt,
            **({"warnings": warnings} if warnings else {}),
        })

    def _build_create_payload(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_name = args.get("name")
        if raw_name is None:
            raise ValueError("name은 필수입니다.")
        name = str(raw_name).strip()
        if not name:
            raise ValueError("name은 비어 있을 수 없습니다.")
        if len(name) > AI_PROFILE_NAME_MAX_LENGTH:
            raise ValueError(f"name 길이는 {AI_PROFILE_NAME_MAX_LENGTH}자를 초과할 수 없습니다.")

        raw_category = args.get("category")
        category = str(raw_category).strip() if raw_category is not None else "_uncategorized"
        if not category:
            category = "_uncategorized"
        if len(category) > AI_PROFILE_CATEGORY_MAX_LENGTH:
            raise ValueError(f"category 길이는 {AI_PROFILE_CATEGORY_MAX_LENGTH}자를 초과할 수 없습니다.")

        raw_description = args.get("description")
        if raw_description is None:
            description = None
        else:
            description = str(raw_description).strip()
            if not description:
                description = None
            elif len(description) > AI_PROFILE_DESCRIPTION_MAX_LENGTH:
                raise ValueError(f"description 길이는 {AI_PROFILE_DESCRIPTION_MAX_LENGTH}자를 초과할 수 없습니다.")

        raw_purpose = args.get("purpose")
        if raw_purpose is None:
            purpose = None
        else:
            purpose = str(raw_purpose).strip()
            if not purpose:
                purpose = None
            elif len(purpose) > AI_PROFILE_PURPOSE_MAX_LENGTH:
                raise ValueError(f"purpose 길이는 {AI_PROFILE_PURPOSE_MAX_LENGTH}자를 초과할 수 없습니다.")

        payload: dict[str, Any] = {
            "name": name,
            "category": category,
        }
        if description is not None:
            payload["description"] = description
        if purpose is not None:
            payload["purpose"] = purpose
        return payload

    async def _emit_created_event(self, *, user_id: UUID, ai_instance: Any) -> None:
        channel = get_global_channel()
        if not channel:
            return
        try:
            emitter = StateEmitter(user_id=str(user_id), global_channel=channel)
            await emitter.emit_ai_instance_event(
                action="created",
                ai_instance_id=str(ai_instance.ai_instance_id),
                data={
                    "resource_id": str(ai_instance.ai_instance_id),
                    "name": ai_instance.name,
                    "description": ai_instance.description,
                    "purpose": getattr(ai_instance, "purpose", None),
                    "profile_image_url": getattr(ai_instance, "profile_image_url", None),
                    "category": ai_instance.category,
                },
            )
        except Exception as e:  # pragma: no cover - defensive
            logger.warning("[AiInstanceCreator] failed to emit ai_instance created event: %s", e)

    @staticmethod
    def _to_ai_instance_payload(ai_instance: Any) -> dict[str, Any]:
        created_at = getattr(ai_instance, "created_at", None)
        updated_at = getattr(ai_instance, "updated_at", None)
        return {
            "ai_instance_id": str(getattr(ai_instance, "ai_instance_id", "")),
            "name": getattr(ai_instance, "name", "") or "",
            "description": getattr(ai_instance, "description", None),
            "purpose": getattr(ai_instance, "purpose", None),
            "category": getattr(ai_instance, "category", "_uncategorized"),
            "created_at": created_at.isoformat() if created_at else None,
            "updated_at": updated_at.isoformat() if updated_at else None,
        }

    @staticmethod
    def _ok(payload: dict[str, Any]) -> str:
        return json.dumps({"success": True, **payload}, ensure_ascii=False)

    @staticmethod
    def _error(message: str, code: str) -> str:
        return json.dumps({"success": False, "error": message, "error_code": code}, ensure_ascii=False)

    @staticmethod
    def _resolve_operation(args: dict[str, Any]) -> str:
        raw_operation = args.get("operation")
        if raw_operation is not None and str(raw_operation).strip():
            return str(raw_operation).strip().lower()
        return "create"

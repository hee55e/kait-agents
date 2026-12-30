"""
AI Profile Manager Handler

목표:
- 현재 실행 컨텍스트의 "자기" AI 인스턴스 프로필(name/description/purpose/category/profile_image_url)만 조작
- ai_profile 필터가 perception_pipeline에 활성화된 경우에만 동작
- 단일 도구(operation=read/update)에서 열람/수정을 일관되게 처리
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.contracts.ai_profile_limits import (
    AI_PROFILE_DESCRIPTION_MAX_LENGTH,
    AI_PROFILE_NAME_MAX_LENGTH,
    AI_PROFILE_PURPOSE_MAX_LENGTH,
)
from kait_os_main.contracts.intelligence_taxonomy import normalize_category_path
from kait_os_main.core.common.state_emitter import StateEmitter, get_global_channel
from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.config import Config as CoreConfig
from kait_os_main.core.execution.components.filter_checker import FilterChecker
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.modules.image_manager.services.storage import StorageService
from kait_os_main.schemas.cognitive_architecture import AIInstanceUpdate
from kait_os_main.schemas.profile_image import (
    sanitize_profile_image_url_output,
    validate_profile_image_url_input,
)
from kait_os_main.tools.handlers.ai_builder.ai_manager_policy import enforce_ai_manager_action_policy
from kait_os_main.tools.handlers.ai_builder.shared import RuntimeContextMixin
from kait_os_main.tools.handlers.base import BaseHandler, HandlerContext

logger = logging.getLogger(__name__)

_IMAGE_SEARCH_ASSET_ID_PATTERN = re.compile(r"(?:^|/)api/v1/image-search/assets/([0-9a-fA-F-]+)$")
_ALLOWED_PROFILE_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".svg", ".gif", ".webp"}
_PROFILE_IMAGE_NOOP_KEYS = {"reason", "note", "message", "explanation", "unchanged", "no_change", "keep", "skip"}
_PROFILE_UPDATE_FIELD_NAMES = {"name", "description", "purpose", "category", "profile_image_url", "patches"}
_PROFILE_PATCHABLE_TEXT_FIELDS = {"name", "description", "purpose"}
_PROFILE_PATCH_OPS = {"replace", "append", "prepend", "remove", "insert_before", "insert_after"}


class AiProfileManagerHandler(RuntimeContextMixin, BaseHandler):
    """
    현재 실행 컨텍스트의 AI 프로필을 열람/수정하는 핸들러.
    """

    PROVIDER_TYPES: set[str] = {"ai_profile_manager"}
    CATEGORY: str = "context"
    REQUIRED_EXTRAS: set[str] = set()

    async def execute(
        self, provider: dict[str, Any], args: dict[str, Any], manual: dict[str, Any], context: HandlerContext
    ) -> str:
        operation = self._resolve_operation(args)
        if operation not in {"read", "update"}:
            return self._error("operation은 read 또는 update만 허용됩니다.", "invalid_operation")

        ctx = self._get_context_with_fallback(context)
        request_db = ctx.get("db")
        if request_db is None:
            return self._error("데이터베이스 세션이 필요합니다.", "missing_db")

        user_id = coerce_uuid(ctx.get("user_id"))
        if user_id is None:
            return self._error("유효한 user_id 컨텍스트가 필요합니다.", "missing_user_id")

        _config, policy_error = await enforce_ai_manager_action_policy(
            action=f"ai_profile_{operation}",
            args=args,
            context=ctx,
            tool_name="ai_profile",
        )
        if policy_error is not None:
            return self._error(policy_error["error"], policy_error["error_code"])

        db = request_db
        runtime_ctx = dict(ctx)
        runtime_ctx["db"] = db

        processor, processor_err = await self._resolve_active_processor(runtime_ctx, user_id)
        if processor_err:
            return self._error(processor_err, "processor_not_available")

        checker = FilterChecker(db)
        has_ai_profile_filter = await checker.check_filter_enabled(processor, "ai_profile")
        if not has_ai_profile_filter:
            return self._error(
                "현재 활성 프로세서에 ai_profile 필터가 비활성화되어 있어 ai_profile 도구를 사용할 수 없습니다.",
                "ai_profile_filter_disabled",
            )

        ai_instance, ai_instance_err, ai_instance_code = await self._resolve_active_ai_instance(
            ctx=runtime_ctx,
            args=args,
            db=db,
            user_id=user_id,
        )
        if ai_instance_err:
            return self._error(ai_instance_err, ai_instance_code or "ai_instance_not_available")

        try:
            if operation == "read":
                return self._ok(
                    {
                        "operation": "read",
                        "profile": self._to_profile_payload(
                            ai_instance=ai_instance,
                            processor=processor,
                            filter_enabled=True,
                        ),
                    }
                )

            return await self._update_profile(
                args=args,
                db=db,
                ai_instance=ai_instance,
                processor=processor,
                user_id=user_id,
            )
        except Exception as e:
            logger.error("[AiProfileManager] operation '%s' failed: %s", operation, e, exc_info=True)
            try:
                await db.rollback()
            except Exception as rollback_error:
                return self._error(
                    f"{e}; transaction rollback failed: {rollback_error}",
                    "transaction_rollback_failed",
                )
            return self._error(str(e), "internal_error")

    async def _update_profile(self, args: dict[str, Any], db, ai_instance, processor, user_id: UUID) -> str:
        has_name = "name" in args
        has_description = "description" in args
        has_purpose = "purpose" in args
        has_category = "category" in args
        has_profile_image_url = "profile_image_url" in args
        has_patches = "patches" in args

        if not has_name and not has_description and not has_purpose and not has_category and not has_profile_image_url and not has_patches:
            return self._error(
                "update에는 name, description, purpose, category, profile_image_url, patches 중 하나 이상이 필요합니다.",
                "missing_update_fields",
            )

        update_fields: dict[str, Any] = {}

        if has_patches:
            patches_value = args.get("patches")
            if not isinstance(patches_value, list) or not patches_value:
                return self._error("patches는 비어있지 않은 배열이어야 합니다.", "invalid_patches")
            direct_text_fields = [field for field in _PROFILE_PATCHABLE_TEXT_FIELDS if field in args]
            if direct_text_fields:
                return self._error(
                    "patches와 직접 텍스트 필드(name/description/purpose)는 동시에 지정할 수 없습니다.",
                    "patch_field_conflict",
                )
            patched_fields, patch_error = self._apply_profile_patches(ai_instance=ai_instance, patches=patches_value)
            if patch_error is not None:
                return self._error(patch_error["message"], patch_error["code"])
            update_fields.update(patched_fields)

        if has_name:
            raw_name = args.get("name")
            if raw_name is None:
                return self._error("name은 null일 수 없습니다.", "invalid_name")
            name = str(raw_name).strip()
            if not name:
                return self._error("name은 비어 있을 수 없습니다.", "invalid_name")
            if len(name) > AI_PROFILE_NAME_MAX_LENGTH:
                return self._error(
                    f"name 길이는 {AI_PROFILE_NAME_MAX_LENGTH}자를 초과할 수 없습니다.",
                    "name_too_long",
                )
            update_fields["name"] = name

        if has_description:
            raw_description = args.get("description")
            if raw_description is None:
                description = None
            else:
                description = str(raw_description).strip()
                if len(description) > AI_PROFILE_DESCRIPTION_MAX_LENGTH:
                    return self._error(
                        f"description 길이는 {AI_PROFILE_DESCRIPTION_MAX_LENGTH}자를 초과할 수 없습니다.",
                        "description_too_long",
                    )
                if description == "":
                    description = None
            update_fields["description"] = description

        if has_purpose:
            raw_purpose = args.get("purpose")
            if raw_purpose is None:
                purpose = None
            else:
                purpose = str(raw_purpose).strip()
                if len(purpose) > AI_PROFILE_PURPOSE_MAX_LENGTH:
                    return self._error(
                        f"purpose 길이는 {AI_PROFILE_PURPOSE_MAX_LENGTH}자를 초과할 수 없습니다.",
                        "purpose_too_long",
                    )
                if purpose == "":
                    purpose = None
            update_fields["purpose"] = purpose

        if has_category:
            raw_category = args.get("category")
            if raw_category is None:
                return self._error("category는 null일 수 없습니다.", "invalid_category")
            category = str(raw_category).strip()
            if len(category) > 255:
                return self._error("category 길이는 255자를 초과할 수 없습니다.", "category_too_long")
            try:
                update_fields["category"] = normalize_category_path(category)
            except ValueError as e:
                return self._error(str(e), "invalid_category")

        if has_profile_image_url:
            raw_profile_image_url = args.get("profile_image_url")
            is_valid_input, profile_image_url, should_apply = self._normalize_profile_image_url_input(raw_profile_image_url)
            if not is_valid_input:
                return self._error(
                    "profile_image_url은 URL 문자열/null 또는 image_url 객체여야 합니다.",
                    "invalid_profile_image_url",
                )
            if not should_apply:
                profile_image_url = getattr(ai_instance, "profile_image_url", None)
            else:
                if profile_image_url is not None:
                    try:
                        profile_image_url = await self._materialize_profile_image_url_if_needed(profile_image_url)
                    except ValueError as e:
                        return self._error(str(e), "invalid_profile_image_url")
                    except Exception as e:  # pragma: no cover - defensive
                        logger.warning("[AiProfileManager] profile image materialization failed: %s", e, exc_info=True)
                        return self._error("프로필 이미지 저장 중 오류가 발생했습니다.", "profile_image_materialization_failed")
                update_fields["profile_image_url"] = profile_image_url

        changed_fields: list[str] = []
        for field, new_value in update_fields.items():
            if getattr(ai_instance, field) != new_value:
                changed_fields.append(field)

        if not changed_fields:
            return self._ok(
                {
                    "operation": "update",
                    "changed": False,
                    "changed_fields": [],
                    "profile": self._to_profile_payload(ai_instance=ai_instance, processor=processor, filter_enabled=True),
                }
            )

        update_data = AIInstanceUpdate(**update_fields)
        updated = await crud_cognitive_architecture.update_ai_instance(
            db=db,
            ai_instance_id=ai_instance.ai_instance_id,
            ai_data=update_data,
        )
        if not updated:
            return self._error("AI 프로필 업데이트에 실패했습니다.", "update_failed")

        await db.commit()

        channel = get_global_channel()
        if channel:
            try:
                emitter = StateEmitter(user_id=str(user_id), global_channel=channel)
                await emitter.emit_ai_instance_event(
                    action="updated",
                    ai_instance_id=str(ai_instance.ai_instance_id),
                    data={
                        "resource_id": str(ai_instance.ai_instance_id),
                        "name": getattr(updated, "name", None),
                        "description": getattr(updated, "description", None),
                        "purpose": getattr(updated, "purpose", None),
                        "profile_image_url": sanitize_profile_image_url_output(getattr(updated, "profile_image_url", None)),
                        "category": getattr(updated, "category", None),
                        "updated_at": getattr(updated, "updated_at", None).isoformat()
                        if getattr(updated, "updated_at", None)
                        else None,
                    },
                )
            except Exception as e:
                logger.warning("[AiProfileManager] failed to emit ai_instance updated event: %s", e)

        return self._ok(
            {
                "operation": "update",
                "changed": True,
                "changed_fields": changed_fields,
                "profile": self._to_profile_payload(ai_instance=updated, processor=processor, filter_enabled=True),
            }
        )

    def _apply_profile_patches(
        self, *, ai_instance: Any, patches: list[Any]
    ) -> tuple[dict[str, Any], dict[str, str] | None]:
        patched_values: dict[str, str | None] = {}

        for index, patch in enumerate(patches):
            if not isinstance(patch, dict):
                return {}, {"message": f"patches[{index}]는 객체여야 합니다.", "code": "invalid_patch"}

            if "field" in patch and "target" in patch:
                if str(patch.get("field") or "").strip() != str(patch.get("target") or "").strip():
                    return {}, {
                        "message": f"patches[{index}] field와 target이 서로 다릅니다.",
                        "code": "conflicting_patch_aliases",
                    }
            field = str(patch.get("field") or patch.get("target") or "").strip()
            if field not in _PROFILE_PATCHABLE_TEXT_FIELDS:
                return {}, {
                    "message": "patch field/target은 name, description, purpose 중 하나여야 합니다.",
                    "code": "invalid_patch_field",
                }

            op = str(patch.get("op") or "replace").strip().lower()
            if op not in _PROFILE_PATCH_OPS:
                return {}, {"message": f"지원하지 않는 patch op입니다: {op}", "code": "invalid_patch_op"}

            content_aliases = [key for key in ("content", "newText", "value") if key in patch]
            if len(content_aliases) > 1:
                alias_values = {"" if patch.get(key) is None else str(patch.get(key)) for key in content_aliases}
                if len(alias_values) > 1:
                    return {}, {
                        "message": f"patches[{index}] content aliases가 서로 다릅니다.",
                        "code": "conflicting_patch_aliases",
                    }
            content_present = bool(content_aliases)
            content_value = patch.get(content_aliases[0]) if content_present else None
            content_text = "" if content_value is None else str(content_value)

            if op in {"replace", "append", "prepend", "insert_before", "insert_after"} and not content_present:
                return {}, {
                    "message": f"patches[{index}] {op}에는 content가 필요합니다.",
                    "code": "missing_patch_content",
                }

            current = patched_values.get(field, getattr(ai_instance, field, None))
            current_text = "" if current is None else str(current)
            replace_all = bool(patch.get("replace_all"))

            if op == "replace":
                if "oldText" in patch:
                    old_text = "" if patch.get("oldText") is None else str(patch.get("oldText"))
                    target_error = self._validate_patch_target(
                        current_text=current_text,
                        target_text=old_text,
                        index=index,
                        target_name="oldText",
                        replace_all=replace_all,
                    )
                    if target_error is not None:
                        return {}, target_error
                    current_text = current_text.replace(old_text, content_text, -1 if replace_all else 1)
                else:
                    current_text = content_text
            elif op == "append":
                current_text = current_text + content_text
            elif op == "prepend":
                current_text = content_text + current_text
            elif op == "remove":
                if "oldText" not in patch:
                    return {}, {
                        "message": f"patches[{index}] remove에는 oldText가 필요합니다.",
                        "code": "missing_patch_target",
                    }
                old_text = "" if patch.get("oldText") is None else str(patch.get("oldText"))
                target_error = self._validate_patch_target(
                    current_text=current_text,
                    target_text=old_text,
                    index=index,
                    target_name="oldText",
                    replace_all=replace_all,
                )
                if target_error is not None:
                    return {}, target_error
                current_text = current_text.replace(old_text, "", -1 if replace_all else 1)
            elif op in {"insert_before", "insert_after"}:
                if "anchor" in patch and "oldText" in patch:
                    if str(patch.get("anchor") or "") != str(patch.get("oldText") or ""):
                        return {}, {
                            "message": f"patches[{index}] anchor와 oldText가 서로 다릅니다.",
                            "code": "conflicting_patch_aliases",
                        }
                anchor = patch.get("anchor", patch.get("oldText"))
                if anchor is None:
                    return {}, {
                        "message": f"patches[{index}] {op}에는 anchor 또는 oldText가 필요합니다.",
                        "code": "missing_patch_anchor",
                    }
                anchor_text = str(anchor)
                target_error = self._validate_patch_target(
                    current_text=current_text,
                    target_text=anchor_text,
                    index=index,
                    target_name="anchor",
                    replace_all=replace_all,
                )
                if target_error is not None:
                    return {}, target_error
                insertion = f"{content_text}{anchor_text}" if op == "insert_before" else f"{anchor_text}{content_text}"
                current_text = current_text.replace(anchor_text, insertion, -1 if replace_all else 1)

            if field == "name":
                normalized_name = current_text.strip()
                if not normalized_name:
                    return {}, {"message": "name은 비어 있을 수 없습니다.", "code": "invalid_name"}
                if len(normalized_name) > AI_PROFILE_NAME_MAX_LENGTH:
                    return {}, {
                        "message": f"name 길이는 {AI_PROFILE_NAME_MAX_LENGTH}자를 초과할 수 없습니다.",
                        "code": "name_too_long",
                    }
                patched_values[field] = normalized_name
            elif field == "description":
                normalized_description = current_text.strip()
                if len(normalized_description) > AI_PROFILE_DESCRIPTION_MAX_LENGTH:
                    return {}, {
                        "message": f"description 길이는 {AI_PROFILE_DESCRIPTION_MAX_LENGTH}자를 초과할 수 없습니다.",
                        "code": "description_too_long",
                    }
                patched_values[field] = normalized_description or None
            elif field == "purpose":
                normalized_purpose = current_text.strip()
                if len(normalized_purpose) > AI_PROFILE_PURPOSE_MAX_LENGTH:
                    return {}, {
                        "message": f"purpose 길이는 {AI_PROFILE_PURPOSE_MAX_LENGTH}자를 초과할 수 없습니다.",
                        "code": "purpose_too_long",
                    }
                patched_values[field] = normalized_purpose or None

        return patched_values, None

    @staticmethod
    def _validate_patch_target(
        *, current_text: str, target_text: str, index: int, target_name: str, replace_all: bool
    ) -> dict[str, str] | None:
        if not target_text:
            return {
                "message": f"patches[{index}] {target_name}는 비어 있을 수 없습니다.",
                "code": "invalid_patch_target",
            }
        match_count = current_text.count(target_text)
        if match_count == 0:
            return {
                "message": f"patches[{index}] {target_name}를 현재 필드에서 찾을 수 없습니다.",
                "code": "patch_target_not_found",
            }
        if match_count > 1 and not replace_all:
            return {
                "message": f"patches[{index}] {target_name}가 {match_count}회 일치합니다. replace_all=true 또는 더 고유한 대상을 사용하세요.",
                "code": "ambiguous_patch_target",
            }
        return None

    async def _resolve_active_ai_instance(
        self, *, ctx: dict[str, Any], args: dict[str, Any], db, user_id: UUID
    ) -> tuple[Any | None, str | None, str | None]:
        del args
        target_ai_instance_id = coerce_uuid(ctx.get("ai_instance_id"))
        if target_ai_instance_id is None:
            return None, "현재 실행 컨텍스트의 ai_instance_id를 찾을 수 없습니다.", "missing_ai_instance_id"

        ai_instance = await crud_cognitive_architecture.get_ai_instance(
            db=db,
            ai_instance_id=target_ai_instance_id,
            user_id=user_id,
        )
        if not ai_instance:
            return None, f"AI 인스턴스를 찾을 수 없거나 접근 권한이 없습니다: {target_ai_instance_id}", "ai_instance_not_found"

        return ai_instance, None, None

    def _to_profile_payload(self, *, ai_instance, processor=None, filter_enabled: bool | None = None) -> dict[str, Any]:
        # processor/filter arguments are accepted for call-site compatibility, but runtime/filter
        # internals and storage metadata are intentionally not part of the public profile payload.
        del processor, filter_enabled
        profile_image_url = sanitize_profile_image_url_output(getattr(ai_instance, "profile_image_url", None))
        payload = {
            "name": getattr(ai_instance, "name", "") or "",
            "description": getattr(ai_instance, "description", None),
            "purpose": getattr(ai_instance, "purpose", None),
            "category": getattr(ai_instance, "category", "_uncategorized"),
            "profile_image_url": None if profile_image_url and profile_image_url.startswith("data:") else profile_image_url,
        }
        if profile_image_url and profile_image_url.startswith("data:"):
            payload["profile_image_embedded"] = True
        return {key: value for key, value in payload.items() if value is not None}

    @classmethod
    def _normalize_profile_image_url_input(cls, value: Any) -> tuple[bool, str | None, bool]:
        if value is None:
            return True, None, True
        if isinstance(value, str):
            normalized = value.strip()
            if not normalized:
                return True, None, True
            if normalized.startswith("{") or normalized.startswith("["):
                try:
                    parsed = json.loads(normalized)
                except json.JSONDecodeError:
                    return False, None, False
                return cls._normalize_profile_image_url_input(parsed)
            if not cls._is_profile_image_url_candidate(normalized):
                return False, None, False
            try:
                normalized = validate_profile_image_url_input(normalized)
            except ValueError:
                return False, None, False
            return True, normalized, True
        if isinstance(value, dict):
            return cls._extract_profile_image_url_from_object(value)
        if isinstance(value, list):
            saw_noop = False
            saw_clear = False
            saw_valid_value = False
            for item in value:
                is_valid, normalized, should_apply = cls._normalize_profile_image_url_input(item)
                if not is_valid:
                    continue
                saw_valid_value = True
                if not should_apply:
                    saw_noop = True
                    continue
                if normalized is None:
                    saw_clear = True
                    continue
                return True, normalized, True
            if saw_clear:
                return True, None, True
            if saw_noop:
                return True, None, False
            if saw_valid_value:
                return True, None, True
            return False, None, False
        return False, None, False

    @staticmethod
    def _extract_profile_image_url_from_object(value: dict[str, Any]) -> tuple[bool, str | None, bool]:
        image_url = value.get("image_url")
        if isinstance(image_url, dict) and "url" in image_url:
            raw_url = image_url.get("url")
            if raw_url is None:
                return True, None, True
            if isinstance(raw_url, str):
                normalized = raw_url.strip()
                if not normalized:
                    return True, None, True
                if not AiProfileManagerHandler._is_profile_image_url_candidate(normalized):
                    return False, None, False
                try:
                    normalized = validate_profile_image_url_input(normalized)
                except ValueError:
                    return False, None, False
                return True, normalized, True
            return False, None, False

        if "url" in value:
            raw_url = value.get("url")
            if raw_url is None:
                return True, None, True
            if isinstance(raw_url, str):
                normalized = raw_url.strip()
                if not normalized:
                    return True, None, True
                if not AiProfileManagerHandler._is_profile_image_url_candidate(normalized):
                    return False, None, False
                try:
                    normalized = validate_profile_image_url_input(normalized)
                except ValueError:
                    return False, None, False
                return True, normalized, True
            return False, None, False

        lowered_keys = {str(k).strip().lower() for k in value.keys()}
        if lowered_keys and lowered_keys.issubset(_PROFILE_IMAGE_NOOP_KEYS):
            return True, None, False
        return False, None, False

    @staticmethod
    def _is_profile_image_url_candidate(value: str) -> bool:
        normalized = value.strip()
        if not normalized:
            return False
        if normalized.startswith("data:image/"):
            return True
        if normalized.startswith(("http://", "https://")):
            return True
        if normalized.startswith("/"):
            return True
        return False

    async def _materialize_profile_image_url_if_needed(self, profile_image_url: str) -> str:
        normalized_url = profile_image_url.strip()
        if not normalized_url:
            return normalized_url

        image_id = self._extract_image_search_asset_id(normalized_url)
        if image_id is None:
            return normalized_url

        storage = StorageService()
        metadata = await storage.load_metadata()
        asset_meta = metadata.get(image_id)
        if not isinstance(asset_meta, dict):
            raise ValueError("지정한 image-search 에셋을 찾을 수 없습니다.")

        image_bytes = await storage.read_asset_bytes(image_id)
        file_extension = self._resolve_profile_image_extension(asset_meta)
        filename = f"{uuid4()}{file_extension}"

        target_dir = CoreConfig.ASSETS_DIR / "profiles"
        target_dir.mkdir(parents=True, exist_ok=True)
        target_path = target_dir / filename
        await asyncio.to_thread(target_path.write_bytes, image_bytes)

        return f"/api/v1/assets/images/profiles/{filename}"

    @staticmethod
    def _extract_image_search_asset_id(url: str) -> str | None:
        path_without_query = url.split("?", 1)[0].strip()
        normalized = path_without_query.rstrip("/")
        match = _IMAGE_SEARCH_ASSET_ID_PATTERN.search(normalized)
        if not match:
            return None
        return match.group(1)

    @staticmethod
    def _resolve_profile_image_extension(asset_meta: dict[str, Any]) -> str:
        candidates = [
            asset_meta.get("original_filename"),
            asset_meta.get("storage_key"),
            asset_meta.get("original_url"),
        ]
        for candidate in candidates:
            if not isinstance(candidate, str):
                continue
            sanitized_candidate = candidate.split("?", 1)[0]
            suffix = Path(sanitized_candidate).suffix.lower()
            if suffix in _ALLOWED_PROFILE_IMAGE_EXTENSIONS:
                return suffix
        return ".png"

    @staticmethod
    def _ok(payload: dict[str, Any]) -> str:
        return json.dumps({"success": True, **payload}, ensure_ascii=False)

    @staticmethod
    def _error(message: str, code: str) -> str:
        return json.dumps(
            {"success": False, "error": {"code": code, "message": message}},
            ensure_ascii=False,
        )

    @staticmethod
    def _resolve_operation(args: dict[str, Any]) -> str:
        """
        Resolve read/update without requiring a public operation switch.
        - explicit operation remains accepted for backward compatibility
        - legacy action=read_profile|read/update_profile|update remains accepted
        - otherwise, presence of any profile field means update; empty args means read
        """
        raw_operation = args.get("operation")
        if raw_operation is not None and str(raw_operation).strip():
            return str(raw_operation).strip().lower()

        raw_action = str(args.get("action", "")).strip().lower()
        if raw_action in {"update_profile", "update"}:
            return "update"
        if raw_action in {"read_profile", "read"}:
            return "read"

        if any(field in args for field in _PROFILE_UPDATE_FIELD_NAMES):
            return "update"
        return "read"

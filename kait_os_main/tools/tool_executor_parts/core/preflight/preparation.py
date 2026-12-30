"""Argument preparation/env/dispatcher mixin for tool executor."""

from __future__ import annotations

import logging
import os
import re
import time
import uuid
from contextlib import suppress
from inspect import isawaitable
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from kait_os_main.core.common.path_usage_observability import record_path_usage
from kait_os_main.core.common.uuid_utils import extract_user_id_candidate
from kait_os_main.utils.db_session_state import is_db_session_usable, looks_like_invalid_transaction_error
from kait_os_main.core.runtime.env_alias_context import apply_env_key_alias_overrides
from kait_os_main.tools.tool_executor_parts.core.operation_secret_projection import (
    normalize_env_keys,
    project_operation_secret_envs,
    publish_handler_secret_projection,
    resolve_accepted_env_fallbacks,
    resolve_effective_env_keys,
    resolve_required_env_keys,
)
from kait_os_main.tools.processing.schema_utils import apply_schema_defaults, get_execution_input_schema
from kait_os_main.tools.tool_context import (
    get_client_secrets,
    get_tool_execution_context,
    update_tool_execution_context,
)

logger = logging.getLogger(__name__)


def _mark_private_env_keys(values: dict[str, Any]) -> None:
    """Carry names, not values, across the request's environment cache."""
    if values:
        current = get_tool_execution_context() or {}
        private = set(current.get('_private_env_keys') or ())
        private.update(values)
        update_tool_execution_context({'_private_env_keys': tuple(sorted(private))})


class ToolExecutorPreparationMixin:
    arg_processor: Any
    db: Any
    user: Any

    _ENV_TEMPLATE_TOKEN = "${env."
    _ENV_SCAN_NODE_BUDGET = 20000
    _DISPATCHER_PROBE_HISTORY_KEY = "_dispatcher_probe_history"
    _DISPATCHER_PROBE_HISTORY_LIMIT = 24
    _DISPATCHER_PROBE_ATTEMPT_LIMIT = 16

    _INPUT_TEMPLATE_PATTERN = re.compile(r"\$\{inputs\.([^}]+)\}")

    @classmethod
    def _collect_provider_template_input_fields(cls, provider_config: Any) -> set[str]:
        """Return top-level input fields consumed by provider templates."""
        if not isinstance(provider_config, dict):
            return set()

        referenced: set[str] = set()
        stack: list[Any] = []
        for key in ("url", "url_template", "headers", "query", "query_params", "body_template"):
            value = provider_config.get(key)
            if value is not None:
                stack.append(value)

        scanned = 0
        while stack:
            current = stack.pop()
            scanned += 1
            if scanned > cls._ENV_SCAN_NODE_BUDGET:
                break

            if isinstance(current, str):
                for match in cls._INPUT_TEMPLATE_PATTERN.finditer(current):
                    path = match.group(1).strip()
                    top_level = path.split(".", 1)[0].split("[", 1)[0].strip()
                    if top_level:
                        referenced.add(top_level)
                continue
            if isinstance(current, dict):
                stack.extend(current.values())
                continue
            if isinstance(current, (list, tuple, set)):
                stack.extend(current)

        return referenced

    @staticmethod
    def _restore_declarative_definition_payloads(
        original_args: dict[str, Any] | None,
        prepared_args: dict[str, Any],
    ) -> dict[str, Any]:
        """Restore Toolsmith definition payloads after generic input resolution."""
        if not isinstance(original_args, dict):
            return prepared_args

        restored = dict(prepared_args)
        definition_keys = ("build_spec", "definition")
        for key in definition_keys:
            if key in original_args:
                restored[key] = original_args[key]

        original_request = original_args.get("request")
        if isinstance(original_request, dict):
            request_definitions = {
                key: original_request[key]
                for key in definition_keys
                if key in original_request
            }
            if request_definitions:
                prepared_request = restored.get("request")
                merged_request = dict(prepared_request) if isinstance(prepared_request, dict) else dict(original_request)
                merged_request.update(request_definitions)
                restored["request"] = merged_request

        return restored


    @classmethod
    def _restore_foreign_action_field_values(
        cls,
        *,
        manual: dict[str, Any] | None,
        original_args: dict[str, Any],
        prepared_args: dict[str, Any],
    ) -> tuple[dict[str, Any], list[str]]:
        """Keep foreign action fields byte-for-byte for handler validation.

        Flat action tools declare every public field at the schema root. The
        lenient adapter must not coerce a field that the selected action does not
        own, because doing so can turn an invalid cross-action value into a valid
        compatibility spelling before the handler sees it.
        """
        if not isinstance(manual, dict) or not isinstance(original_args, dict):
            return prepared_args, []

        try:
            from kait_os_main.core.llm_direct.utils.contracts import extract_flat_action_contract

            action_contract = extract_flat_action_contract(manual)
        except Exception:
            action_contract = None
        if not isinstance(action_contract, dict):
            return prepared_args, []

        discriminator = str(action_contract.get("discriminator") or "action")
        selected_action = str(original_args.get(discriminator) or "").strip().lower()
        actions = action_contract.get("actions")
        if not selected_action or not isinstance(actions, dict):
            return prepared_args, []

        selected_specs = actions.get(selected_action)
        if selected_specs is None:
            aliases = action_contract.get("aliases")
            canonical_action = aliases.get(selected_action) if isinstance(aliases, dict) else None
            if isinstance(canonical_action, str):
                selected_specs = actions.get(canonical_action.strip().lower())
        if selected_specs is None:
            # Runtime-only aliases without a declarative contract owner must keep
            # normal schema coercion. Treating every public field as foreign here
            # would break valid aliases in unrelated flat-action tools.
            return prepared_args, []

        selected_fields = {discriminator}
        variants = selected_specs if isinstance(selected_specs, list) else [selected_specs]
        for variant in variants:
            if not isinstance(variant, dict):
                continue
            selected_fields.update(
                field for field in (variant.get("fields") or []) if isinstance(field, str) and field
            )

        all_public_fields = {discriminator}
        for raw_specs in actions.values():
            action_variants = raw_specs if isinstance(raw_specs, list) else [raw_specs]
            for variant in action_variants:
                if not isinstance(variant, dict):
                    continue
                all_public_fields.update(
                    field for field in (variant.get("fields") or []) if isinstance(field, str) and field
                )

        foreign_fields = sorted((set(original_args) & all_public_fields) - selected_fields)
        if not foreign_fields:
            return prepared_args, []

        restored = dict(prepared_args)
        adaptive_kwargs = restored.get("_adaptive_kwargs")
        adaptive_copy = dict(adaptive_kwargs) if isinstance(adaptive_kwargs, dict) else None
        for field in foreign_fields:
            restored[field] = original_args[field]
            if adaptive_copy is not None:
                adaptive_copy.pop(field, None)
        if adaptive_copy is not None:
            if adaptive_copy:
                restored["_adaptive_kwargs"] = adaptive_copy
            else:
                restored.pop("_adaptive_kwargs", None)
        return restored, foreign_fields

    async def _prepare_execution_arguments(
        self,
        manual: dict[str, Any],
        args: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """기본값/검증/첨부파일/env 해석을 포함한 실행 인자 준비."""
        schema = get_execution_input_schema(manual, args)

        original_args = dict(args or {})
        tool_name = manual.get("name", "unknown_tool")

        args = apply_schema_defaults(args, schema)
        args = self._apply_runtime_defaults(manual, args)
        strict_rest_contract = self._is_strict_rest_manual(manual)
        # Media (including nested batch prompts and sources) is content, not
        # an environment template. Only the provider declaration consumes keys.
        literal_inputs = str(manual.get('category') or '').split('/')[0] in {'media', 'generate'} or (
            (manual.get('metadata') or {}).get('connector_id') == 'native-generate'
        )
        validation_mode, validation_source = self._resolve_input_validation_mode_with_source(manual)
        strict_validation = validation_mode == "strict"
        logger.info(
            "[UTCP] %s validation_mode resolved -> mode=%s source=%s",
            tool_name,
            validation_mode,
            validation_source,
        )
        provider_config = manual.get("tool_provider", {})
        preserve_fields = self._collect_provider_template_input_fields(provider_config)
        args, adaptation_report = self.arg_processor.adapt_arguments_for_execution(
            args,
            schema,
            strict=strict_validation,
            preserve_fields=preserve_fields,
        )
        args, restored_foreign_fields = self._restore_foreign_action_field_values(
            manual=manual,
            original_args=original_args,
            prepared_args=args,
        )
        if restored_foreign_fields:
            warnings = [
                warning
                for warning in list(adaptation_report.get("warnings") or [])
                if not any(f"Field '{field}'" in str(warning) for field in restored_foreign_fields)
                and "스키마 불일치 감지" not in str(warning)
            ]
            validation_error = self.arg_processor.validate_arguments(args, schema)
            if validation_error:
                warnings.append(f"스키마 불일치 감지(유연 모드로 계속): {validation_error}")
            adaptation_report["warnings"] = warnings
            adaptation_report["validation_error"] = validation_error

        validation_error = adaptation_report.get("validation_error")
        if strict_rest_contract and not validation_error:
            validation_error = self.arg_processor.validate_arguments_against_json_schema(args, schema)
            adaptation_report["validation_error"] = validation_error
        if strict_validation and validation_error:
            if literal_inputs:
                raise ValueError(f"Invalid media arguments for '{tool_name}'; check the input schema.")
            if strict_rest_contract:
                # Strict external connectors may carry PII or consequential
                # payloads. Never echo argument values into validation errors.
                raise ValueError(f"Invalid arguments for '{tool_name}': {validation_error}")

            import json

            message = f"Invalid arguments for '{tool_name}': {validation_error}. Provided: {json.dumps(args, indent=2)}"
            raise ValueError(message)

        adapter_warnings = [str(item) for item in adaptation_report.get("warnings") or []]
        informational_warnings = {
            str(item) for item in adaptation_report.get("informational_warnings") or []
        }
        actionable_warnings = [
            item for item in adapter_warnings if item not in informational_warnings
        ]
        if actionable_warnings:
            logger.warning(
                "[UTCP] %s input adapter (%s): %s",
                tool_name,
                validation_mode,
                " | ".join(actionable_warnings),
            )
        if informational_warnings:
            # Removing optional default/false noise is normal adapter behavior on
            # healthy calls; only actionable schema/coercion findings belong in
            # the WARNING problem trace.
            logger.debug(
                "[UTCP] %s input adapter (%s) pruned optional noise: %s",
                tool_name,
                validation_mode,
                " | ".join(sorted(informational_warnings)),
            )

        try:
            update_tool_execution_context(
                {
                    "_last_input_adapter_report": {
                        "tool_name": tool_name,
                        "mode": validation_mode,
                        "strict": strict_validation,
                        "validation_source": validation_source,
                        "adapted": bool(adaptation_report.get("adapted")),
                        "validation_error": validation_error,
                        "warnings": list(adaptation_report.get("warnings") or []),
                    }
                }
            )
        except Exception as report_error:
            logger.debug("Failed to store input adapter report: %s", report_error)

        args = await self.arg_processor.resolve_attachment_expressions(args, manual)
        args = self._restore_declarative_definition_payloads(original_args, args)
        self._run_manual_specific_preflight_validation(manual=manual, args=args)
        env_keys = normalize_env_keys(manual.get("env_keys"))
        effective_env_keys = resolve_effective_env_keys(
            manual=manual,
            args=args,
            env_keys=env_keys,
        )
        template_args = {} if literal_inputs else args
        should_load_user_env = self._should_load_user_env(
            args=template_args,
            provider_config=provider_config,
            env_keys=effective_env_keys,
        )
        user_env: dict[str, str] = {}
        if should_load_user_env:
            user_env = await self._load_user_env_variables(manual)
        operation_env, handler_env = project_operation_secret_envs(
            args=template_args,
            provider_config=provider_config,
            user_env=user_env,
            effective_env_keys=effective_env_keys,
        )
        operation_env = apply_env_key_alias_overrides(operation_env)
        publish_handler_secret_projection(apply_env_key_alias_overrides(handler_env))
        self._enforce_required_env_keys(manual=manual, args=args, user_env=operation_env, env_keys=effective_env_keys)
        resolved_provider = self.arg_processor.resolve_env_expressions(provider_config, operation_env, effective_env_keys)
        resolved_args = args if literal_inputs else self.arg_processor.resolve_public_env_expressions(args, operation_env)
        return resolved_args, resolved_provider

    @classmethod
    def _apply_runtime_defaults(cls, manual: dict[str, Any] | None, args: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(args, dict):
            return {}

        runtime_defaults: dict[str, Any] = {}
        if isinstance(manual, dict):
            manual_defaults = manual.get("runtime_defaults")
            if isinstance(manual_defaults, dict):
                runtime_defaults.update(manual_defaults)
            metadata = manual.get("metadata")
            if isinstance(metadata, dict):
                metadata_defaults = metadata.get("runtime_defaults")
                if isinstance(metadata_defaults, dict):
                    runtime_defaults.update(metadata_defaults)

        if not runtime_defaults:
            return dict(args)

        resolved = dict(args)
        for raw_path, rule in runtime_defaults.items():
            if not isinstance(raw_path, str):
                continue
            path = raw_path.strip()
            if not path:
                continue
            current = cls._read_nested_value(resolved, path)
            if current not in (None, ""):
                continue
            generated = cls._generate_runtime_default(rule, resolved_args=resolved)
            if generated is None:
                continue
            cls._write_nested_value(resolved, path, generated)
        return resolved

    @staticmethod
    def _generate_runtime_default(rule: Any, *, resolved_args: dict[str, Any] | None = None) -> Any:
        if not isinstance(rule, str):
            return None
        raw_rule = rule.strip()
        normalized = raw_rule.lower()
        if normalized in {"uuid4", "uuid", "uuid_v4"}:
            return str(uuid.uuid4())
        if normalized == "timestamp_ms":
            return int(time.time() * 1000)
        if normalized.startswith("from:"):
            source_path = raw_rule.split(":", 1)[1].strip()
            if not source_path or not isinstance(resolved_args, dict):
                return None
            value = ToolExecutorPreparationMixin._read_nested_value(resolved_args, source_path)
            if value in (None, ""):
                return None
            return value
        return None

    @staticmethod
    def _read_nested_value(payload: dict[str, Any], path: str) -> Any:
        cursor: Any = payload
        for part in path.split("."):
            key = part.strip()
            if not key:
                continue
            if not isinstance(cursor, dict):
                return None
            if key not in cursor:
                return None
            cursor = cursor.get(key)
        return cursor

    @staticmethod
    def _write_nested_value(payload: dict[str, Any], path: str, value: Any) -> None:
        parts = [part.strip() for part in path.split(".") if part.strip()]
        if not parts:
            return

        cursor = payload
        for key in parts[:-1]:
            child = cursor.get(key)
            if not isinstance(child, dict):
                child = {}
                cursor[key] = child
            cursor = child
        cursor[parts[-1]] = value

    @classmethod
    def _resolve_action_for_args(cls, args: dict[str, Any] | None) -> str:
        if not isinstance(args, dict):
            return ""
        action = str(args.get("action") or "").strip().lower()
        if action:
            return action
        request_payload = args.get("request")
        if isinstance(request_payload, dict):
            return str(request_payload.get("action") or "").strip().lower()
        return ""

    @classmethod
    def _run_manual_specific_preflight_validation(
        cls,
        *,
        manual: dict[str, Any] | None,
        args: dict[str, Any],
    ) -> None:
        if not isinstance(manual, dict) or not isinstance(args, dict):
            return

        tool_name = str(manual.get("name") or "").strip().lower()
        category = str(manual.get("category") or manual.get("_category") or "").strip().lower()
        if tool_name != "assets" and category != "assets":
            return

        action = cls._resolve_action_for_args(args)
        if action != "provision":
            return

        from kait_os_main.core.exceptions import ToolExecutionError
        from kait_os_main.services.assets import AssetContractError, AssetsService

        preflight_args = args.get("request") if isinstance(args.get("request"), dict) else args
        try:
            AssetsService._preflight_validate_provision_args(preflight_args)
        except AssetContractError as exc:
            raise ToolExecutionError(
                f"Tool '{tool_name or 'assets'}' reported failure: {exc}",
                tool_name=tool_name or "assets",
                tool_args=args,
                result={
                    "success": False,
                    "action": action or None,
                    "error": str(exc),
                    "error_code": exc.error_code,
                    "detail": dict(exc.detail or {}),
                    "status_code": exc.status_code,
                },
            ) from exc

    @staticmethod
    def _resolve_available_env_value(var_name: str, user_env: dict[str, str]) -> str | None:
        if var_name in user_env:
            value = user_env.get(var_name)
            if value not in (None, ""):
                return str(value)
        value = os.getenv(var_name)
        if value not in (None, ""):
            return str(value)
        return None

    def _enforce_required_env_keys(
        self,
        *,
        manual: dict[str, Any] | None,
        args: dict[str, Any],
        user_env: dict[str, str],
        env_keys: list[str],
    ) -> None:
        cls = type(self)
        metadata = (manual or {}).get("metadata")
        provider = (manual or {}).get("tool_provider")
        if (
            isinstance(metadata, dict)
            and metadata.get("credential_validation") == "native_handler"
            and isinstance(provider, dict)
            and provider.get("provider_type") == "native"
        ):
            # Keep env projection for the API-key branch, but let the native
            # owner validate alternative credentials (e.g. stored OAuth).
            return
        required_keys = resolve_required_env_keys(manual=manual, args=args, env_keys=env_keys)
        if not required_keys:
            return

        accepted_fallbacks = resolve_accepted_env_fallbacks(manual=manual, args=args)
        missing: list[str] = []
        for key in required_keys:
            if cls._resolve_available_env_value(key, user_env) not in (None, ""):
                continue
            if any(
                cls._resolve_available_env_value(fallback, user_env) not in (None, "")
                for fallback in accepted_fallbacks.get(key, [])
            ):
                continue
            missing.append(key)
        if not missing:
            return

        missing_sorted = sorted(missing)
        accepted_legacy_fallbacks = sorted(
            {fallback for key in missing_sorted for fallback in accepted_fallbacks.get(key, [])}
        )
        missing_text = ", ".join(missing_sorted)
        legacy_message = f"Missing required env key(s): [{missing_text}]"
        should_passthrough = getattr(self, "_should_passthrough_structured_failure", None)
        if callable(should_passthrough) and should_passthrough(manual):
            from kait_os_main.core.exceptions import ToolExecutionError

            action = cls._resolve_action_for_args(args)
            tool_name = str((manual or {}).get("name") or "unknown_tool").strip() or "unknown_tool"
            raise ToolExecutionError(
                f"Tool '{tool_name}' reported failure: {legacy_message}",
                tool_name=tool_name,
                tool_args=args,
                result={
                    "success": False,
                    "action": action or None,
                    "error": "Required environment key(s) missing",
                    "error_code": "missing_required_env",
                    "detail": {
                        "missing_env_keys": missing_sorted,
                        **(
                            {"accepted_legacy_fallbacks": accepted_legacy_fallbacks}
                            if accepted_legacy_fallbacks
                            else {}
                        ),
                    },
                    "status_code": 400,
                },
                error_code="missing_required_env",
            )

        raise ValueError(legacy_message)

    @classmethod
    def _contains_env_template(cls, payload: Any) -> bool:
        stack: list[Any] = [payload]
        scanned = 0

        while stack:
            current = stack.pop()
            scanned += 1
            if scanned > cls._ENV_SCAN_NODE_BUDGET:
                # 안전 우선: 스캔 한도를 넘으면 env 로드를 수행한다.
                return True

            if isinstance(current, str):
                if cls._ENV_TEMPLATE_TOKEN in current:
                    return True
                continue

            if isinstance(current, dict):
                stack.extend(current.values())
                continue

            if isinstance(current, (list, tuple, set)):
                stack.extend(current)
                continue

        return False

    @classmethod
    def _should_load_user_env(
        cls,
        *,
        args: dict[str, Any],
        provider_config: dict[str, Any],
        env_keys: list[str],
    ) -> bool:
        if env_keys:
            return True
        if cls._contains_env_template(provider_config):
            return True
        if cls._contains_env_template(args):
            return True
        return False

    @staticmethod
    def _is_strict_rest_manual(manual: dict[str, Any] | None) -> bool:
        if not isinstance(manual, dict):
            return False
        metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
        provider = manual.get("tool_provider") if isinstance(manual.get("tool_provider"), dict) else {}
        return metadata.get("rest_api_contract_version") == 1 or provider.get("strict_contract_version") == 1

    @staticmethod
    def _resolve_input_validation_mode(manual: dict[str, Any] | None) -> str:
        return ToolExecutorPreparationMixin._resolve_input_validation_mode_with_source(manual)[0]

    @staticmethod
    def _resolve_input_validation_mode_with_source(manual: dict[str, Any] | None) -> tuple[str, str]:
        """
        입력 스키마 검증 모드 결정.

        우선순위:
        1) strict REST/API connector contract (cannot be weakened)
        2) 환경변수 `KAIT_UTCP_SCHEMA_MODE` (strict|lenient)
        3) 매뉴얼 선언값(metadata.schema_validation_mode 등)
        4) capability profile 기본값 (cloud_strict는 strict)
        5) 기본 lenient
        """
        if ToolExecutorPreparationMixin._is_strict_rest_manual(manual):
            return "strict", "strict_rest_api_contract_v1"

        env_mode = os.getenv("KAIT_UTCP_SCHEMA_MODE", "").strip().lower()
        if env_mode in {"strict", "lenient"}:
            return env_mode, f"env:KAIT_UTCP_SCHEMA_MODE={env_mode}"

        manual = manual or {}
        metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
        manual_mode = (
            str(
                manual.get("schema_validation_mode")
                or manual.get("input_validation_mode")
                or metadata.get("schema_validation_mode")
                or metadata.get("input_validation_mode")
                or ""
            )
            .strip()
            .lower()
        )
        if manual_mode in {"strict", "lenient"}:
            return manual_mode, "manual_or_metadata"

        try:
            from kait_os_main.core.permissions.capability_profile import (
                PROFILE_CLOUD_STRICT,
                get_active_capability_profile,
            )

            if get_active_capability_profile().name == PROFILE_CLOUD_STRICT:
                return "strict", "capability_profile:cloud_strict"
        except Exception:
            pass

        return "lenient", "default:lenient"

    async def _load_user_env_variables(
        self,
        manual: dict[str, Any] | None,
        *,
        db_override: Any = None,
    ) -> dict[str, str]:
        """사용자 환경변수 로드 (요청 스코프 캐시 포함)."""
        tool_ctx = get_tool_execution_context()
        cached_env = tool_ctx.get("_user_env_cache") if tool_ctx else None

        cache_loaded = bool(tool_ctx.get("_user_env_cache_loaded")) if tool_ctx else False
        if isinstance(cached_env, dict) and (bool(cached_env) or cache_loaded):
            cached_env = apply_env_key_alias_overrides(cached_env, tool_ctx)
            try:
                update_tool_execution_context(
                    {"_user_env_cache": dict(cached_env), "_user_env_cache_loaded": True}
                )
            except Exception as error:
                logger.debug("Failed to refresh aliased user env cache: %s", error)
            return dict(cached_env)

        user_env: dict[str, str] = {}
        db = db_override if db_override is not None else self.db
        user_id = extract_user_id_candidate(self.user)

        if tool_ctx:
            if db_override is None:
                db = tool_ctx.get("db") or db
            ctx_user_id = tool_ctx.get("user_id")
            if ctx_user_id:
                user_id = ctx_user_id

        user_id = self._coerce_user_identifier(user_id)
        if db and user_id:
            await self._merge_user_env_from_db(user_env, db, user_id)

        try:
            client_secrets = get_client_secrets() or {}
            _mark_private_env_keys(client_secrets)
            for key, value in client_secrets.items():
                if value:
                    user_env[key] = str(value)
        except Exception as error:
            logger.debug("Failed to load client secrets: %s", error)

        user_env = apply_env_key_alias_overrides(user_env, tool_ctx)

        if tool_ctx is not None:
            try:
                update_tool_execution_context(
                    {"_user_env_cache": dict(user_env), "_user_env_cache_loaded": True}
                )
            except Exception as error:
                logger.debug("Failed to cache user env: %s", error)

        return user_env

    @staticmethod
    def _coerce_user_identifier(user_id: Any) -> Any:
        if not user_id or not isinstance(user_id, str):
            return user_id
        try:
            from uuid import UUID

            return UUID(user_id)
        except Exception:
            return user_id

    @staticmethod
    async def _rollback_user_env_db_after_error(db: Any, *, user_id: Any, error: Exception) -> bool:
        if not (isinstance(error, SQLAlchemyError) or looks_like_invalid_transaction_error(error)):
            return False

        rollback = getattr(db, "rollback", None)
        if not callable(rollback):
            return False

        try:
            rollback_result = rollback()
            if isawaitable(rollback_result):
                await rollback_result
            logger.warning(
                "[ToolExecutor] Rolled back DB transaction after user env preload failure for user %s: %s",
                user_id,
                error,
            )
            return True
        except Exception as rollback_error:
            logger.warning(
                "[ToolExecutor] DB rollback failed after user env preload failure for user %s: %s",
                user_id,
                rollback_error,
            )
            invalidate = getattr(db, "invalidate", None)
            if callable(invalidate):
                with suppress(Exception):
                    invalidate_result = invalidate()
                    if isawaitable(invalidate_result):
                        await invalidate_result
            return False

    async def _merge_user_env_from_db(self, user_env: dict[str, str], db: Any, user_id: Any) -> None:
        if not is_db_session_usable(db):
            logger.warning("Skipping user env preload: DB session is in invalid state for user %s", user_id)
            return

        try:
            from kait_os_main.core.security.encryption import SecretEncryption
            from kait_os_main.crud.user import crud_user_executor_config

            config = await crud_user_executor_config.get_user_config(db, user_id)
            if not config:
                return

            if config.env_variables:
                for key, value in config.env_variables.items():
                    if value:
                        user_env[key] = str(value)

            if config.encrypted_secrets:
                try:
                    secrets = SecretEncryption.decrypt_secrets(str(user_id), config.encrypted_secrets)
                    _mark_private_env_keys(secrets)
                    for key, value in secrets.items():
                        if value:
                            user_env[key] = str(value)
                except Exception as error:
                    logger.warning("Failed to decrypt user secrets: %s", error)
        except Exception as error:
            recovered = await self._rollback_user_env_db_after_error(db, user_id=user_id, error=error)
            if not recovered:
                logger.warning("Failed to load user env variables: %s", error)


    @staticmethod
    def _build_dispatcher_no_provider_failure(
        *,
        manual: dict[str, Any],
        attempt_count: int,
        attempts: list[dict[str, Any]],
        provider_count: int,
        duration_ms: float,
        execution_error: str | None = None,
        message: str | None = None,
    ) -> dict[str, Any]:
        error_message = message or "No dispatcher provider was available"
        payload: dict[str, Any] = {
            "success": False,
            "ok": False,
            "status": "error",
            "error_code": "dispatcher_no_provider_available",
            "error": error_message,
            "error_message": error_message,
            "tool_name": manual.get("name", "unknown_tool"),
            "strategy": "first_available_env",
            "provider_count": provider_count,
            "attempt_count": attempt_count,
            "selected_manual": None,
            "fallback_triggered": True,
            "duration_ms": round(float(duration_ms), 3),
            "attempts": list(attempts),
        }
        if execution_error:
            payload["execution_error"] = execution_error
        return payload

    async def _handle_dispatcher(self, manual: dict[str, Any], args: dict[str, Any]) -> Any:
        """Dispatcher strategy 처리."""
        dispatcher = manual.get("dispatcher", {})
        strategy = dispatcher.get("strategy", "first_available_env")
        order = dispatcher.get("order", [])
        fallback = dispatcher.get("fallback_message", "[도구 실행 실패] 사용 가능한 provider가 없습니다.")

        if strategy != "first_available_env":
            logger.warning("Dispatcher strategy '%s' not yet implemented. Falling back to first_available_env.", strategy)

        result = await self._execute_dispatcher_first_available(order, args, manual)
        if isinstance(result, dict) and result.get("error_code") == "dispatcher_no_provider_available":
            if fallback and fallback != "[도구 실행 실패] 사용 가능한 provider가 없습니다.":
                result = dict(result)
                result["error"] = fallback
                result["error_message"] = fallback
            return result
        return result

    async def _execute_dispatcher_first_available(
        self,
        order: list[dict[str, Any]],
        args: dict[str, Any],
        manual: dict[str, Any],
    ) -> Any:
        started_at = time.perf_counter()
        attempts: list[dict[str, Any]] = []
        attempt_count = 0
        selected_manual: str | None = None
        execution_error: str | None = None

        def _record_attempt(attempt: dict[str, Any]) -> None:
            nonlocal attempt_count
            attempt_count += 1
            attempts.append(attempt)
            overflow = len(attempts) - self._DISPATCHER_PROBE_ATTEMPT_LIMIT
            if overflow > 0:
                del attempts[:overflow]

        normalized_order = order if isinstance(order, list) else []
        user_env = await self._load_user_env_variables(manual)
        for index, provider_config in enumerate(normalized_order):
            if not isinstance(provider_config, dict):
                _record_attempt(
                    {
                        "index": index,
                        "available": False,
                        "reason": "invalid_provider_config",
                    }
                )
                continue

            target_manual_name = provider_config.get("manual")
            is_available = self._is_dispatcher_provider_available(provider_config, user_env)
            attempt: dict[str, Any] = {
                "index": index,
                "manual": target_manual_name,
                "env": provider_config.get("env"),
                "available": bool(is_available),
            }
            if not is_available:
                _record_attempt(attempt)
                continue

            if not target_manual_name:
                attempt["reason"] = "missing_manual"
                _record_attempt(attempt)
                continue

            from kait_os_main.tools.tool_registry import get_utcp_manual

            target_manual = get_utcp_manual(target_manual_name)
            if not target_manual:
                logger.warning("Dispatcher: manual '%s' not found", target_manual_name)
                attempt["reason"] = "manual_not_found"
                _record_attempt(attempt)
                continue

            mapped_args = self._map_dispatcher_input(args, provider_config.get("input_mapping", {}))
            logger.info("Dispatcher: Using %s", target_manual_name)
            selected_manual = target_manual_name
            attempt["selected"] = True
            _record_attempt(attempt)
            try:
                result = await self.execute(target_manual, mapped_args)
            except Exception as exc:
                execution_error = type(exc).__name__
                self._record_dispatcher_probe(
                    {
                        "strategy": "first_available_env",
                        "provider_count": len(normalized_order),
                        "attempt_count": attempt_count,
                        "selected_manual": selected_manual,
                        "fallback_triggered": True,
                        "duration_ms": round((time.perf_counter() - started_at) * 1000, 3),
                        "execution_error": execution_error,
                        "attempts": list(attempts),
                    }
                )
                raise

            self._record_dispatcher_probe(
                {
                    "strategy": "first_available_env",
                    "provider_count": len(normalized_order),
                    "attempt_count": attempt_count,
                    "selected_manual": selected_manual,
                    "fallback_triggered": False,
                    "duration_ms": round((time.perf_counter() - started_at) * 1000, 3),
                    "attempts": list(attempts),
                }
            )
            return result

        duration_ms = (time.perf_counter() - started_at) * 1000
        probe_payload = {
            "strategy": "first_available_env",
            "provider_count": len(normalized_order),
            "attempt_count": attempt_count,
            "selected_manual": None,
            "fallback_triggered": True,
            "duration_ms": round(duration_ms, 3),
            "execution_error": execution_error,
            "attempts": list(attempts),
        }
        self._record_dispatcher_probe(probe_payload)
        return self._build_dispatcher_no_provider_failure(
            manual=manual,
            attempt_count=attempt_count,
            attempts=list(attempts),
            provider_count=len(normalized_order),
            duration_ms=duration_ms,
            execution_error=execution_error,
        )

    def _record_dispatcher_probe(self, probe: dict[str, Any]) -> None:
        if not isinstance(probe, dict):
            return

        if bool(probe.get("fallback_triggered")):
            record_path_usage(
                "dispatcher_probe",
                "tool_executor.dispatcher",
                detail="fallback_triggered",
            )

        try:
            tool_ctx = get_tool_execution_context() or {}
            if not isinstance(tool_ctx, dict):
                return

            key = self._DISPATCHER_PROBE_HISTORY_KEY
            existing_history = tool_ctx.get(key)
            history: list[dict[str, Any]] = []
            if isinstance(existing_history, list):
                for item in existing_history:
                    if isinstance(item, dict):
                        history.append(dict(item))

            history = history[-(self._DISPATCHER_PROBE_HISTORY_LIMIT - 1) :]
            history.append(dict(probe))
            update_tool_execution_context(
                {
                    key: history,
                    "_last_dispatcher_probe": dict(probe),
                }
            )
        except Exception as exc:
            logger.debug("Failed to record dispatcher probe: %s", exc)

    def _is_dispatcher_provider_available(
        self,
        provider_config: dict[str, Any],
        user_env: dict[str, str],
    ) -> bool:
        env_key = provider_config.get("env")
        if not env_key:
            return True

        env_value = get_client_secrets().get(env_key)
        if not env_value:
            env_value = user_env.get(env_key)
        if not env_value:
            env_value = os.getenv(env_key)

        if env_value:
            return True

        logger.debug("Skipping %s - no %s", provider_config.get("manual"), env_key)
        return False

    @staticmethod
    def _map_dispatcher_input(
        args: dict[str, Any],
        input_mapping: dict[str, str] | None,
    ) -> dict[str, Any]:
        if not input_mapping:
            return args.copy()

        mapped_args: dict[str, Any] = {}
        for src_field, dst_field in input_mapping.items():
            if src_field in args:
                mapped_args[dst_field] = args[src_field]

        for key, value in args.items():
            if key not in input_mapping:
                mapped_args[key] = value
        return mapped_args

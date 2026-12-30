# kait_os_main/tools/handlers/http_handler.py
"""
HTTP/HTTPS 프로토콜 핸들러

기능:
- REST API 호출 (GET, POST, PUT, PATCH, DELETE)
- Long-Running Operation (LRO/Async) 패턴 지원
- 환경변수 해석 (${env.XXX})
- 첨부파일 해석 (${attachments.XXX})
- Post-processor 지원 (웹 콘텐츠 추출, 검색 결과 포맷팅, 이미지 추출)
"""

import json
import logging
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from kait_os_main.core.common.tool_result_summary import truncate_tool_result_text_for_model_context
from kait_os_main.services.connector_telemetry import redact_connector_telemetry
from kait_os_main.utils.dict_helpers import deep_merge
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.logger import redact_sensitive_text, summarize_tool_args, summarize_url_for_log

from ..base import BaseHandler, HandlerContext, HandlerResult
from .http_handler_parts import HTTPLongRunningOperationMixin, HTTPRequestBuildingMixin, HTTPTemplateMixin
from .http_handler_parts.execution.coupang import (
    COUPANG_ACCESS_KEY_ENV,
    COUPANG_BASE_URL,
    COUPANG_CREDENTIAL_ENV_KEYS,
    COUPANG_SECRET_KEY_ENV,
    COUPANG_VENDOR_ID_ENV,
    encode_coupang_path_segment,
    freeze_coupang_signed_request,
    resolve_coupang_query_pairs,
)

logger = logging.getLogger(__name__)


class HTTPHandler(HTTPRequestBuildingMixin, HTTPTemplateMixin, HTTPLongRunningOperationMixin, BaseHandler):
    """
    HTTP/HTTPS 프로토콜 처리 전용 핸들러

    특징:
    - 경로/쿼리 분리 및 env_resolver 연동
    - Post-processor 통합 지원 (웹 콘텐츠 추출, 검색 포맷팅 등)
    - LRO (Long-Running Operation) 패턴 지원
    """

    PROVIDER_TYPES = {"http", "https"}
    CATEGORY = "context"  # db, user_id 필요

    DEFAULT_TIMEOUT_SECONDS = 30

    @classmethod
    def _resolve_client_timeout_seconds(cls, timeout_seconds: Any) -> int | float:
        """
        Resolve the HTTP client timeout independently from the executor hard-cap.

        ExecutorConfig.TOOL_TIMEOUT uses 0 to mean "no global tool hard cap". Passing
        that value through to httpx would mean an immediate network timeout, so the
        HTTP transport keeps its own positive default unless a positive override is
        explicitly supplied.
        """
        try:
            parsed = float(timeout_seconds)
        except (TypeError, ValueError):
            parsed = float(cls.DEFAULT_TIMEOUT_SECONDS)
        if parsed <= 0:
            parsed = float(cls.DEFAULT_TIMEOUT_SECONDS)
        if parsed.is_integer():
            return int(parsed)
        return parsed

    def __init__(self, timeout_seconds: int | float | None = DEFAULT_TIMEOUT_SECONDS):
        self.timeout_seconds = self._resolve_client_timeout_seconds(timeout_seconds)

    @staticmethod
    def _bounded_text(value: Any, *, limit: int = 500) -> str:
        text = str(value or "")
        if len(text) <= limit:
            return text
        return truncate_tool_result_text_for_model_context(text, max_chars=limit)

    @staticmethod
    def _is_strict_http_provider(provider: dict[str, Any] | None) -> bool:
        if not isinstance(provider, dict):
            return False
        raw_version = provider.get("strict_contract_version")
        if isinstance(raw_version, bool):
            return False
        try:
            return int(raw_version) == 1
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _url_origin(value: Any) -> str | None:
        try:
            parsed = urlsplit(str(value or "").strip())
        except Exception:
            return None
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            return None
        hostname = parsed.hostname.lower()
        if parsed.port is not None:
            hostname = f"{hostname}:{parsed.port}"
        return f"{parsed.scheme.lower()}://{hostname}"

    @classmethod
    def _redact_http_error_value(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith(("{", "[")):
                try:
                    parsed = json.loads(stripped)
                except Exception:
                    parsed = None
                if parsed is not None:
                    redacted = redact_connector_telemetry(parsed)
                    return cls._bounded_text(
                        json.dumps(redacted, ensure_ascii=False, separators=(",", ":")),
                        limit=500,
                    )
            return cls._bounded_text(redact_sensitive_text(value), limit=500)
        return redact_connector_telemetry(value)

    @classmethod
    def _strict_origin_failure(
        cls,
        *,
        method: str,
        url: str,
        allowed_origins: list[str],
    ) -> dict[str, Any]:
        return cls._build_http_failure(
            error_code="http_unapproved_origin",
            error_message="HTTP request origin is not approved by the connector contract",
            method=method,
            url=url,
            detail={"allowed_origins": allowed_origins},
            strict=True,
        )

    @classmethod
    def _validate_strict_request_origin(
        cls,
        provider: dict[str, Any],
        *,
        method: str,
        url: str,
    ) -> dict[str, Any] | None:
        if not cls._is_strict_http_provider(provider):
            return None
        raw_allowed = provider.get("allowed_origins")
        allowed_origins = [
            origin
            for origin in (cls._url_origin(value) for value in raw_allowed if isinstance(raw_allowed, list))
            if origin
        ]
        origin = cls._url_origin(url)
        if origin is None or origin not in allowed_origins:
            return cls._strict_origin_failure(
                method=method,
                url=url,
                allowed_origins=allowed_origins,
            )
        return None

    @classmethod
    def _safe_error_url(cls, url: Any) -> str | None:
        if not url:
            return None
        raw_url = str(url)
        try:
            parsed = urlsplit(raw_url)
            # Query strings and URL userinfo frequently carry secrets; keep
            # path/host only (same contract as summarize_url_for_log).
            netloc = parsed.netloc.rsplit("@", 1)[-1]
            redacted = urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
            return cls._bounded_text(redacted, limit=500)
        except Exception:
            return cls._bounded_text(raw_url.split("?", 1)[0], limit=500)

    @staticmethod
    def _response_url(resp: httpx.Response) -> str | None:
        try:
            return str(resp.url)
        except Exception:
            return None

    @classmethod
    def _build_http_failure(
        cls,
        *,
        error_code: str,
        error_message: str,
        status_code: int | None = None,
        method: str | None = None,
        url: Any = None,
        response_preview: Any = None,
        detail: dict[str, Any] | None = None,
        strict: bool = False,
    ) -> dict[str, Any]:
        message = str(cls._redact_http_error_value(error_message or "HTTP tool failed")).strip() or "HTTP tool failed"
        error_detail: dict[str, Any] = {}
        if status_code is not None:
            try:
                error_detail["status_code"] = int(status_code)
            except Exception:
                error_detail["status_code"] = status_code
        if method:
            error_detail["method"] = str(method).upper()
        safe_url = cls._safe_error_url(url)
        if safe_url:
            error_detail["url"] = safe_url
        if response_preview not in (None, ""):
            error_detail["response_preview"] = cls._redact_http_error_value(response_preview)
        if isinstance(detail, dict):
            error_detail.update(cls._redact_http_error_value(detail))
        if strict:
            canonical_error: dict[str, Any] = {
                "code": str(error_code or "http_error"),
                "message": message,
            }
            if error_detail:
                canonical_error["details"] = error_detail
            canonical_error["recoverable"] = False
            return {
                "success": False,
                "status": "error",
                "error": canonical_error,
            }

        payload: dict[str, Any] = {
            "success": False,
            "ok": False,
            "status": "error",
            "error_code": str(error_code or "http_error"),
            "error": message,
            "error_message": message,
        }
        if "status_code" in error_detail:
            payload["status_code"] = error_detail["status_code"]
        if "method" in error_detail:
            payload["method"] = error_detail["method"]
        if "url" in error_detail:
            payload["url"] = error_detail["url"]
        if error_detail:
            payload["detail"] = error_detail
            payload["error_detail"] = dict(error_detail)
            payload["error_details"] = dict(error_detail)
        return payload

    @staticmethod
    def _normalized_response_path(path: Any) -> str:
        normalized = str(path or "").strip()
        if normalized == "$":
            return ""
        if normalized.startswith("$."):
            normalized = normalized[2:]
        elif normalized.startswith("$"):
            normalized = normalized[1:]
        return normalized.lstrip(".")

    @classmethod
    def _extract_response_path(cls, payload: Any, path: Any) -> tuple[bool, Any]:
        raw_path = str(path or "").strip()
        if raw_path == "$":
            return True, payload
        normalized = cls._normalized_response_path(raw_path)
        if not normalized:
            return False, None

        current = payload
        for part in normalized.replace("]", "").split("."):
            if "[" in part:
                key, index_text = part.split("[", 1)
                if key:
                    if not isinstance(current, dict) or key not in current:
                        return False, None
                    current = current[key]
                try:
                    index = int(index_text)
                except (TypeError, ValueError):
                    return False, None
                if not isinstance(current, list) or not 0 <= index < len(current):
                    return False, None
                current = current[index]
                continue
            if not isinstance(current, dict) or part not in current:
                return False, None
            current = current[part]
        return True, current

    @staticmethod
    def _strict_json_size(value: Any) -> int:
        try:
            return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
        except (TypeError, ValueError):
            return len(str(value))

    @classmethod
    def _strict_bound_data(
        cls,
        data: Any,
        *,
        max_items: int | None,
        max_chars: int,
    ) -> tuple[Any, bool, int | None, int | None]:
        # Strict response data is produced by httpx.Response.json(), so this
        # boundary is JSON-shaped and only needs structural container isolation.
        bounded = clone_json_value(data)
        truncated = False
        items_received: int | None = None
        items_returned: int | None = None

        if isinstance(bounded, list):
            items_received = len(bounded)
            if max_items is not None and len(bounded) > max_items:
                bounded = bounded[:max_items]
                truncated = True

            while bounded and cls._strict_json_size(bounded) > max_chars:
                bounded.pop()
                truncated = True
            items_returned = len(bounded)
            if cls._strict_json_size(bounded) > max_chars:
                return None, True, items_received, items_returned
            return bounded, truncated, items_received, items_returned

        if cls._strict_json_size(bounded) > max_chars:
            return None, True, None, None
        return bounded, False, None, None

    @classmethod
    def _strict_pagination_payload(
        cls,
        payload: Any,
        pagination_contract: Any,
        *,
        response_headers: Any = None,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        if not isinstance(pagination_contract, dict):
            return None, cls._build_http_failure(
                error_code="http_pagination_contract_invalid",
                error_message="Strict HTTP pagination contract is invalid",
                strict=True,
            )

        mode = str(pagination_contract.get("mode") or "").strip()
        if mode == "none":
            return None, None
        if mode not in {"cursor", "offset", "page", "token", "link", "header"}:
            return None, cls._build_http_failure(
                error_code="http_pagination_contract_invalid",
                error_message="Strict HTTP pagination mode is invalid",
                detail={"mode": mode},
                strict=True,
            )

        items_path = str(pagination_contract.get("items_path") or "").strip()
        items_found, _ = cls._extract_response_path(payload, items_path)
        if not items_found:
            return None, cls._build_http_failure(
                error_code="http_pagination_items_path_missing",
                error_message="Declared HTTP pagination items path was not found",
                detail={"items_path": items_path},
                strict=True,
            )

        continuation_paths = {
            "cursor": ("next_cursor_path", "next_cursor"),
            "token": ("next_token_path", "next_token"),
            "page": ("next_page_path", "next_page"),
            "offset": ("next_path", "next_offset"),
            "link": ("next_link_path", "next_link"),
        }
        if mode == "header":
            next_header = str(pagination_contract.get("next_header") or "").strip()
            continuation = response_headers.get(next_header) if next_header and response_headers is not None else None
            pagination = {
                "mode": mode,
                "has_more": continuation not in (None, "", False),
            }
            if pagination["has_more"]:
                pagination["next_header"] = continuation
            return pagination, None

        path_key, result_key = continuation_paths.get(mode, ("next_path", "next"))
        continuation_path = pagination_contract.get(path_key) or pagination_contract.get("next_path")
        found, continuation = cls._extract_response_path(payload, continuation_path)
        if not found:
            continuation = None
        pagination = {
            "mode": mode,
            "has_more": continuation not in (None, "", False),
        }
        if pagination["has_more"]:
            pagination[result_key] = continuation
        return pagination, None

    @classmethod
    def _strict_partial_operand_value(
        cls,
        operand: Any,
        *,
        payload: Any,
        request_args: dict[str, Any] | None,
    ) -> int | None:
        if not isinstance(operand, dict):
            return None
        source = str(operand.get("source") or "").strip()
        path = str(operand.get("path") or "").strip()
        if not path:
            return None

        if source == "input_count":
            found, value = cls._extract_response_path(request_args or {}, path)
            if not found:
                return None
            if isinstance(value, (list, tuple, set, dict)):
                return len(value)
            if isinstance(value, str):
                return len([part for part in value.split(",") if part.strip()])
            return None

        found, value = cls._extract_response_path(payload, path)
        if not found:
            return None
        if source == "response_count":
            if isinstance(value, (list, tuple, set, dict)):
                return len(value)
            return None
        if source == "response_value" and isinstance(value, int) and not isinstance(value, bool):
            return value
        return None

    @classmethod
    def _strict_partial_success_payload(
        cls,
        contract: Any,
        *,
        payload: Any,
        request_args: dict[str, Any] | None,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        if contract is None:
            return None, None
        if not isinstance(contract, dict):
            return None, cls._build_http_failure(
                error_code="http_partial_success_contract_invalid",
                error_message="Strict HTTP partial-success contract is invalid",
                strict=True,
            )
        expected = cls._strict_partial_operand_value(
            contract.get("expected"),
            payload=payload,
            request_args=request_args,
        )
        actual = cls._strict_partial_operand_value(
            contract.get("actual"),
            payload=payload,
            request_args=request_args,
        )
        if expected is None or actual is None or expected < 0 or actual < 0 or actual > expected:
            return None, cls._build_http_failure(
                error_code="http_partial_success_contract_unresolved",
                error_message="Strict HTTP partial-success counts could not be resolved safely",
                detail={"expected_count": expected, "actual_count": actual},
                strict=True,
            )
        if actual == expected:
            return None, None
        return {
            "partial_success": True,
            "status": "partial_success",
            "reconciliation_required": True,
            "expected_count": expected,
            "actual_count": actual,
        }, None

    @classmethod
    def _process_strict_json_response(
        cls,
        payload: Any,
        provider: dict[str, Any],
        *,
        response_headers: Any = None,
        request_args: dict[str, Any] | None = None,
    ) -> HandlerResult:
        output_contract = provider.get("output_contract")
        if not isinstance(output_contract, dict):
            return cls._build_http_failure(
                error_code="http_output_contract_invalid",
                error_message="Strict HTTP output contract is invalid",
                strict=True,
            )

        mode = str(output_contract.get("mode") or "").strip()
        if mode == "extract":
            response_path = str(output_contract.get("response_path") or "").strip()
            found, data = cls._extract_response_path(payload, response_path)
            if not found:
                return cls._build_http_failure(
                    error_code="http_response_path_missing",
                    error_message="Declared HTTP response path was not found",
                    detail={"response_path": response_path},
                    strict=True,
                )
        elif mode == "provider_json" and output_contract.get("allow_full_provider_json") is True:
            data = payload
        else:
            return cls._build_http_failure(
                error_code="http_output_contract_invalid",
                error_message="Strict HTTP output contract mode is invalid",
                detail={"mode": mode},
                strict=True,
            )

        raw_max_chars = output_contract.get("max_chars")
        raw_max_items = output_contract.get("max_items")
        if isinstance(raw_max_chars, bool) or not isinstance(raw_max_chars, int) or raw_max_chars < 1:
            return cls._build_http_failure(
                error_code="http_output_contract_invalid",
                error_message="Strict HTTP output max_chars is invalid",
                strict=True,
            )
        max_items = raw_max_items if isinstance(raw_max_items, int) and not isinstance(raw_max_items, bool) else None
        bounded, truncated, items_received, items_returned = cls._strict_bound_data(
            data,
            max_items=max_items,
            max_chars=raw_max_chars,
        )
        if bounded is None:
            return cls._build_http_failure(
                error_code="http_output_limit_exceeded",
                error_message="Strict HTTP result exceeds the declared output limit",
                detail={"max_chars": raw_max_chars},
                strict=True,
            )

        pagination, pagination_error = cls._strict_pagination_payload(
            payload,
            provider.get("pagination_contract"),
            response_headers=response_headers,
        )
        if pagination_error is not None:
            return pagination_error

        partial_success, partial_error = cls._strict_partial_success_payload(
            output_contract.get("partial_success"),
            payload=payload,
            request_args=request_args,
        )
        if partial_error is not None:
            return partial_error

        result: dict[str, Any] = {
            "success": True,
            "status": "success",
            "data": bounded,
        }
        if pagination is not None:
            result["pagination"] = pagination
        if partial_success is not None:
            result.update(partial_success)
        if truncated:
            result["truncated"] = True
        if items_received is not None and (truncated or max_items is not None):
            result["items_received"] = items_received
            result["items_returned"] = items_returned
        return result

    @classmethod
    def _build_missing_env_failure(
        cls,
        missing_keys: list[str],
        *,
        location: str,
        hint: str,
        detail: dict[str, Any] | None = None,
        strict: bool = False,
    ) -> dict[str, Any]:
        keys = [str(key) for key in missing_keys]
        return cls._build_http_failure(
            error_code="http_missing_required_env",
            error_message=f"Missing required env key(s): {keys}",
            detail={
                "missing_env_keys": keys,
                "location": location,
                "hint": hint,
                **(detail or {}),
            },
            strict=strict,
        )

    async def _auth_mode_requirements_satisfied(
        self,
        requirements: dict[str, Any] | None,
        *,
        user_id=None,
        db=None,
    ) -> bool:
        if not isinstance(requirements, dict):
            return True

        all_env_keys = [str(key).strip() for key in requirements.get("all_env_keys", []) if str(key).strip()]
        any_env_keys = [str(key).strip() for key in requirements.get("any_env_keys", []) if str(key).strip()]

        for env_key in all_env_keys:
            value = await self._resolve_runtime_env_value(env_key, user_id=user_id, db=db)
            if value is None or str(value) == "":
                return False

        if any_env_keys:
            for env_key in any_env_keys:
                value = await self._resolve_runtime_env_value(env_key, user_id=user_id, db=db)
                if value is not None and str(value) != "":
                    return True
            return False

        return True

    async def _resolve_effective_auth_mode(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        *,
        user_id=None,
        db=None,
    ) -> str | None:
        requested_mode = str(args.get("auth_mode") or provider.get("default_auth_mode") or "").strip()
        if requested_mode and requested_mode.lower() != "auto":
            return requested_mode

        requirements_map = provider.get("auth_mode_requirements")
        if not isinstance(requirements_map, dict):
            return requested_mode or None

        priority = provider.get("auto_auth_mode_priority")
        if not isinstance(priority, list) or not priority:
            priority = list(requirements_map.keys())

        for raw_mode in priority:
            mode = str(raw_mode or "").strip()
            if not mode:
                continue
            requirements = requirements_map.get(mode)
            if await self._auth_mode_requirements_satisfied(requirements, user_id=user_id, db=db):
                logger.info("[HTTP] Auto-selected auth_mode: %s", mode)
                return mode

        return requested_mode or None

    def _apply_request_mode_overrides(
        self,
        provider: dict[str, Any],
        auth_mode: str | None,
    ) -> dict[str, Any]:
        overrides = provider.get("auth_mode_overrides")
        if not isinstance(overrides, dict) or not auth_mode:
            return provider

        selected = overrides.get(auth_mode)
        if not isinstance(selected, dict):
            return provider

        merged = deep_merge(
            clone_json_value(provider),
            clone_json_value(selected),
            context="http_provider.auth_mode_overrides",
        )
        # These sections describe whole request contracts; mode overrides must be able
        # to replace them rather than accidentally retaining API-key headers/body pieces.
        for replace_key in ("headers", "body_template", "async_operation", "query", "query_params"):
            if replace_key in selected:
                merged[replace_key] = clone_json_value(selected[replace_key])
        merged.pop("auth_mode_overrides", None)
        logger.info("[HTTP] Applied auth_mode override: %s", auth_mode)
        return merged

    @staticmethod
    def _apply_url_path_input_defaults(
        url_template: str,
        args: dict[str, Any],
        manual: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Materialize manifest defaults needed to render URL path placeholders.

        HTTP provider URLs may contain ``{field}`` placeholders while the public
        input schema declares a default for that field. Schema defaults are
        descriptive and are not guaranteed to be injected by every executor
        path, so URL rendering must apply the owning manifest default itself.
        Only placeholders present in the URL are considered; body/query defaults
        remain owned by their existing request builders.
        """

        normalized = dict(args or {})
        if not isinstance(manual, dict):
            return normalized
        properties = ((manual.get("inputs") or {}).get("properties") or {})
        if not isinstance(properties, dict):
            return normalized
        for raw_path in re.findall(r"(?<!\$)\{([^}]+)\}", str(url_template or "")):
            top_level = str(raw_path or "").split(".", 1)[0]
            if not top_level or top_level in normalized:
                continue
            field_schema = properties.get(top_level)
            if isinstance(field_schema, dict) and "default" in field_schema:
                normalized[top_level] = clone_json_value(field_schema["default"])
        return normalized

    async def _find_missing_query_env_keys(
        self,
        provider: dict[str, Any] | None,
        *,
        user_id=None,
        db=None,
    ) -> tuple[list[str], list[str]]:
        """Preflight query-template env references before request dispatch."""
        if not isinstance(provider, dict):
            return [], []

        query_template = provider.get("query")
        if not isinstance(query_template, dict):
            query_template = provider.get("query_params")
        if not isinstance(query_template, dict):
            return [], []

        env_to_query_keys: dict[str, set[str]] = {}
        for raw_query_key, value in query_template.items():
            if not isinstance(value, str):
                continue
            for match in re.finditer(r"\$\{env\.([^}]+)\}", value):
                env_key = match.group(1).strip()
                if env_key:
                    env_to_query_keys.setdefault(env_key, set()).add(str(raw_query_key))

        missing: list[str] = []
        query_keys: set[str] = set()
        for env_key in sorted(env_to_query_keys):
            value = await self._resolve_runtime_env_value(env_key, user_id=user_id, db=db)
            if value is None or str(value) == "":
                missing.append(env_key)
                query_keys.update(env_to_query_keys[env_key])
        return missing, sorted(query_keys)

    @staticmethod
    def _is_coupang_cea_hmac_provider(provider: dict[str, Any] | None) -> bool:
        if not isinstance(provider, dict):
            return False
        return str(provider.get("authorization_strategy") or "").strip().lower() == "coupang_cea_hmac"

    async def _prepare_coupang_signed_request(
        self,
        *,
        provider: dict[str, Any],
        method: str,
        url_template: str,
        args: dict[str, Any],
        manual: dict[str, Any] | None,
        user_id=None,
        db=None,
    ) -> tuple[Any | None, dict[str, str] | None, dict[str, Any] | None]:
        """Freeze Coupang path/query bytes once and sign that exact request target."""
        if method not in {"GET", "DELETE"}:
            return None, None, self._build_http_failure(
                error_code="http_coupang_unsupported_method",
                error_message="Coupang CEA HMAC transport currently supports read-only GET/DELETE requests only",
                method=method,
                strict=self._is_strict_http_provider(provider),
            )

        resolved_credentials: dict[str, str] = {}
        missing_credentials: list[str] = []
        for env_key in COUPANG_CREDENTIAL_ENV_KEYS:
            value = await self._resolve_runtime_env_value(env_key, user_id=user_id, db=db)
            if value is None or not str(value).strip():
                missing_credentials.append(env_key)
                continue
            resolved_credentials[env_key] = str(value).strip()
        if missing_credentials:
            return None, None, self._build_missing_env_failure(
                missing_credentials,
                location="coupang_credentials",
                hint="Configure the complete Coupang vendor ID, access key, and secret key credential set.",
                strict=self._is_strict_http_provider(provider),
            )

        parsed_template = urlsplit(str(url_template or ""))
        if parsed_template.scheme.lower() != "https" or parsed_template.netloc.lower() != "api-gateway.coupang.com":
            return None, None, self._build_http_failure(
                error_code="http_coupang_unapproved_origin",
                error_message="Coupang CEA HMAC requests must use the official API Gateway origin",
                method=method,
                url=url_template,
                detail={"allowed_origin": COUPANG_BASE_URL},
                strict=self._is_strict_http_provider(provider),
            )
        if parsed_template.query or parsed_template.fragment:
            return None, None, self._build_http_failure(
                error_code="http_coupang_invalid_url_template",
                error_message="Coupang URL templates must not contain a prebuilt query or fragment",
                method=method,
                url=url_template,
                strict=self._is_strict_http_provider(provider),
            )

        path_template = parsed_template.path or "/"
        path_params_used: set[str] = set()
        rendered_path = path_template
        for raw_key in re.findall(r"(?<!\$)\{([^{}]+)\}", path_template):
            key = str(raw_key or "").strip()
            if key == "vendorId":
                value = resolved_credentials[COUPANG_VENDOR_ID_ENV]
            else:
                value = args.get(key)
                if value is None and "." in key and hasattr(self, "_get_nested_value"):
                    value = self._get_nested_value(args, key)
                if value is not None:
                    path_params_used.add(key)
                    if "." in key:
                        path_params_used.add(key.split(".", 1)[0])
            if value is None or str(value) == "":
                return None, None, self._build_http_failure(
                    error_code="http_missing_path_params",
                    error_message=f"Missing URL path parameter: {key}",
                    method=method,
                    url=url_template,
                    detail={"missing_params": [key]},
                    strict=self._is_strict_http_provider(provider),
                )
            rendered_path = rendered_path.replace(f"{{{key}}}", encode_coupang_path_segment(value))

        if "{" in rendered_path or "}" in rendered_path:
            missing_params = re.findall(r"(?<!\$)\{([^}]+)\}", rendered_path)
            return None, None, self._build_http_failure(
                error_code="http_missing_path_params",
                error_message=f"Missing URL path parameter(s): {missing_params}",
                method=method,
                url=url_template,
                detail={"missing_params": missing_params},
                strict=self._is_strict_http_provider(provider),
            )

        params = await self._prepare_query_params(
            args,
            manual,
            path_params_used,
            provider,
            user_id,
            db,
        )
        query_order = provider.get("query_order")
        if not isinstance(query_order, list) or any(not isinstance(key, str) or not key.strip() for key in query_order):
            return None, None, self._build_http_failure(
                error_code="http_coupang_query_order_invalid",
                error_message="Coupang CEA HMAC provider requires an explicit query_order array",
                method=method,
                url=url_template,
                strict=self._is_strict_http_provider(provider),
            )
        try:
            query_pairs = resolve_coupang_query_pairs(query_order, params)
            signed = freeze_coupang_signed_request(
                method=method,
                path=rendered_path,
                query_pairs=query_pairs,
                access_key=resolved_credentials[COUPANG_ACCESS_KEY_ENV],
                secret_key=resolved_credentials[COUPANG_SECRET_KEY_ENV],
            )
        except ValueError as exc:
            return None, None, self._build_http_failure(
                error_code="http_coupang_signing_contract_error",
                error_message=str(exc),
                method=method,
                url=url_template,
                strict=self._is_strict_http_provider(provider),
            )

        signed_headers = {
            "Authorization": signed.authorization,
            "Content-Type": "application/json;charset=UTF-8",
        }
        return signed, signed_headers, None

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any] | None = None,
        context: HandlerContext | None = None,
        # Legacy parameters for backward compatibility
        user_id=None,
        db=None,
    ) -> HandlerResult:
        # HandlerContext에서 값 추출 (우선) 또는 deprecated 파라미터 사용
        if context:
            user_id = context.user_id or user_id
            db = context.db or db

        try:
            logger.info("[HTTP] Handler execution started")
            effective_auth_mode = await self._resolve_effective_auth_mode(
                provider,
                args or {},
                user_id=user_id,
                db=db,
            )
            provider = self._apply_request_mode_overrides(provider, effective_auth_mode)

            method = (provider.get("http_method") or provider.get("method") or "GET").upper()
            url_template = provider.get("url_template") or provider.get("url")

            if not url_template:
                return self._build_http_failure(
                    error_code="http_missing_provider_url",
                    error_message="Missing provider URL",
                    method=provider.get("http_method") or provider.get("method") or "GET",
                    strict=self._is_strict_http_provider(provider),
                )

            args = self._apply_url_path_input_defaults(str(url_template), dict(args or {}), manual)
            is_coupang_request = self._is_coupang_cea_hmac_provider(provider)
            coupang_signed_request = None

            if is_coupang_request:
                coupang_signed_request, headers, coupang_failure = await self._prepare_coupang_signed_request(
                    provider=provider,
                    method=method,
                    url_template=str(url_template),
                    args=args,
                    manual=manual,
                    user_id=user_id,
                    db=db,
                )
                if coupang_failure is not None:
                    return coupang_failure
                url = coupang_signed_request.url
                path_params_used: set[str] = set()
            else:
                raw_headers = provider.get("headers") or {}
                headers, missing_header_env_keys = await self._prepare_headers(
                    raw_headers, args, manual, user_id, db, provider=provider
                )
                if missing_header_env_keys:
                    if "ACCESS_TOKEN" in missing_header_env_keys and any(
                        "${ACCESS_TOKEN}" in str(value) for value in raw_headers.values()
                    ):
                        metadata = (manual or {}).get("metadata", {}) if isinstance(manual, dict) else {}
                        return self._build_http_failure(
                            error_code="http_missing_connector_access_token",
                            error_message="Missing connector access token for Authorization header",
                            detail={
                                "missing_env_keys": missing_header_env_keys,
                                "location": "headers",
                                "connector_id": metadata.get("connector_id") if isinstance(metadata, dict) else None,
                                "header_keys": sorted(raw_headers.keys()),
                            },
                            strict=self._is_strict_http_provider(provider),
                        )
                    return self._build_missing_env_failure(
                        missing_header_env_keys,
                        location="headers",
                        hint="env_keys에 선언된 키를 사용자 환경변수/secret에 등록하세요.",
                        detail={"header_keys": sorted(raw_headers.keys())},
                        strict=self._is_strict_http_provider(provider),
                    )
                resolved_url_template, missing_env_keys = await self._resolve_url_template_expressions(
                    url_template,
                    args,
                    user_id=user_id,
                    db=db,
                )
                if missing_env_keys:
                    return self._build_missing_env_failure(
                        missing_env_keys,
                        location="url_template",
                        hint="env_keys에 선언된 키를 사용자 환경변수/secret에 등록하세요.",
                        detail={"url_template": str(url_template)},
                        strict=self._is_strict_http_provider(provider),
                    )

                url, path_params_used = self._render_url(resolved_url_template, args, manual)

                origin_failure = self._validate_strict_request_origin(
                    provider,
                    method=method,
                    url=url,
                )
                if origin_failure is not None:
                    return origin_failure

                missing_query_env_keys, missing_query_keys = await self._find_missing_query_env_keys(
                    provider,
                    user_id=user_id,
                    db=db,
                )
                if missing_query_env_keys:
                    return self._build_missing_env_failure(
                        missing_query_env_keys,
                        location="query",
                        hint="env_keys에 선언된 키를 사용자 환경변수/secret에 등록하세요.",
                        detail={"query_keys": missing_query_keys},
                        strict=self._is_strict_http_provider(provider),
                    )

            async_config = provider.get("async_operation", {})
            params = None
            body = None
            content_type = provider.get("content_type", "application/json")
            if method in {"GET", "DELETE"}:
                if not is_coupang_request:
                    params = await self._prepare_query_params(args, manual, path_params_used, provider, user_id, db)
            else:
                if isinstance(provider.get("query"), dict) or isinstance(provider.get("query_params"), dict):
                    params = await self._prepare_query_params(args, manual, path_params_used, provider, user_id, db)
                if not bool(provider.get("omit_body")):
                    body = self._prepare_request_body(args, provider, manual)

            await self._release_db_transaction_before_remote_wait(db)

            is_async = async_config.get("enabled", False)

            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                missing_params: list[str] = []
                if "{" in url and "}" in url:
                    missing_params = re.findall(r"(?<!\$)\{([^}]+)\}", url)
                if missing_params:
                    available_args = list(args.keys()) if args else []
                    return self._build_http_failure(
                        error_code="http_missing_path_params",
                        error_message=f"Missing URL path parameter(s): {missing_params}",
                        method=method,
                        url=url,
                        detail={
                            "missing_params": missing_params,
                            "available_args": available_args,
                            "hint": "URL에서 {param} 형식을 사용하세요. ${inputs.param}은 body_template에서만 사용됩니다.",
                        },

                        strict=self._is_strict_http_provider(provider),
                    )

                if method in {"GET", "DELETE"}:
                    if is_coupang_request:
                        logger.info(
                            "[HTTP] Coupang signed request: method=%s endpoint=%s",
                            method,
                            summarize_url_for_log(url_template),
                        )
                        # The signer already froze the exact RFC3986 query bytes in
                        # the URL. Passing params= here would rebuild or reorder them.
                        resp = await client.request(method, url, headers=headers)
                    else:
                        logger.info(
                            "[HTTP] Request: method=%s endpoint=%s params=%s",
                            method,
                            summarize_url_for_log(url),
                            summarize_tool_args(params),
                        )
                        resp = await client.request(method, url, params=params, headers=headers)
                else:
                    if bool(provider.get("omit_body")):
                        logger.info(
                            "[HTTP] Request: method=%s endpoint=%s params=%s body=omitted",
                            method,
                            summarize_url_for_log(url),
                            summarize_tool_args(params),
                        )
                        resp = await client.request(method, url, params=params, headers=headers)
                    elif content_type == "multipart/form-data":
                        form_headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
                        file_fields_config = provider.get("multipart_file_fields", {})
                        multipart_data = self._prepare_multipart_data(body, file_fields_config, manual)
                        logger.info(
                            "[HTTP] Request: method=%s endpoint=%s multipart=%s",
                            method,
                            summarize_url_for_log(url),
                            summarize_tool_args(multipart_data),
                        )
                        resp = await client.request(method, url, params=params, files=multipart_data, headers=form_headers)
                    elif content_type.startswith("application/x-www-form-urlencoded"):
                        form_body = self._prepare_form_urlencoded_body(body)
                        logger.info(
                            "[HTTP] Request: method=%s endpoint=%s form_body=%s",
                            method,
                            summarize_url_for_log(url),
                            summarize_tool_args(form_body),
                        )
                        resp = await client.request(method, url, params=params, data=form_body, headers=headers)
                    else:
                        logger.info(
                            "[HTTP] Request: method=%s endpoint=%s body=%s",
                            method,
                            summarize_url_for_log(url),
                            summarize_tool_args(body),
                        )
                        resp = await client.request(method, url, params=params, json=body, headers=headers)

                if is_async and resp.status_code < 400:
                    return await self._handle_async_operation(
                        client,
                        resp,
                        async_config,
                        headers,
                        args,
                        provider=provider,
                        user_id=user_id,
                        db=db,
                    )

                return self._process_response(resp, provider, request_args=args)

        except httpx.TimeoutException as e:
            logger.error("HTTP execution timed out: error_type=%s", type(e).__name__)
            return self._build_http_failure(
                error_code="http_timeout",
                error_message=f"HTTP request timed out after {self.timeout_seconds}s",
                method=(provider or {}).get("http_method") or (provider or {}).get("method"),
                url=(provider or {}).get("url_template") or (provider or {}).get("url"),
                detail={"exception_type": e.__class__.__name__},
                strict=self._is_strict_http_provider(provider),
            )
        except Exception as e:
            logger.error("HTTP execution failed: error_type=%s", type(e).__name__)
            return self._build_http_failure(
                error_code="http_execution_error",
                error_message=str(e),
                method=(provider or {}).get("http_method") or (provider or {}).get("method"),
                url=(provider or {}).get("url_template") or (provider or {}).get("url"),
                detail={"exception_type": e.__class__.__name__},
                strict=self._is_strict_http_provider(provider),
            )

    def _process_response(
        self,
        resp: httpx.Response,
        provider: dict[str, Any] | None = None,
        *,
        request_args: dict[str, Any] | None = None,
    ) -> HandlerResult:
        strict = self._is_strict_http_provider(provider)
        if resp.status_code >= 400:
            request_method = None
            try:
                request_method = resp.request.method
            except RuntimeError:
                request_method = None
            error_url = (
                (provider or {}).get("url_template") or (provider or {}).get("url")
                if self._is_coupang_cea_hmac_provider(provider)
                else self._response_url(resp)
            )
            return self._build_http_failure(
                error_code="http_status_error",
                error_message=f"HTTP request failed with status {resp.status_code}",
                status_code=resp.status_code,
                method=request_method,
                url=error_url,
                response_preview=resp.text,
                strict=strict,
            )

        output_contract = (provider or {}).get("output_contract")
        output_mode = str(output_contract.get("mode") or "").strip() if isinstance(output_contract, dict) else ""
        if strict and output_mode == "empty_success":
            if not resp.content or not resp.text.strip():
                return {
                    "success": True,
                    "status": "success",
                    "data": None,
                    "status_code": resp.status_code,
                }
            return self._build_http_failure(
                error_code="http_response_expected_empty",
                error_message="Strict HTTP response was expected to have an empty body",
                status_code=resp.status_code,
                detail={"content_type": resp.headers.get("content-type") or None},
                response_preview=resp.text,
                strict=True,
            )

        content_type = resp.headers.get("content-type", "").lower()
        if "application/json" in content_type:
            try:
                payload = resp.json()
                rendered_error = self._render_json_contract_error(payload, provider)
                if rendered_error is not None:
                    return rendered_error
                if strict:
                    return self._process_strict_json_response(
                        payload,
                        provider or {},
                        response_headers=resp.headers,
                        request_args=request_args,
                    )

                response_path = str((provider or {}).get("response_path") or "").strip()
                if response_path:
                    normalized_path = response_path
                    if normalized_path == "$":
                        extracted = payload
                    else:
                        if normalized_path.startswith("$."):
                            normalized_path = normalized_path[2:]
                        elif normalized_path.startswith("$"):
                            normalized_path = normalized_path[1:]
                        normalized_path = normalized_path.lstrip(".")
                        extracted = payload if not normalized_path else self._get_nested_value(payload, normalized_path)
                    if extracted is not None:
                        if isinstance(extracted, str):
                            return extracted
                        return json.dumps(extracted, ensure_ascii=False, indent=2)

                return json.dumps(payload, ensure_ascii=False, indent=2)
            except json.JSONDecodeError:
                if strict:
                    return self._build_http_failure(
                        error_code="http_response_parse_error",
                        error_message="Strict HTTP response was not valid JSON",
                        response_preview=resp.text,
                        strict=True,
                    )
                return resp.text

        if strict:
            return self._build_http_failure(
                error_code="http_response_content_type_error",
                error_message="Strict HTTP response must use application/json",
                detail={"content_type": content_type or None},
                response_preview=resp.text,
                strict=True,
            )
        return resp.text

    def _render_json_contract_error(self, payload: Any, provider: dict[str, Any] | None = None) -> dict[str, Any] | None:
        if not isinstance(payload, dict) or not isinstance(provider, dict):
            return None

        legacy_rendered = self._render_legacy_ok_false_error(payload, provider)
        if legacy_rendered is not None:
            return legacy_rendered

        for contract in self._iter_json_error_contracts(provider.get("json_error_contract")):
            code_path = str(contract.get("code_path") or "").strip()
            if not code_path:
                continue

            code_value = self._get_value_at_path(payload, code_path)
            success_values = contract.get("success_values", [0, "0"])
            if code_value in success_values:
                continue

            code = str(code_value if code_value is not None else "upstream_error").strip() or "upstream_error"
            status = self._resolve_error_status(code, contract.get("status_map"), contract.get("default_status", 400))
            message = self._resolve_error_message(payload, str(contract.get("message_path") or "").strip(), fallback=code)
            return self._build_http_failure(
                error_code="http_upstream_contract_error",
                error_message=message,
                status_code=status,
                detail={"upstream_code": code},
                strict=self._is_strict_http_provider(provider),
            )

        return None

    def _iter_json_error_contracts(self, contract_config: Any) -> list[dict[str, Any]]:
        if isinstance(contract_config, dict):
            return [contract_config]
        if isinstance(contract_config, list):
            return [item for item in contract_config if isinstance(item, dict)]
        return []

    def _render_legacy_ok_false_error(self, payload: dict[str, Any], provider: dict[str, Any]) -> dict[str, Any] | None:
        if provider.get("treat_ok_false_as_error") is not True:
            return None
        if payload.get("ok") is not False:
            return None

        code = str(payload.get("error") or "upstream_error").strip() or "upstream_error"
        status = self._resolve_error_status(code, provider.get("error_status_map"), 400)
        message = str(payload.get("message") or payload.get("error_description") or code).strip() or code
        extra_parts: list[str] = [f"code={code}"]
        needed = payload.get("needed")
        if isinstance(needed, str) and needed.strip():
            extra_parts.append(f"needed={needed.strip()}")
        provided = payload.get("provided")
        if isinstance(provided, str) and provided.strip():
            extra_parts.append(f"provided={provided.strip()}")
        api_error_hints = provider.get("api_error_hints")
        if isinstance(api_error_hints, dict):
            hint = api_error_hints.get(code)
            if isinstance(hint, str) and hint.strip():
                extra_parts.append(f"hint={hint.strip()}")
        return self._build_http_failure(
            error_code="http_upstream_contract_error",
            error_message=message,
            status_code=status,
            detail={"upstream_code": code, "extra": extra_parts},
            strict=self._is_strict_http_provider(provider),
        )

    def _resolve_error_status(self, code: str, status_map: Any, default_status: Any) -> int:
        status = 400
        try:
            status = int(default_status)
        except Exception:
            status = 400

        if isinstance(status_map, dict):
            mapped = status_map.get(code)
            try:
                if mapped is not None:
                    status = int(mapped)
            except Exception:
                status = status
        return status

    def _resolve_error_message(self, payload: dict[str, Any], message_path: str, *, fallback: str) -> str:
        if message_path:
            message_value = self._get_value_at_path(payload, message_path)
            if isinstance(message_value, str) and message_value.strip():
                return message_value.strip()
        return fallback

    def _get_value_at_path(self, payload: dict[str, Any], path: str) -> Any:
        if not path:
            return None
        if "." in path or "[" in path:
            return self._get_nested_value(payload, path)
        return payload.get(path)

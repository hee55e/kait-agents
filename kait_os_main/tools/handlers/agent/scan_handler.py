from __future__ import annotations

import logging
import re
from difflib import SequenceMatcher
from typing import Any
from uuid import UUID

from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.services.system.config_provider import load_ai_network_config
from kait_os_main.services.system.config_provider.core import category_allowed_by_prefixes
from kait_os_main.tools.handlers.agent.network_policy import (
    ai_network_policy_denial,
    require_ai_network_approval,
)
from kait_os_main.tools.handlers.agent.uuid_utils import parse_uuid_optional
from kait_os_main.tools.handlers.common.hitl_preapproval import is_hitl_preapproved
from kait_os_main.utils.text_truncation import truncate_text_middle

logger = logging.getLogger(__name__)

_DEFAULT_MATCH_FIELDS = ("name", "description", "purpose", "category", "tags")
_ALLOWED_MATCH_FIELDS = {"name", "description", "purpose", "category", "tags"}
_DEFAULT_RESPONSE_FIELDS = ("ai_instance_id", "name")
_ALLOWED_RESPONSE_FIELDS = {"ai_instance_id", "name", "description", "purpose", "category", "tags"}
_ALLOWED_SCAN_MODES = {"discover", "search", "target"}
_DEFAULT_MAX_RESULTS = 50
_MAX_RESULTS_HARD_LIMIT = 200
_MAX_DESCRIPTION_CHARS_HARD_LIMIT = 2000
_TOKEN_PATTERN = re.compile(r"[0-9A-Za-z가-힣]+")
_NON_AI_CONTEXT_ID_KEYS = ("user_id", "session_id", "processor_id", "current_processor_id", "execution_id")
_QUERY_STOPWORDS = {
    "a",
    "an",
    "and",
    "for",
    "of",
    "the",
    "to",
    "with",
    "in",
    "on",
    "at",
    "is",
    "are",
    "be",
}
_QUERY_SYNONYM_GROUPS = (
    {
        "image",
        "images",
        "img",
        "picture",
        "pictures",
        "photo",
        "photos",
        "visual",
        "drawing",
        "drawings",
        "draw",
        "illustration",
        "illustrations",
        "illustrate",
        "art",
        "artwork",
        "이미지",
        "그림",
        "사진",
        "일러스트",
        "삽화",
    },
    {
        "generate",
        "generated",
        "generation",
        "generative",
        "create",
        "created",
        "creation",
        "make",
        "maker",
        "생성",
        "제작",
        "만들기",
    },
    {
        "search",
        "find",
        "lookup",
        "discover",
        "scan",
        "검색",
        "탐색",
        "찾기",
    },
)
_FUZZY_MATCH_MIN_LEN = 5
_FUZZY_MATCH_RATIO = 0.75


def _error(message: str, error_code: str) -> dict[str, Any]:
    return {
        "success": False,
        "error": message,
        "error_code": error_code,
    }


def _validation_error(
    message: str,
    *,
    field: str,
    expected: str,
    received: Any,
    minimum: int | None = None,
    maximum: int | None = None,
) -> dict[str, Any]:
    detail: dict[str, Any] = {
        "field": field,
        "expected": expected,
        "received": received,
    }
    if minimum is not None:
        detail["minimum"] = minimum
    if maximum is not None:
        detail["maximum"] = maximum
    payload = _error(message, "validation_failed")
    payload["error_detail"] = detail
    return payload



def _is_hitl_preapproved(context: dict[str, Any], tool_name: str) -> bool:
    return is_hitl_preapproved(context, tool_name)


def _enforce_ai_network_action_policy(
    *,
    config: Any,
    action: str,
    params: dict[str, Any],
    context: dict[str, Any],
) -> dict[str, Any] | None:
    """Primitive envelope over the shared AI-network gate (network_policy.py).

    Deny decisions (dangerous_actions deny, master switch, scan.enabled) run
    before the ``ask`` approval.
    """

    denial = ai_network_policy_denial(
        config,
        policy_key=action,
        denied_subject=f"action '{action}'",
        check_subsystem=True,
    )
    if denial is not None:
        return _error(*denial)
    require_ai_network_approval(
        config,
        context,
        policy_key=action,
        skeleton_args=params,
        approval_subject=f"action '{action}'",
    )
    return None


def _is_category_allowed_by_prefixes(ai_instance: Any, prefixes: list[str]) -> bool:
    return category_allowed_by_prefixes(getattr(ai_instance, "category", ""), prefixes)

def _collect_reserved_context_id_conflicts(
    *,
    context: dict[str, Any],
    target_id_set: set[str],
) -> tuple[list[str], list[str]]:
    conflicting_keys: list[str] = []
    conflicting_ids: list[str] = []
    if not target_id_set:
        return conflicting_keys, conflicting_ids

    for key in _NON_AI_CONTEXT_ID_KEYS:
        candidate = parse_uuid_optional(context.get(key))
        if candidate is None:
            continue
        candidate_str = str(candidate)
        if candidate_str in target_id_set:
            conflicting_keys.append(key)
            conflicting_ids.append(candidate_str)

    return sorted(set(conflicting_keys)), sorted(set(conflicting_ids))


def _normalize_scan_mode(value: Any) -> str | None:
    mode = str(value or "").strip().lower()
    if mode in _ALLOWED_SCAN_MODES:
        return mode
    return None


def _parse_cursor(value: Any) -> tuple[int | None, dict[str, Any] | None]:
    if value is None:
        return 0, None
    if isinstance(value, bool) or not isinstance(value, int):
        return None, _validation_error(
            "cursor must be an integer >= 0.",
            field="cursor",
            expected="integer >= 0",
            received=value,
            minimum=0,
        )
    if value < 0:
        return None, _validation_error(
            "cursor must be >= 0.",
            field="cursor",
            expected="integer >= 0",
            received=value,
            minimum=0,
        )
    return value, None


def _ai_sort_timestamp(ai_instance: Any) -> float:
    timestamp_value = getattr(ai_instance, "updated_at", None) or getattr(ai_instance, "created_at", None)
    if timestamp_value is None:
        return float("-inf")
    if hasattr(timestamp_value, "timestamp"):
        try:
            return float(timestamp_value.timestamp())
        except (TypeError, ValueError, OverflowError, OSError):
            return float("-inf")
    try:
        return float(timestamp_value)
    except (TypeError, ValueError):
        return float("-inf")


def _sort_ai_instances(ai_instances: list[Any]) -> list[Any]:
    return sorted(
        sorted(ai_instances, key=lambda item: str(getattr(item, "ai_instance_id", ""))),
        key=_ai_sort_timestamp,
        reverse=True,
    )


def _parse_uuid_list(value: Any) -> list[UUID] | None:
    if value is None:
        return []
    if not isinstance(value, list):
        return None

    parsed: list[UUID] = []
    for item in value:
        item_uuid = parse_uuid_optional(item)
        if item_uuid is None:
            return None
        parsed.append(item_uuid)
    return parsed


def _configured_default_match_fields(ai_network_config: Any) -> list[str]:
    configured = getattr(getattr(ai_network_config, "scan", None), "allowed_match_fields", None)
    if isinstance(configured, str):
        raw_fields = [field.strip().lower() for field in configured.split(",") if field.strip()]
    elif isinstance(configured, list):
        raw_fields = [str(field).strip().lower() for field in configured if str(field).strip()]
    else:
        raw_fields = list(_DEFAULT_MATCH_FIELDS)

    deduped: list[str] = []
    for field in raw_fields:
        if field in _ALLOWED_MATCH_FIELDS and field not in deduped:
            deduped.append(field)
    return deduped or list(_DEFAULT_MATCH_FIELDS)


def _parse_match_fields(value: Any, *, default_fields: list[str] | None = None) -> list[str] | None:
    defaults = list(default_fields or _DEFAULT_MATCH_FIELDS)
    if value is None:
        return defaults

    if isinstance(value, str):
        requested = [field.strip().lower() for field in value.split(",") if field.strip()]
    elif isinstance(value, list):
        requested = [str(field).strip().lower() for field in value if str(field).strip()]
    else:
        return None

    if not requested:
        return defaults

    deduped: list[str] = []
    for field in requested:
        if field not in _ALLOWED_MATCH_FIELDS:
            return None
        if field not in deduped:
            deduped.append(field)
    return deduped


def _parse_max_results(value: Any, *, maximum: int = _MAX_RESULTS_HARD_LIMIT) -> tuple[int | None, dict[str, Any] | None]:
    maximum = max(1, min(int(maximum), _MAX_RESULTS_HARD_LIMIT))
    if value is None:
        return min(_DEFAULT_MAX_RESULTS, maximum), None
    if isinstance(value, bool) or not isinstance(value, int):
        return None, _validation_error(
            f"max_results must be an integer between 1 and {maximum}.",
            field="max_results",
            expected=f"integer 1..{maximum}",
            received=value,
            minimum=1,
            maximum=maximum,
        )
    if value < 1 or value > maximum:
        return None, _validation_error(
            f"max_results must be between 1 and {maximum}.",
            field="max_results",
            expected=f"integer 1..{maximum}",
            received=value,
            minimum=1,
            maximum=maximum,
        )
    return value, None


def _parse_description_max_chars(
    value: Any,
    *,
    maximum: int = _MAX_DESCRIPTION_CHARS_HARD_LIMIT,
) -> tuple[int | None, dict[str, Any] | None]:
    maximum = max(1, min(int(maximum), _MAX_DESCRIPTION_CHARS_HARD_LIMIT))
    if value is None:
        return None, None
    if isinstance(value, bool) or not isinstance(value, int):
        return None, _validation_error(
            f"description_max_chars must be an integer between 1 and {maximum}.",
            field="description_max_chars",
            expected=f"integer 1..{maximum}",
            received=value,
            minimum=1,
            maximum=maximum,
        )
    if value < 1 or value > maximum:
        return None, _validation_error(
            f"description_max_chars must be between 1 and {maximum}.",
            field="description_max_chars",
            expected=f"integer 1..{maximum}",
            received=value,
            minimum=1,
            maximum=maximum,
        )
    return value, None


def _parse_response_fields(
    value: Any,
    *,
    include_capability_details: bool,
) -> list[str] | None:
    if value is None:
        base = list(_DEFAULT_RESPONSE_FIELDS)
        if include_capability_details:
            base.extend(["category", "tags"])
        deduped: list[str] = []
        for field in base:
            if field not in deduped:
                deduped.append(field)
        return deduped

    if isinstance(value, str):
        requested = [field.strip().lower() for field in value.split(",") if field.strip()]
    elif isinstance(value, list):
        requested = [str(field).strip().lower() for field in value if str(field).strip()]
    else:
        return None

    if not requested:
        return _parse_response_fields(None, include_capability_details=include_capability_details)

    deduped: list[str] = []
    for field in requested:
        if field not in _ALLOWED_RESPONSE_FIELDS:
            return None
        if field not in deduped:
            deduped.append(field)

    if include_capability_details:
        for field in ("category", "tags"):
            if field not in deduped:
                deduped.append(field)

    return deduped


def _build_alias_index() -> dict[str, set[str]]:
    index: dict[str, set[str]] = {}
    for group in _QUERY_SYNONYM_GROUPS:
        normalized_group = {str(token).casefold() for token in group if str(token).strip()}
        for token in normalized_group:
            index[token] = normalized_group
    return index


_TOKEN_ALIAS_INDEX = _build_alias_index()


def _tokenize_for_match(value: str) -> list[str]:
    return [match.group(0).casefold() for match in _TOKEN_PATTERN.finditer(str(value or ""))]


def _dedupe_ordered(tokens: list[str]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        if not token or token in seen:
            continue
        seen.add(token)
        deduped.append(token)
    return deduped


def _extract_query_tokens(query: str) -> list[str]:
    tokens = _tokenize_for_match(query)
    filtered = [
        token
        for token in tokens
        if len(token) > 1 and (token not in _QUERY_STOPWORDS or not token.isascii())
    ]
    return _dedupe_ordered(filtered if filtered else tokens)


def _expand_query_token(token: str) -> set[str]:
    aliases = _TOKEN_ALIAS_INDEX.get(token)
    if aliases:
        return aliases
    return {token}


def _is_fuzzy_token_match(left: str, right: str) -> bool:
    if len(left) < _FUZZY_MATCH_MIN_LEN or len(right) < _FUZZY_MATCH_MIN_LEN:
        return False
    if abs(len(left) - len(right)) > 6:
        return False
    return SequenceMatcher(None, left, right).ratio() >= _FUZZY_MATCH_RATIO


def _query_token_matches_haystack(
    *,
    token: str,
    haystack: str,
    haystack_tokens: list[str],
    haystack_token_set: set[str],
) -> bool:
    for alias in _expand_query_token(token):
        if alias in haystack_token_set:
            return True
        if len(alias) >= 3 and alias in haystack:
            return True
        for hay_token in haystack_tokens:
            if _is_fuzzy_token_match(alias, hay_token):
                return True
    return False


def _build_search_blob(ai_instance: Any, match_fields: list[str]) -> str:
    chunks: list[str] = []
    if "name" in match_fields:
        chunks.append(str(getattr(ai_instance, "name", "") or ""))
    if "description" in match_fields:
        chunks.append(str(getattr(ai_instance, "description", "") or ""))
    if "purpose" in match_fields:
        chunks.append(str(getattr(ai_instance, "purpose", "") or ""))
    if "category" in match_fields:
        chunks.append(str(getattr(ai_instance, "category", "") or ""))
    if "tags" in match_fields:
        tags = getattr(ai_instance, "tags", []) or []
        chunks.extend(str(tag) for tag in tags if tag)
    return " ".join(chunks).casefold()


def _name_match_priority(ai_instance: Any, *, query: str, match_fields: list[str]) -> int:
    """Rank explicit name matches ahead of equal generic-field matches."""

    if not query or "name" not in match_fields:
        return 0

    normalized_query = str(query).strip().casefold()
    normalized_name = str(getattr(ai_instance, "name", "") or "").strip().casefold()
    if not normalized_query or not normalized_name:
        return 0
    if normalized_name == normalized_query:
        return 3

    query_tokens = _extract_query_tokens(normalized_query)
    name_tokens = _tokenize_for_match(normalized_name)
    if not query_tokens or not name_tokens:
        return 0
    if name_tokens == query_tokens:
        return 3
    if name_tokens[: len(query_tokens)] == query_tokens:
        return 2
    if all(token in set(name_tokens) for token in query_tokens):
        return 1
    return 0


def _query_match_score(ai_instance: Any, *, query: str, match_fields: list[str]) -> float:
    if not query:
        return 1.0

    haystack = _build_search_blob(ai_instance, match_fields)
    if not haystack:
        return 0.0

    normalized_query = query.casefold()
    query_tokens = _extract_query_tokens(normalized_query)
    if not query_tokens:
        return 1.0 if normalized_query and normalized_query in haystack else 0.0

    haystack_tokens = _tokenize_for_match(haystack)
    haystack_token_set = set(haystack_tokens)
    matched_tokens = 0
    for query_token in query_tokens:
        if _query_token_matches_haystack(
            token=query_token,
            haystack=haystack,
            haystack_tokens=haystack_tokens,
            haystack_token_set=haystack_token_set,
        ):
            matched_tokens += 1

    if matched_tokens == 0:
        return 0.0

    coverage = matched_tokens / max(1, len(query_tokens))
    if len(query_tokens) >= 3 and coverage < 0.5:
        return 0.0

    phrase_bonus = 0.4 if normalized_query in haystack else 0.0
    return float(matched_tokens) + coverage + phrase_bonus


def _matches_query(ai_instance: Any, *, query: str, match_fields: list[str]) -> bool:
    return _query_match_score(ai_instance, query=query, match_fields=match_fields) > 0.0


async def _build_ai_payload(
    *,
    ai_instance: Any,
    response_fields: list[str],
    description_max_chars: int | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if "ai_instance_id" in response_fields:
        payload["ai_instance_id"] = str(ai_instance.ai_instance_id)
    if "name" in response_fields:
        payload["name"] = ai_instance.name
    if "description" in response_fields:
        description = ai_instance.description
        if isinstance(description, str) and description_max_chars is not None:
            normalized = description.strip()
            if len(normalized) > description_max_chars:
                description = " ".join(truncate_text_middle(normalized, max_chars=description_max_chars).split())
            else:
                description = normalized
        if description is not None:
            payload["description"] = description
    if "purpose" in response_fields:
        purpose = getattr(ai_instance, "purpose", None)
        if purpose is not None:
            payload["purpose"] = purpose
    if "category" in response_fields:
        category = getattr(ai_instance, "category", None)
        if category is not None:
            payload["category"] = category
    if "tags" in response_fields:
        payload["tags"] = list(getattr(ai_instance, "tags", []) or [])
    return payload


async def scan_intelligence_network(
    params: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    사용자 소유 AI 네트워크를 조회한다.

    params:
      - target_ai_id: 특정 AI UUID (옵션)
      - target_ai_ids: 대상 AI UUID 배열 (옵션)
      - query: 결과 필터용 키워드 (옵션)
      - include_capability_details: category/tags 포함 여부 (옵션)
    """
    params = params or {}
    context = context or {}

    db = context.get("db")
    if db is None:
        return _error("데이터베이스 세션이 필요합니다.", "missing_db")

    user_id = parse_uuid_optional(context.get("user_id"))
    if user_id is None:
        return _error("유효한 user_id 컨텍스트가 필요합니다.", "missing_user_id")

    ai_network_config = await load_ai_network_config(context)
    policy_error = _enforce_ai_network_action_policy(
        config=ai_network_config,
        action="scan_intelligence_network",
        params=params,
        context=context,
    )
    if policy_error is not None:
        return policy_error

    include_capability_details = bool(params.get("include_capability_details", False)) and bool(
        getattr(ai_network_config.scan, "include_capability_details", True)
    )
    query = str(params.get("query") or "").strip()
    match_fields = _parse_match_fields(
        params.get("match_fields"),
        default_fields=_configured_default_match_fields(ai_network_config),
    )
    if match_fields is None:
        return _error(
            "match_fields는 name/description/purpose/category/tags 중에서만 지정할 수 있습니다.",
            "invalid_match_fields",
        )
    denied_match_fields = [field for field in match_fields if field not in set(getattr(ai_network_config.scan, "allowed_match_fields", []))]
    if denied_match_fields:
        return _error(
            f"AI_NETWORK_CONFIG denied match_fields: {denied_match_fields}",
            "ai_network_match_fields_denied",
        )
    response_fields = _parse_response_fields(
        params.get("fields"),
        include_capability_details=include_capability_details,
    )
    if response_fields is None:
        return _error(
            "fields는 ai_instance_id/name/description/purpose/category/tags 중에서만 지정할 수 있습니다.",
            "invalid_fields",
        )
    denied_fields = [field for field in response_fields if field not in set(getattr(ai_network_config.scan, "allowed_fields", []))]
    if denied_fields:
        return _error(
            f"AI_NETWORK_CONFIG denied response fields: {denied_fields}",
            "ai_network_fields_denied",
        )
    max_results_limit = int(getattr(ai_network_config.scan, "max_results_limit", _MAX_RESULTS_HARD_LIMIT))
    max_results, max_results_error = _parse_max_results(
        params.get("max_results"),
        maximum=max_results_limit,
    )
    if max_results_error is not None:
        return max_results_error

    cursor, cursor_error = _parse_cursor(params.get("cursor"))
    if cursor_error is not None:
        return cursor_error

    description_max_chars_limit = int(
        getattr(ai_network_config.scan, "description_max_chars_limit", _MAX_DESCRIPTION_CHARS_HARD_LIMIT)
    )
    description_max_chars, description_max_chars_error = _parse_description_max_chars(
        params.get("description_max_chars"),
        maximum=description_max_chars_limit,
    )
    if description_max_chars_error is not None:
        return description_max_chars_error

    target_ai_raw = params.get("target_ai_id")
    if isinstance(target_ai_raw, str):
        target_ai_raw = target_ai_raw.strip()
        if not target_ai_raw:
            target_ai_raw = None
    target_ai_id = parse_uuid_optional(target_ai_raw)
    if target_ai_raw is not None and target_ai_id is None:
        return _error("target_ai_id는 유효한 UUID여야 합니다.", "invalid_target_ai_id")

    target_ai_ids = _parse_uuid_list(params.get("target_ai_ids"))
    if target_ai_ids is None:
        return _error("target_ai_ids는 UUID 문자열 배열이어야 합니다.", "invalid_target_ai_ids")
    has_target_ai_ids = bool(target_ai_ids)
    target_ai_id_order: list[str] = []
    if target_ai_id is not None:
        target_ai_id_order.append(str(target_ai_id))
    for item in target_ai_ids or []:
        item_id = str(item)
        if item_id not in target_ai_id_order:
            target_ai_id_order.append(item_id)
    target_ai_id_set = set(target_ai_id_order)

    raw_mode = params.get("mode")
    mode = _normalize_scan_mode(raw_mode)
    legacy_target_with_query = False
    if mode is None:
        if raw_mode not in (None, ""):
            return _error("mode는 discover/search/target 중 하나여야 합니다.", "invalid_mode")
        # 하위호환: mode 누락 시 기존 호출 형태를 추론
        if target_ai_id_set and query:
            mode = "target"
            legacy_target_with_query = True
        elif target_ai_id_set:
            mode = "target"
        elif query:
            mode = "search"
        else:
            mode = "discover"

    if mode == "discover":
        query = ""
        target_ai_id = None
        target_ai_id_set = set()
        has_target_ai_ids = False
    elif mode == "search":
        if not query:
            return _error("mode=search에서는 query가 필요합니다.", "invalid_mode_params")
        target_ai_id = None
        target_ai_id_set = set()
        has_target_ai_ids = False
    elif mode == "target":
        if query and not legacy_target_with_query:
            query = ""
        if not target_ai_id_set:
            return _error(
                "mode=target에서는 target_ai_id 또는 target_ai_ids가 필요합니다.",
                "invalid_mode_params",
            )

    if mode not in set(getattr(ai_network_config.scan, "allowed_modes", [])):
        return _error(
            f"AI_NETWORK_CONFIG denied scan mode '{mode}'.",
            "ai_network_scan_mode_denied",
        )

    conflicting_keys, conflicting_ids = _collect_reserved_context_id_conflicts(
        context=context,
        target_id_set=target_ai_id_set,
    )
    if conflicting_ids:
        return _error(
            "target_ai_id/target_ai_ids에 user_id/session_id/processor_id/execution_id를 넣을 수 없습니다. "
            f"충돌 키={conflicting_keys}, 충돌 ID={conflicting_ids}. "
            "scan_intelligence_network를 target_ai_id 없이 호출해 실제 ai_instance_id를 사용하세요.",
            "invalid_target_ai_id",
        )

    try:
        # target_ai_id 단건 조회 최적화는 유지하되, target_ai_ids와 함께 들어온 경우에는
        # 집합 필터(list path)로 일관 처리한다.
        if target_ai_id and not has_target_ai_ids:
            ai_instance = await crud_cognitive_architecture.get_ai_instance(db, target_ai_id, user_id=user_id)
            if not ai_instance:
                return _error(
                    "대상 AI를 찾을 수 없거나 접근 권한이 없습니다. 먼저 scan_intelligence_network를 target_ai_id 없이 호출해 ai_instance_id를 확인하세요.",
                    "target_ai_not_found",
                )
            if not _is_category_allowed_by_prefixes(ai_instance, getattr(ai_network_config.scan, "allowed_category_prefixes", [])):
                return _error(
                    "AI_NETWORK_CONFIG category visibility policy denied the target AI.",
                    "ai_network_target_visibility_denied",
                )
            if not _matches_query(ai_instance, query=query, match_fields=match_fields):
                return {
                    "success": True,
                    "mode": mode,
                    "count": 0,
                    "query": query or None,
                    "match_fields": match_fields if query else None,
                    "fields": response_fields,
                    "target_ai_id": str(target_ai_id),
                    "intelligences": [],
                }

            item = await _build_ai_payload(
                ai_instance=ai_instance,
                response_fields=response_fields,
                description_max_chars=description_max_chars,
            )
            response = {
                "success": True,
                "mode": mode,
                "count": 1,
                "target_ai_id": str(target_ai_id),
                "fields": response_fields,
                "intelligences": [item],
            }
            if query:
                response["query"] = query
                response["match_fields"] = match_fields
            return response

        ai_instances = _sort_ai_instances(
            await crud_cognitive_architecture.list_ai_instances(db, user_id=user_id)
        )
        ai_instances = [
            item for item in ai_instances
            if _is_category_allowed_by_prefixes(item, getattr(ai_network_config.scan, "allowed_category_prefixes", []))
        ]

        missing_target_ai_ids: list[str] = []
        if target_ai_id_set:
            ai_by_id = {str(item.ai_instance_id): item for item in ai_instances if str(item.ai_instance_id) in target_ai_id_set}
            filtered_ai_instances = [ai_by_id[item_id] for item_id in target_ai_id_order if item_id in ai_by_id]
            missing_target_ai_ids = [item_id for item_id in target_ai_id_order if item_id not in ai_by_id]
            if not filtered_ai_instances:
                return _error(
                    "요청한 target_ai_id/target_ai_ids에 해당하는 AI를 찾을 수 없거나 접근 권한이 없습니다. "
                    "먼저 scan_intelligence_network를 target_ai_id 없이 호출해 ai_instance_id를 확인하세요.",
                    "target_ai_not_found",
                )
            ai_instances = filtered_ai_instances

        if query:
            scored_ai_instances: list[tuple[int, float, Any]] = []
            for ai_instance in ai_instances:
                score = _query_match_score(ai_instance, query=query, match_fields=match_fields)
                if score > 0.0:
                    scored_ai_instances.append(
                        (
                            _name_match_priority(ai_instance, query=query, match_fields=match_fields),
                            score,
                            ai_instance,
                        )
                    )
            scored_ai_instances.sort(key=lambda item: (item[0], item[1]), reverse=True)
            ai_instances = [item for _, _, item in scored_ai_instances]

        total_count = len(ai_instances)
        start = min(cursor, total_count)
        end = min(total_count, start + max_results)
        paged_ai_instances = ai_instances[start:end]
        next_cursor = end if end < total_count else None
        truncated = next_cursor is not None

        intelligences = []
        for ai_instance in paged_ai_instances:
            intelligences.append(
                await _build_ai_payload(
                    ai_instance=ai_instance,
                    response_fields=response_fields,
                    description_max_chars=description_max_chars,
                )
            )

        response = {
            "success": True,
            "mode": mode,
            "count": len(intelligences),
            "fields": response_fields,
            "intelligences": intelligences,
        }
        if target_ai_id_set:
            response["target_ai_ids"] = list(target_ai_id_order)
            if missing_target_ai_ids:
                response["missing_target_ai_ids"] = missing_target_ai_ids
        if target_ai_id:
            response["target_ai_id"] = str(target_ai_id)
        if query:
            response["query"] = query
            response["match_fields"] = match_fields
        if truncated:
            response["truncated"] = True
            response["max_results"] = max_results
            if next_cursor is not None:
                response["next_cursor"] = next_cursor
        return response
    except Exception as exc:
        logger.error("[AgentScan] scan_intelligence_network failed: %s", exc, exc_info=True)
        return _error(str(exc), "scan_failed")

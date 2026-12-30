"""Merge strategy helpers for MergeNodeExecutor."""

from __future__ import annotations

import logging
from itertools import product
from typing import Any

from kait_os_main.core.common.content import ensure_ucf, extract_text
from kait_os_main.core.common.enums import MergeStrategy


def describe_merge_mode(mode: str, strategy: str, combine_by: str) -> str:
    if mode == "combine":
        return f"combine:{combine_by}"
    if mode in {"append", "choose_branch"}:
        return mode
    return strategy


def merge_branch_results(
    branch_results: dict[str, Any],
    config: dict[str, Any],
    *,
    logger: logging.Logger,
) -> Any:
    """Merge branch outputs based on mode + deprecated strategy contract."""
    mode = config.get("mode", "strategy")
    if mode == "append":
        return _merge_append(branch_results, config)
    if mode == "combine":
        return _merge_combine(branch_results, config, logger=logger)
    if mode == "choose_branch":
        return _merge_choose_branch(branch_results, config)

    strategy = config.get("merge_strategy", MergeStrategy.DICT.value)
    separator = config.get("separator", "\n---\n")
    return _merge_with_deprecated_strategy(branch_results, strategy, separator, config, logger=logger)


def _merge_with_deprecated_strategy(
    branch_results: dict[str, Any],
    strategy: str,
    separator: str,
    config: dict[str, Any],
    *,
    logger: logging.Logger,
) -> Any:
    if strategy == MergeStrategy.DICT.value:
        return branch_results

    if strategy == MergeStrategy.LIST.value:
        return list(branch_results.values())

    if strategy == MergeStrategy.CONCAT.value:
        return separator.join(_extract_text_parts(branch_results.values()))

    if strategy == MergeStrategy.FIRST.value:
        if branch_results:
            return list(branch_results.values())[0]
        return None

    if strategy == MergeStrategy.CUSTOM.value:
        custom_code = config.get("custom_code", "")
        if not custom_code:
            raise ValueError("custom_code is required for 'custom' merge strategy")
        return _execute_custom_merge(custom_code, branch_results)

    logger.warning("[MergeNode] Unknown strategy '%s', using 'dict'", strategy)
    return branch_results


def _extract_text_parts(values: Any) -> list[str]:
    parts: list[str] = []
    for value in values:
        ucf_value = ensure_ucf(value)
        parts.append(extract_text(ucf_value))
    return parts


def _merge_append(branch_results: dict[str, Any], config: dict[str, Any]) -> list[Any]:
    flatten_lists = bool(config.get("append_flatten_lists", True))
    merged: list[Any] = []
    for value in branch_results.values():
        if flatten_lists and isinstance(value, list):
            merged.extend(value)
        else:
            merged.append(value)
    return merged


def _merge_combine(
    branch_results: dict[str, Any],
    config: dict[str, Any],
    *,
    logger: logging.Logger,
) -> list[Any]:
    combine_by = config.get("combine_by", "position")
    if combine_by == "position":
        return _combine_by_position(branch_results, config)
    if combine_by == "fields":
        return _combine_by_fields(branch_results, config)
    if combine_by == "all":
        return _combine_all(branch_results, config)

    logger.warning("[MergeNode] Unknown combine_by '%s', fallback to 'position'", combine_by)
    return _combine_by_position(branch_results, config)


def _merge_choose_branch(branch_results: dict[str, Any], config: dict[str, Any]) -> Any:
    if not branch_results:
        return None

    selected_branch = config.get("choose_branch")
    selected_index = int(config.get("choose_branch_index", 0))
    fallback = config.get("choose_fallback", "first")
    branch_keys = list(branch_results.keys())

    if isinstance(selected_branch, str) and selected_branch in branch_results:
        return branch_results[selected_branch]

    if 0 <= selected_index < len(branch_keys):
        return branch_results[branch_keys[selected_index]]

    if fallback == "empty":
        return None
    if fallback == "error":
        raise ValueError(
            f"choose_branch 실패: name='{selected_branch}', index={selected_index}, available={branch_keys}",
        )
    return branch_results[branch_keys[0]]


def _combine_by_position(branch_results: dict[str, Any], config: dict[str, Any]) -> list[Any]:
    normalized = _normalize_branch_item_lists(branch_results)
    if not normalized:
        return []

    keep_unpaired = bool(config.get("keep_unpaired", False))
    lengths = [len(items) for items in normalized.values()]
    iterations = max(lengths, default=0) if keep_unpaired else min(lengths, default=0)
    branch_order = list(normalized.keys())

    merged: list[Any] = []
    for index in range(iterations):
        group: dict[str, Any] = {}
        for branch in branch_order:
            items = normalized[branch]
            if index < len(items):
                group[branch] = items[index]

        if not group:
            continue
        if not keep_unpaired and len(group) != len(branch_order):
            continue
        merged.append(_merge_item_group(group, config))

    return merged


def _combine_by_fields(branch_results: dict[str, Any], config: dict[str, Any]) -> list[Any]:
    match_fields = [field for field in config.get("match_fields", []) if isinstance(field, str) and field.strip()]
    if not match_fields:
        raise ValueError("combine_by='fields' requires non-empty match_fields")

    normalized = _normalize_branch_item_lists(branch_results)
    if not normalized:
        return []

    keep_unpaired = bool(config.get("keep_unpaired", False))
    branch_order = list(normalized.keys())
    indexed, ordered_keys = _index_branch_items(normalized, branch_order, match_fields, keep_unpaired)
    if not indexed:
        return []

    merged: list[Any] = []
    for key in ordered_keys:
        grouped_lists, missing_required_branch = _build_grouped_lists_for_key(
            indexed=indexed,
            branch_order=branch_order,
            key=key,
            keep_unpaired=keep_unpaired,
        )
        if missing_required_branch:
            continue

        for combo in product(*grouped_lists):
            group = {branch: item for branch, item in combo if item is not None}
            if group:
                merged.append(_merge_item_group(group, config))

    return merged


def _index_branch_items(
    normalized: dict[str, list[Any]],
    branch_order: list[str],
    match_fields: list[str],
    keep_unpaired: bool,
) -> tuple[dict[str, dict[tuple[Any, ...], list[Any]]], list[tuple[Any, ...]]]:
    indexed: dict[str, dict[tuple[Any, ...], list[Any]]] = {}
    ordered_keys: list[tuple[Any, ...]] = []
    seen_keys: set[tuple[Any, ...]] = set()

    for branch_index, branch in enumerate(branch_order):
        key_map: dict[tuple[Any, ...], list[Any]] = {}
        for item in normalized[branch]:
            key = _extract_match_key(item, match_fields)
            if key is None:
                continue
            key_map.setdefault(key, []).append(item)
            if branch_index == 0 and key not in seen_keys:
                ordered_keys.append(key)
                seen_keys.add(key)
        indexed[branch] = key_map

    active_branch_order = [branch for branch in branch_order if indexed.get(branch)]
    if not active_branch_order:
        return {}, []
    if len(active_branch_order) == 1 and not keep_unpaired:
        return {}, []

    if keep_unpaired:
        for branch in active_branch_order[1:]:
            for key in indexed[branch]:
                if key not in seen_keys:
                    ordered_keys.append(key)
                    seen_keys.add(key)

    return indexed, ordered_keys


def _build_grouped_lists_for_key(
    *,
    indexed: dict[str, dict[tuple[Any, ...], list[Any]]],
    branch_order: list[str],
    key: tuple[Any, ...],
    keep_unpaired: bool,
) -> tuple[list[list[tuple[str, Any | None]]], bool]:
    grouped_lists: list[list[tuple[str, Any | None]]] = []
    missing_required_branch = False

    active_branch_order = [branch for branch in branch_order if indexed.get(branch)]
    for branch in active_branch_order:
        matched_items = indexed[branch].get(key, [])
        if matched_items:
            grouped_lists.append([(branch, item) for item in matched_items])
            continue
        if keep_unpaired:
            grouped_lists.append([(branch, None)])
            continue
        missing_required_branch = True
        break

    return grouped_lists, missing_required_branch


def _combine_all(branch_results: dict[str, Any], config: dict[str, Any]) -> list[Any]:
    normalized = _normalize_branch_item_lists(branch_results)
    if not normalized:
        return []

    branch_order = list(normalized.keys())
    keep_unpaired = bool(config.get("keep_unpaired", False))
    if any(len(items) == 0 for items in normalized.values()):
        if not keep_unpaired:
            return []
        return _build_unpaired_results(normalized, branch_order, config)

    merged: list[Any] = []
    for combo in product(*(normalized[branch] for branch in branch_order)):
        group = {branch: combo[index] for index, branch in enumerate(branch_order)}
        merged.append(_merge_item_group(group, config))
    return merged


def _build_unpaired_results(
    normalized: dict[str, list[Any]],
    branch_order: list[str],
    config: dict[str, Any],
) -> list[Any]:
    unpaired: list[Any] = []
    for branch in branch_order:
        for item in normalized[branch]:
            unpaired.append(_merge_item_group({branch: item}, config))
    return unpaired


def _normalize_branch_item_lists(branch_results: dict[str, Any]) -> dict[str, list[Any]]:
    normalized: dict[str, list[Any]] = {}
    for branch, value in branch_results.items():
        if isinstance(value, list):
            normalized[branch] = value
        else:
            normalized[branch] = [value]
    return normalized


def _merge_item_group(item_group: dict[str, Any], config: dict[str, Any]) -> Any:
    clash_mode = config.get("combine_clash_mode", "namespaced")
    if clash_mode == "namespaced":
        return dict(item_group)
    if clash_mode == "shallow":
        return _shallow_merge_item_group(item_group)
    if clash_mode == "deep":
        return _deep_merge_item_group(item_group)
    return dict(item_group)


def _shallow_merge_item_group(item_group: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for branch, item in item_group.items():
        if isinstance(item, dict):
            merged.update(item)
        else:
            merged[branch] = item
    return merged


def _deep_merge_item_group(item_group: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for branch, item in item_group.items():
        if isinstance(item, dict):
            merged = _deep_merge_dicts(merged, item)
        else:
            merged[branch] = item
    return merged


def _deep_merge_dicts(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    merged = dict(left)
    for key, value in right.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = _deep_merge_dicts(merged[key], value)
        else:
            merged[key] = value
    return merged


def _extract_match_key(item: Any, match_fields: list[str]) -> tuple[Any, ...] | None:
    if not isinstance(item, dict):
        return None

    key_parts: list[Any] = []
    for field_path in match_fields:
        found, value = _get_nested_field(item, field_path)
        if not found:
            return None
        key_parts.append(value)
    return tuple(key_parts)


def _get_nested_field(data: dict[str, Any], field_path: str) -> tuple[bool, Any]:
    current: Any = data
    for part in field_path.split("."):
        if not isinstance(current, dict) or part not in current:
            return False, None
        current = current[part]
    return True, current


def _execute_custom_merge(code: str, branch_results: dict[str, Any]) -> Any:
    """Execute user-defined merge(branches) function."""
    import json as json_module

    safe_globals = {
        "__builtins__": {
            "len": len,
            "str": str,
            "int": int,
            "float": float,
            "bool": bool,
            "list": list,
            "dict": dict,
            "set": set,
            "tuple": tuple,
            "sum": sum,
            "min": min,
            "max": max,
            "sorted": sorted,
            "enumerate": enumerate,
            "zip": zip,
            "isinstance": isinstance,
            "True": True,
            "False": False,
            "None": None,
        },
        "json": json_module,
        "branches": branch_results,
    }
    exec(code, safe_globals)

    if "merge" not in safe_globals:
        raise ValueError("Custom code must define a 'merge' function")

    return safe_globals["merge"](branch_results)

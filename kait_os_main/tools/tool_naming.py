from __future__ import annotations

import os


def _normalize_path_token(value: str) -> str:
    token = str(value).replace("/", "_").replace("\\", "_")
    return token.replace(".", "_")


def _apply_custom_prefix(prefix: str, normalized_original: str) -> str:
    if normalized_original == prefix or normalized_original.startswith(f"{prefix}_"):
        return normalized_original
    return f"{prefix}_{normalized_original}"


def build_custom_tool_name(root: str, custom_dir: str, original_name: str) -> tuple[str, str]:
    """Build canonical custom tool name/category shared by eager+lazy loaders."""
    rel_path = os.path.relpath(root, custom_dir)
    safe_original_name = _normalize_path_token(original_name)

    if rel_path in {".", "_uncategorized"}:
        return _apply_custom_prefix("custom", safe_original_name), "custom"

    category = _normalize_path_token(rel_path)
    prefix = f"custom_{category}"
    return _apply_custom_prefix(prefix, safe_original_name), f"custom.{category}"


def build_custom_tool_aliases(*, canonical_name: str, original_name: str | None) -> list[str]:
    """Return backward-compatible aliases for canonical custom tool names."""
    aliases: list[str] = []
    candidate = str(original_name or "").strip()
    if candidate:
        aliases.append(candidate)
        custom_namespaced = candidate if candidate.startswith("custom.") else f"custom.{candidate}"
        if custom_namespaced not in aliases:
            aliases.append(custom_namespaced)
    return aliases


def build_custom_tool_name_for_category(category: str, original_name: str) -> tuple[str, str]:
    """Build canonical custom tool name/category from logical category token."""
    raw_category = str(category or "custom").strip()
    normalized_original = _normalize_path_token(original_name)

    if not raw_category.startswith("custom"):
        return normalized_original, raw_category or "custom"

    suffix = raw_category[len("custom") :].strip(".")
    if not suffix:
        return _apply_custom_prefix("custom", normalized_original), "custom"

    normalized_suffix = _normalize_path_token(suffix)
    canonical_category = f"custom.{normalized_suffix}"
    prefix = f"custom_{normalized_suffix}"
    return _apply_custom_prefix(prefix, normalized_original), canonical_category


def namespace_request_custom_tool_name(name: str) -> str:
    """Canonical namespace for request-scoped custom tool names."""
    canonical_name, _ = build_custom_tool_name_for_category("custom", name)
    return canonical_name


__all__ = [
    "build_custom_tool_aliases",
    "build_custom_tool_name",
    "build_custom_tool_name_for_category",
    "namespace_request_custom_tool_name",
]

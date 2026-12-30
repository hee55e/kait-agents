"""KAIT documentation window: search, list, fetch, owner routing, contract check.

Read-only. Every call reads the current files from disk so documentation edits
are reflected immediately; nothing is cached between calls. The architecture
manifest and its validators are the same owners the repository contract tests
use, so this surface cannot drift from the documented routing rules.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MANIFEST_RELATIVE_PATH = "KAIT DOCS/0. 아키텍처/ARCHITECTURE_DOCS_MANIFEST.json"
INTERNAL_SURFACE = "internal"
PUBLIC_SURFACE = "public"
_SURFACE_ROOTS = {
    INTERNAL_SURFACE: "KAIT DOCS",
    PUBLIC_SURFACE: "docs",
}
_ACTIONS = ("search", "list", "fetch", "owner", "contract")
_ALLOWED_KEYS = {
    "search": {"action", "query", "surface", "limit"},
    "list": {"action", "path", "surface", "limit"},
    "fetch": {"action", "path", "lines"},
    "owner": {"action", "path"},
    "contract": {"action"},
}
_MAX_QUERY_CHARS = 300
_MAX_LIMIT = 50
_MAX_READ_CHARS_CEILING = 200000
_DEFAULT_MAX_READ_CHARS = 60000
_DEFAULT_MAX_SEARCH_RESULTS = 10


def _failure(code: str, message: str) -> dict[str, Any]:
    return {"success": False, "status": "error", "error": {"code": code, "message": message}}


def _repo_root() -> Path | None:
    try:
        from kait_os_main.services.system import app_paths

        return Path(app_paths.get_package_root()).resolve().parent
    except Exception as exc:  # noqa: BLE001 - path resolution failure is reported, not raised
        logger.info("KAIT docs repo root unavailable (%s)", type(exc).__name__)
        return None


def _surface_roots(repo_root: Path, surfaces: tuple[str, ...]) -> list[tuple[str, Path]]:
    roots: list[tuple[str, Path]] = []
    for surface in surfaces:
        relative = _SURFACE_ROOTS.get(surface)
        if not relative:
            continue
        candidate = repo_root / relative
        if candidate.is_dir():
            roots.append((surface, candidate))
    return roots


def _iter_docs(root: Path, surface: str, prefix: str | None = None) -> list[tuple[str, Path]]:
    """Markdown documents under one surface as (repo-relative path, absolute path)."""
    documents: list[tuple[str, Path]] = []
    for path in sorted(root.rglob("*.md")):
        if not path.is_file():
            continue
        relative = path.relative_to(root.parent).as_posix()
        if prefix and not relative.casefold().startswith(prefix.casefold()):
            continue
        documents.append((relative, path))
    return documents


async def _policy(context: dict[str, Any]) -> dict[str, Any]:
    """Resolve the connector policy; an unreadable policy fails closed to defaults."""
    try:
        from kait_os_main.services.system.config_provider import load_kait_config

        config = await load_kait_config(context)
        return {
            "allowed_surfaces": list(getattr(config, "allowed_surfaces", [INTERNAL_SURFACE, PUBLIC_SURFACE])),
            "max_read_chars": int(getattr(config, "max_read_chars", _DEFAULT_MAX_READ_CHARS)),
            "max_search_results": int(getattr(config, "max_search_results", _DEFAULT_MAX_SEARCH_RESULTS)),
        }
    except Exception as exc:  # noqa: BLE001 - policy read failure never widens limits
        logger.info("KAIT docs policy unavailable (%s)", type(exc).__name__)
        return {
            "allowed_surfaces": [INTERNAL_SURFACE, PUBLIC_SURFACE],
            "max_read_chars": _DEFAULT_MAX_READ_CHARS,
            "max_search_results": _DEFAULT_MAX_SEARCH_RESULTS,
        }


def _resolve_surfaces(requested: str | None, allowed: list[str]) -> tuple[str, ...]:
    if requested is None:
        return tuple(surface for surface in (INTERNAL_SURFACE, PUBLIC_SURFACE) if surface in allowed)
    if requested not in _SURFACE_ROOTS or requested not in allowed:
        return ()
    return (requested,)


def _snippet(text: str, line_number: int, width: int = 240) -> str:
    if line_number <= 0:
        return ""
    lines = text.splitlines()
    start = max(0, line_number - 2)
    end = min(len(lines), line_number + 1)
    joined = " ".join(line.strip() for line in lines[start:end] if line.strip())
    return joined[:width]


def _search(args: dict[str, Any], repo_root: Path, surfaces: tuple[str, ...], limit: int) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    terms = [term.casefold() for term in query.split() if term.strip()]
    hits: list[dict[str, Any]] = []
    scanned = 0
    for surface, root in _surface_roots(repo_root, surfaces):
        for relative, path in _iter_docs(root, surface):
            scanned += 1
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            lowered = text.casefold()
            if not terms or not all(term in lowered for term in terms):
                continue
            score = sum(lowered.count(term) for term in terms)
            line_number = 0
            for index, line in enumerate(text.splitlines(), start=1):
                if all(term in line.casefold() for term in terms):
                    line_number = index
                    break
            hits.append({
                "path": relative,
                "surface": surface,
                "score": score,
                "line": line_number,
                "snippet": _snippet(text, line_number),
            })
    hits.sort(key=lambda hit: (-hit["score"], hit["path"]))
    return {
        "success": True,
        "status": "ok",
        "action": "search",
        "query": query,
        "surfaces": list(surfaces),
        "scanned_documents": scanned,
        "hits": hits[:limit],
        "truncated": len(hits) > limit,
    }


def _list(args: dict[str, Any], repo_root: Path, surfaces: tuple[str, ...], limit: int) -> dict[str, Any]:
    raw_prefix = args.get("path")
    prefix_value = str(raw_prefix).strip().replace("\\", "/") if isinstance(raw_prefix, str) and raw_prefix.strip() else None
    documents: list[dict[str, Any]] = []
    for surface, root in _surface_roots(repo_root, surfaces):
        for relative, path in _iter_docs(root, surface, prefix_value):
            documents.append({
                "path": relative,
                "surface": surface,
                "bytes": path.stat().st_size if path.exists() else 0,
            })
    return {
        "success": True,
        "status": "ok",
        "action": "list",
        "surfaces": list(surfaces),
        "prefix": prefix_value,
        "total": len(documents),
        "documents": documents[:limit],
        "truncated": len(documents) > limit,
    }


def _parse_lines(raw: object) -> tuple[int, int | None] | None:
    """Parse a ``start`` or ``start-end`` line range; None when malformed."""
    if raw is None:
        return (1, None)
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip().replace("L", "").replace(" ", "")
    parts = text.split("-")
    if len(parts) > 2 or not all(part.isdigit() for part in parts if part):
        return None
    try:
        start = int(parts[0]) if parts[0] else 1
        end = int(parts[1]) if len(parts) == 2 and parts[1] else None
    except ValueError:
        return None
    if start < 1 or (end is not None and end < start):
        return None
    return (start, end)


def _fetch(args: dict[str, Any], repo_root: Path, surfaces: tuple[str, ...], max_chars: int) -> dict[str, Any]:
    raw_path = str(args.get("path") or "").strip().replace("\\", "/")
    if not raw_path:
        return _failure("kait_docs_path_required", "path is required for fetch.")
    candidate = (repo_root / raw_path).resolve()
    try:
        candidate.relative_to(repo_root)
    except ValueError:
        return _failure("kait_docs_path_outside_repo", "path must stay inside the repository.")
    allowed_roots = [root.resolve() for _surface, root in _surface_roots(repo_root, surfaces)]
    if not any(candidate.is_relative_to(root) for root in allowed_roots):
        return _failure("kait_docs_path_not_in_allowed_surface", "path is not inside an allowed documentation surface.")
    if not candidate.is_file():
        return _failure("kait_docs_path_not_found", f"document not found: {raw_path}")

    parsed = _parse_lines(args.get("lines"))
    if parsed is None:
        return _failure("kait_docs_lines_invalid", "lines must be 'start' or 'start-end' with 1-based line numbers.")
    start, requested_end = parsed
    text = candidate.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    total_lines = len(lines)
    end = min(requested_end if requested_end is not None else total_lines, total_lines)
    selected = "\n".join(lines[start - 1:end])
    truncated = len(selected) > max_chars
    if truncated:
        selected = selected[:max_chars]
    return {
        "success": True,
        "status": "ok",
        "action": "fetch",
        "path": raw_path,
        "start_line": start,
        "end_line": end,
        "total_lines": total_lines,
        "truncated": truncated,
        "content": selected,
    }


def _load_contract():
    from kait_os_main.scripts import architecture_docs_contract as contract

    return contract


def _owner(args: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    code_path = str(args.get("path") or "").strip().replace("\\", "/")
    if not code_path:
        return _failure("kait_docs_code_path_required", "path is required for owner routing.")
    manifest_path = repo_root / MANIFEST_RELATIVE_PATH
    if not manifest_path.is_file():
        return _failure("kait_docs_manifest_missing", f"architecture manifest not found: {MANIFEST_RELATIVE_PATH}")
    contract = _load_contract()
    manifest = contract.load_manifest(manifest_path)
    rules = contract.parse_ownership_rules(manifest)
    matches = contract.owners_for(code_path, rules)
    return {
        "success": True,
        "status": "ok",
        "action": "owner",
        "code_path": code_path,
        "canonical_architecture_doc": manifest.get("canonical_architecture_doc"),
        "owners": [
            {
                "rule_id": rule.rule_id,
                "detail_doc": rule.detail_doc,
                "reference_docs": list(rule.reference_docs),
            }
            for rule in matches
        ],
        "owned": bool(matches),
    }


def _contract_check(repo_root: Path) -> dict[str, Any]:
    manifest_path = repo_root / MANIFEST_RELATIVE_PATH
    if not manifest_path.is_file():
        return _failure("kait_docs_manifest_missing", f"architecture manifest not found: {MANIFEST_RELATIVE_PATH}")
    contract = _load_contract()
    manifest = contract.load_manifest(manifest_path)
    errors: list[str] = []
    errors.extend(contract.validate_owner_surface_statuses(manifest))
    errors.extend(contract.validate_accountable_institution_join(repo_root, manifest))
    errors.extend(contract.validate_reference_institution_routes(manifest))
    errors.extend(contract.validate_documentary_institution_projections(repo_root, manifest))
    return {
        "success": True,
        "status": "ok",
        "action": "contract",
        "manifest": MANIFEST_RELATIVE_PATH,
        "canonical_architecture_doc": manifest.get("canonical_architecture_doc"),
        "ownership_rule_count": len(manifest.get("ownership_rules") or []),
        "valid": not errors,
        "errors": errors[:50],
        "error_count": len(errors),
    }


async def kait_docs(params: dict[str, Any] | None = None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read-only KAIT documentation window backed by the repository docs surfaces."""
    args = params if isinstance(params, dict) else {}
    context = context if isinstance(context, dict) else {}
    action = args.get("action")
    if not isinstance(action, str) or action not in _ACTIONS:
        return _failure("kait_docs_action_invalid", f"action must be one of: {', '.join(_ACTIONS)}")
    if set(args) - _ALLOWED_KEYS[action]:
        return _failure("kait_docs_input_invalid", f"unexpected input for action {action}")

    repo_root = _repo_root()
    if repo_root is None:
        return _failure("kait_docs_repo_root_unavailable", "repository root could not be resolved.")

    if action == "owner":
        return _owner(args, repo_root)
    if action == "contract":
        return _contract_check(repo_root)

    policy = await _policy(context)
    surfaces = _resolve_surfaces(args.get("surface"), policy["allowed_surfaces"])
    if not surfaces:
        return _failure("kait_docs_surface_unavailable", "no allowed documentation surface matched the request.")
    limit = args.get("limit")
    if limit is not None and (type(limit) is not int or not 1 <= limit <= _MAX_LIMIT):
        return _failure("kait_docs_limit_invalid", f"limit must be an integer between 1 and {_MAX_LIMIT}.")
    # ``max_search_results`` is a ceiling, not a default: an explicit ``limit``
    # may narrow the response but never widen it past the owner's policy.
    policy_ceiling = max(1, min(policy["max_search_results"], _MAX_LIMIT))
    effective_limit = min(limit, policy_ceiling) if isinstance(limit, int) else policy_ceiling

    if action == "search":
        query = args.get("query")
        if not isinstance(query, str) or not query.strip() or len(query) > _MAX_QUERY_CHARS:
            return _failure("kait_docs_query_invalid", "query must be a non-empty string of at most 300 characters.")
        return _search(args, repo_root, surfaces, effective_limit)
    if action == "list":
        return _list(args, repo_root, surfaces, effective_limit)
    max_chars = min(policy["max_read_chars"], _MAX_READ_CHARS_CEILING)
    return _fetch(args, repo_root, surfaces, max_chars)

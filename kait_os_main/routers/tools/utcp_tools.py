# routers/utcp_tools.py
"""
UTCP Tools API Router
Provides endpoints for browsing and using Universal Tool Call Protocol tools
"""

import json
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from kait_os_main.core.common.tool_result_normalizer import project_tool_result_public_payload
from kait_os_main.db_models.database import get_db
from kait_os_main.core.common.tool_result_presentation import literal_value_preserve_paths, prune_null_values
from kait_os_main.core.generate_direct.output import project_generate_tool_result_public_payload
from kait_os_main.tools.tool_executor_parts.core.contracts.result_contracts import ToolExecutorContractsMixin

from kait_os_main.tools.tool_visibility import is_public_tool_manual
from kait_os_main.services.system.app_paths import get_package_root
from kait_os_main.services.tools.tool_executor_service import ToolExecutorService
from kait_os_main.tools.tool_executor_parts.core.runtime.utcp_direct_admission import (
    UtcpDirectAdmissionEvidence,
    admit_utcp_direct_execution,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/utcp")

# UTCP categories base path
UTCP_BASE_PATH = get_package_root() / "utcp" / "categories"
_RESULT_CONTRACT_INSPECTOR = ToolExecutorContractsMixin()


async def _try_execute_codex_compat_tool(
    *,
    tool_name: str,
    parameters: dict[str, Any],
    db: Any,
    current_user: Any,
    admission_evidence: UtcpDirectAdmissionEvidence,
) -> dict[str, Any] | None:
    canonical_name = str(tool_name or "").strip().lower()
    if canonical_name not in {"exec_command", "write_stdin", "session_status", "command_status", "list", "read", "search"}:
        return None

    from kait_os_main.tools.handlers.codex_compat import tools as codex_tools

    dispatch = {
        "exec_command": codex_tools.exec_command,
        "write_stdin": codex_tools.write_stdin,
        "session_status": codex_tools.session_status,
        "command_status": codex_tools.command_status,
        "list": codex_tools.list,
        "read": codex_tools.read,
        "search": codex_tools.search,
    }
    handler = dispatch.get(canonical_name)
    if handler is None:
        return None

    context: dict[str, Any] = {
        "source": "utcp_router_execute",
        "tool_name": canonical_name,
        "utcp_direct_admission": admission_evidence,
    }
    if db is not None:
        context["db"] = db
    if current_user is not None:
        context["user"] = current_user
    if admission_evidence.caller_ai_id is not None:
        context["ai_instance_id"] = str(admission_evidence.caller_ai_id)

    handler_kwargs = dict(parameters)
    handler_kwargs["_context"] = context
    result = await handler(**handler_kwargs)
    return result if isinstance(result, dict) else {"success": False, "error": "invalid_codex_result", "result": result}


def _project_public_tool_output(
    value: Any,
    *,
    tool_name: Any = None,
    tool_args: Any = None,
) -> Any:
    normalized_tool_name = str(tool_name or "").strip()
    if normalized_tool_name == "generate":
        options = tool_args.get("options") if isinstance(tool_args, dict) else None
        projected = project_generate_tool_result_public_payload(value, options=options)
    else:
        projected = project_tool_result_public_payload(value, tool_name=tool_name, tool_args=tool_args)
    return prune_null_values(projected, preserve_paths=literal_value_preserve_paths(projected))


def load_tool_manifest(tool_path: Path, base_path: Path = None) -> dict[str, Any] | None:
    """Load a single UTCP tool manifest from JSON file"""
    try:
        with open(tool_path, encoding="utf-8") as f:
            manifest = json.load(f)

        # Folder structure is presentation only.
        # Category truth must come from manifest metadata first,
        # and directory layout should be used only as a fallback.
        if base_path:
            try:
                relative_path = tool_path.relative_to(base_path)
                parts = list(relative_path.parts[:-1])  # Exclude filename

                existing_category = str(manifest.get("category") or "").strip().strip("/")
                existing_subcategory = str(manifest.get("subcategory") or "").strip().strip("/")

                if parts and not existing_category:
                    manifest["category"] = parts[0]
                if len(parts) > 1 and not existing_subcategory:
                    manifest["subcategory"] = "/".join(parts[1:])
            except ValueError:
                # tool_path가 base_path의 하위가 아닌 경우
                pass

        # Ensure name field exists
        if "name" not in manifest:
            manifest["name"] = tool_path.stem

        manifest["category_path"] = _build_category_path(
            manifest.get("category"),
            manifest.get("subcategory"),
        )

        return manifest
    except Exception as e:
        logger.error(f"Failed to load tool manifest {tool_path}: {e}")
        return None


def load_all_tools() -> list[dict[str, Any]]:
    """Project the canonical public tool registry for the catalog API."""
    from kait_os_main.tools.tool_registry import get_all_tool_names, get_utcp_manual

    tools: list[dict[str, Any]] = []
    for tool_name in get_all_tool_names():
        manual = get_utcp_manual(tool_name, enforce_policy=False)
        if not isinstance(manual, dict) or not is_public_tool_manual(manual):
            continue
        projected = dict(manual)
        projected.setdefault("name", tool_name)
        projected["category_path"] = _build_category_path(
            projected.get("category"),
            projected.get("subcategory"),
        )
        tools.append(projected)
    return tools


def _humanize_category_label(segment: str) -> str:
    return segment.replace("_", " ").replace("-", " ").title()


def _normalize_category_path(value: str | None) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip().replace("\\", "/").strip("/")


def _category_path_segments(value: Any) -> list[str]:
    normalized = _normalize_category_path(str(value) if value is not None else None)
    return [segment for segment in normalized.split("/") if segment]


def _merge_category_segments(category: Any, subcategory: Any) -> list[str]:
    category_parts = _category_path_segments(category)
    subcategory_parts = _category_path_segments(subcategory)

    if not category_parts:
        category_parts = ["unknown"]
    if not subcategory_parts:
        return category_parts

    max_overlap = min(len(category_parts), len(subcategory_parts))
    overlap = 0
    for size in range(max_overlap, 0, -1):
        if category_parts[-size:] == subcategory_parts[:size]:
            overlap = size
            break

    return category_parts + subcategory_parts[overlap:]


def _build_category_path(category: Any, subcategory: Any) -> str:
    return "/".join(_merge_category_segments(category, subcategory))


def _load_category_metadata_map(base_path: Path) -> dict[str, dict[str, Any]]:
    metadata_map: dict[str, dict[str, Any]] = {}
    if not base_path.exists():
        return metadata_map

    for category_file in base_path.rglob("category.json"):
        try:
            with open(category_file, encoding="utf-8") as f:
                payload = json.load(f)
        except Exception:
            continue

        try:
            rel = category_file.parent.relative_to(base_path)
        except Exception:
            continue

        folder_path = _normalize_category_path("/".join(rel.parts))
        if not folder_path:
            continue

        if not isinstance(payload, dict):
            continue

        metadata_map[folder_path] = payload

        logical_path = _normalize_category_path(payload.get("name"))
        if logical_path:
            metadata_map[logical_path] = payload

    return metadata_map


def _build_category_tree(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Build hierarchical category tree from tool manifests.

    Path contract:
    - root: category
    - child: category/subcategory...
    """

    nodes: dict[str, dict[str, Any]] = {}

    def ensure_node(path: str, *, name: str, depth: int, parent_path: str | None) -> dict[str, Any]:
        existing = nodes.get(path)
        if existing is not None:
            return existing

        node = {
            "id": path,
            "name": name,
            "label": _humanize_category_label(name),
            "path": path,
            "depth": depth,
            "parent_path": parent_path,
            "direct_count": 0,
            "total_count": 0,
            "_children": [],
        }
        nodes[path] = node

        if parent_path:
            parent = nodes.get(parent_path)
            if parent is not None and path not in parent["_children"]:
                parent["_children"].append(path)

        return node

    # 1) Build nodes and direct counts
    for tool in tools:
        parts = _merge_category_segments(tool.get("category"), tool.get("subcategory"))

        parent_path: str | None = None
        for depth, part in enumerate(parts):
            path = "/".join(parts[: depth + 1])
            ensure_node(path, name=part, depth=depth, parent_path=parent_path)
            parent_path = path

        leaf_path = "/".join(parts)
        nodes[leaf_path]["direct_count"] += 1

    # 2) Roll up total_count recursively
    def finalize(path: str) -> int:
        node = nodes[path]
        total = int(node.get("direct_count", 0))
        child_paths: list[str] = list(node.get("_children", []))
        for child_path in child_paths:
            total += finalize(child_path)
        node["total_count"] = total
        return total

    root_paths = [p for p, node in nodes.items() if not node.get("parent_path")]
    for root_path in root_paths:
        finalize(root_path)

    category_metadata_map = _load_category_metadata_map(UTCP_BASE_PATH)

    # 3) Serialize tree
    def serialize(path: str) -> dict[str, Any]:
        node = nodes[path]
        category_meta = category_metadata_map.get(path, {})
        resolved_label = _humanize_category_label(node["name"])
        if isinstance(category_meta, dict):
            display_name = str(category_meta.get("display_name") or "").strip()
            if display_name:
                resolved_label = display_name

        child_paths: list[str] = list(node.get("_children", []))
        child_paths.sort(key=lambda p: (-int(nodes[p].get("total_count", 0)), nodes[p].get("label", "")))
        payload: dict[str, Any] = {
            "id": node["id"],
            "name": node["name"],
            "label": resolved_label,
            "path": node["path"],
            "depth": node["depth"],
            "parent_path": node["parent_path"],
            "direct_count": node["direct_count"],
            "total_count": node["total_count"],
            "children": [serialize(child_path) for child_path in child_paths],
        }
        if isinstance(category_meta, dict):
            icon_url = str(category_meta.get("icon_url") or "").strip()
            if icon_url:
                payload["icon_url"] = icon_url
        return payload

    root_paths.sort(key=lambda p: (-int(nodes[p].get("total_count", 0)), nodes[p].get("label", "")))
    return [serialize(root_path) for root_path in root_paths]


@router.get("/tools", response_model=list[dict[str, Any]])
async def get_all_tools(category: str | None = None, search: str | None = None) -> list[dict[str, Any]]:
    """
    Get all available UTCP tools

    Query Parameters:
    - category: Filter by category (flow_control, data_transform, code, utility, etc.)
    - search: Search in tool name and description
    """
    tools = load_all_tools()

    # Apply category filter
    if category and category != "all":
        tools = [t for t in tools if t.get("category") == category]

    # Apply search filter
    if search:
        search_lower = search.lower()
        tools = [
            t
            for t in tools
            if search_lower in t.get("name", "").lower()
            or search_lower in t.get("display_name", "").lower()
            or search_lower in t.get("description", "").lower()
        ]

    return tools


@router.get("/tools/{tool_name}", response_model=dict[str, Any])
async def get_tool_by_name(tool_name: str) -> dict[str, Any]:
    """
    Get a specific UTCP tool manifest by name
    """
    tools = load_all_tools()

    for tool in tools:
        if tool.get("name") == tool_name:
            return tool

    raise HTTPException(status_code=404, detail=f"Tool '{tool_name}' not found")


@router.get("/tools/category/{category_name}", response_model=list[dict[str, Any]])
async def get_tools_by_category(category_name: str) -> list[dict[str, Any]]:
    """
    Get all tools in a specific category
    """
    tools = load_all_tools()
    category_tools = [t for t in tools if t.get("category") == category_name]

    if not category_tools:
        raise HTTPException(status_code=404, detail=f"No tools found in category '{category_name}'")

    return category_tools


@router.get("/categories", response_model=list[dict[str, Any]])
async def get_categories() -> list[dict[str, Any]]:
    """
    Get all available tool categories with tool counts
    """
    tools = load_all_tools()

    category_metadata_map = _load_category_metadata_map(UTCP_BASE_PATH)

    # Group by category
    category_counts: dict[str, int] = {}
    for tool in tools:
        cat = tool.get("category", "unknown")
        category_counts[cat] = category_counts.get(cat, 0) + 1

    # Format response
    categories: list[dict[str, Any]] = []
    for cat_id, count in sorted(category_counts.items()):
        payload: dict[str, Any] = {
            "id": cat_id,
            "name": cat_id.replace("_", " ").title(),
            "count": count,
        }
        category_meta = category_metadata_map.get(str(cat_id).strip())
        if isinstance(category_meta, dict):
            icon_url = str(category_meta.get("icon_url") or "").strip()
            if icon_url:
                payload["icon_url"] = icon_url
            display_name = str(category_meta.get("display_name") or "").strip()
            if display_name:
                payload["name"] = display_name
        categories.append(payload)

    return categories


@router.get("/categories/tree", response_model=list[dict[str, Any]])
async def get_categories_tree() -> list[dict[str, Any]]:
    """
    Get hierarchical category tree (category + subcategory path based).

    Response example:
    [
      {
        "id": "ai_builder",
        "path": "ai_builder",
        "total_count": 12,
        "children": [
          {
            "id": "ai_builder/corpus_manager",
            "path": "ai_builder/corpus_manager",
            "total_count": 7,
            "children": []
          }
        ]
      }
    ]
    """
    tools = load_all_tools()
    return _build_category_tree(tools)


@router.post("/reload")
async def reload_utcp_tools():
    """
    Reload UTCP tool registry from disk

    Useful when new tools are added without restarting the server.
    Returns list of added/removed tools.
    """
    try:
        from kait_os_main.core.config_modules.lazy_loading import is_lazy_loading_enabled
        from kait_os_main.tools.tool_registry import get_all_tool_names, load_utcp_manuals_from_disk

        previous_names = set(get_all_tool_names())
        load_utcp_manuals_from_disk()
        current_names = set(get_all_tool_names())
        added = sorted(current_names - previous_names)
        removed = sorted(previous_names - current_names)
        current_count = len(current_names)

        logger.info("[UTCP Reload] Complete: %s tools", current_count)

        return {
            "success": True,
            "mode": "lazy" if is_lazy_loading_enabled() else "eager",
            "message": f"Reloaded {current_count} tools (+{len(added)} -{len(removed)})",
            "previous_count": len(previous_names),
            "current_count": current_count,
            "added": added,
            "removed": removed,
        }
    except Exception as e:
        logger.error(f"[UTCP Reload] Failed to reload tools: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to reload tools: {str(e)}")


@router.post("/reload/{tool_name}")
async def reload_single_tool(tool_name: str):
    """
    Reload a specific tool (clears cache and reloads from disk)

    Useful when a tool definition is modified.
    """
    try:
        from kait_os_main.tools.lazy_tool_registry import lazy_registry

        success = lazy_registry.reload_tool(tool_name)

        if success:
            return {"success": True, "message": f"Tool '{tool_name}' reloaded successfully"}
        else:
            raise HTTPException(status_code=404, detail=f"Tool '{tool_name}' not found or reload failed")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[UTCP Reload] Failed to reload tool {tool_name}: {e}")
        raise HTTPException(status_code=500, detail=str(e))


def _extract_goal_mutation_action(*, tool_name: str, parameters: dict[str, Any]) -> str | None:
    request_payload = parameters.get("request") if isinstance(parameters.get("request"), dict) else parameters
    if not isinstance(request_payload, dict):
        return None
    if tool_name == "goal":
        return str(request_payload.get("action") or "get").strip().lower() or "get"
    if tool_name != "plan":
        return None
    action = str(request_payload.get("action") or "").strip().lower()
    if action != "goal":
        return None
    goal_payload = request_payload.get("goal") if isinstance(request_payload.get("goal"), dict) else {}
    goal_action = goal_payload.get("goal_action") or request_payload.get("goal_action") or goal_payload.get("action")
    return str(goal_action or "get").strip().lower() or "get"


def _has_explicit_planning_scope(parameters: dict[str, Any]) -> bool:
    request_payload = parameters.get("request") if isinstance(parameters.get("request"), dict) else parameters
    if not isinstance(request_payload, dict):
        return False
    scope_values = (
        parameters.get("session_id"),
        parameters.get("scope_key"),
        request_payload.get("session_id"),
        request_payload.get("scope_key"),
    )
    return any(isinstance(value, str) and value.strip() for value in scope_values)


def _reject_unscoped_plan_goal_mutation(*, tool_name: str, parameters: dict[str, Any]) -> dict[str, Any] | None:
    if tool_name not in {"plan", "goal"}:
        return None
    goal_action = _extract_goal_mutation_action(tool_name=tool_name, parameters=parameters)
    if goal_action is None or goal_action == "get":
        return None
    if _has_explicit_planning_scope(parameters):
        return None

    message = (
        "plan goal mutations through /utcp/execute require an explicit session scope"
        if tool_name == "plan"
        else "goal mutations through /utcp/execute require an explicit session scope"
    )
    return {
        "success": False,
        "output": _project_public_tool_output({
            "success": False,
            "error": message,
            "error_code": "plan_goal_scope_required",
            "hint": "Use a session-bound plan/goal endpoint or provide an explicit session_id/scope_key before mutating active goals.",
        }),
    }


async def execute_utcp_tool(
    request: dict[str, Any], *, db: Any = None, current_user: Any = None,
    direct_approval_context: Any = None,
) -> dict[str, Any]:
    """
    Execute a UTCP tool directly (without graph context)

    Request body:
    {
        "tool_name": "build_transaction_graph",
        "parameters": {
            "transactions": [...]
        }
    }

    Returns:
        Tool execution result
    """
    request_manuals_to_restore: dict[str, dict[str, Any]] | None = None
    try:
        tool_name = request.get("tool_name")
        raw_inputs = request.get("inputs")
        raw_parameters = request.get("parameters")

        if not tool_name:
            raise HTTPException(status_code=400, detail="Missing 'tool_name' in request")

        if raw_inputs is not None and not isinstance(raw_inputs, dict):
            raise HTTPException(status_code=400, detail="'inputs' must be an object")
        if raw_parameters is not None and not isinstance(raw_parameters, dict):
            raise HTTPException(status_code=400, detail="'parameters' must be an object")

        parameters = raw_inputs if isinstance(raw_inputs, dict) else (raw_parameters if isinstance(raw_parameters, dict) else {})
        normalized_tool_name = str(tool_name or "").strip().lower()
        admission_evidence, admission_error = await admit_utcp_direct_execution(
            db=db,
            user=current_user,
            tool_name=tool_name,
            tool_args=parameters,
            **({"direct_approval_context": direct_approval_context} if direct_approval_context is not None else {}),
        )
        if admission_evidence is None:
            return {
                "success": False,
                "output": _project_public_tool_output(
                    {
                        "success": False,
                        "status": "denied",
                        "error": admission_error,
                        "error_code": "utcp_direct_execution_denied",
                    },
                    tool_name=tool_name,
                    tool_args=parameters,
                ),
            }

        uses_system_direct_surface = admission_evidence.mode != "user_tool"
        if uses_system_direct_surface and normalized_tool_name == "shell" and isinstance(parameters.get("request"), dict):
            # Only the server-owned Shell surface accepts this compatibility envelope.
            # A user-owned tool named "shell" must receive its own arguments unchanged.
            request_payload = dict(parameters["request"])
            request_payload.update({key: value for key, value in parameters.items() if key != "request"})
            parameters = request_payload

        if uses_system_direct_surface:
            unscoped_plan_goal_error = _reject_unscoped_plan_goal_mutation(
                tool_name=normalized_tool_name,
                parameters=parameters,
            )
            if unscoped_plan_goal_error is not None:
                return unscoped_plan_goal_error

        if admission_evidence.mode == "user_tool":
            from kait_os_main.tools.tool_registry import (
                get_request_utcp_manuals,
                seed_request_user_utcp_manuals_for_names,
            )

            request_manuals_to_restore = get_request_utcp_manuals()
            seeded_count = await seed_request_user_utcp_manuals_for_names(
                db,
                admission_evidence.user_id,
                [str(tool_name)],
            )
            if seeded_count < 1:
                return {
                    "success": False,
                    "output": _project_public_tool_output(
                        {
                            "success": False,
                            "status": "denied",
                            "error": "entitled user tool is unavailable in the active runtime profile",
                            "error_code": "utcp_direct_user_tool_unavailable",
                        },
                        tool_name=tool_name,
                        tool_args=parameters,
                    ),
                }

        codex_result = None
        if uses_system_direct_surface:
            codex_result = await _try_execute_codex_compat_tool(
                tool_name=normalized_tool_name,
                parameters=parameters,
                db=db,
                current_user=current_user,
                admission_evidence=admission_evidence,
            )
        if isinstance(codex_result, dict):
            codex_inspection = _RESULT_CONTRACT_INSPECTOR.inspect_result_contract(codex_result)
            codex_success = codex_inspection.get("outcome") in {"success", "non_terminal"}
            public_codex_result = _project_public_tool_output(
                codex_result,
                tool_name=normalized_tool_name,
                tool_args=parameters,
            )
            return prune_null_values({
                "success": codex_success,
                "output": public_codex_result,
            })

        if uses_system_direct_surface and normalized_tool_name == "shell":
            action_raw = parameters.get("action")
            action: str | None
            if action_raw is None:
                action = "run"
            elif isinstance(action_raw, str):
                action = action_raw.strip().lower() or "run"
            else:
                action = None
            if action in {"status", "logs", "input", "kill"} and not parameters.get("command_id"):
                normalized_error = "command_id is required"
                return prune_null_values({
                    "success": False,
                    "output": _project_public_tool_output({
                        "success": False,
                        "status": "error",
                        "error": normalized_error,
                        "error_code": "missing_required_arguments",
                        "action": action,
                    }, tool_name=normalized_tool_name, tool_args=parameters),
                })

        logger.info(f"[UTCP Execute] Tool: {tool_name}, Params: {list(parameters.keys())}")
        # caller_ai_id는 admission이 소유권 검증까지 끝낸 configured principal이다.
        # 미설정이면 None으로 남아 기존의 identity 없는 외부 표면과 동일하게 동작한다.
        executor = ToolExecutorService(
            db=db,
            user=current_user,
            session_id=None,
            ai_instance_id=admission_evidence.caller_ai_id,
        )
        result = await executor.execute_tool_by_name(
            tool_name=tool_name,
            tool_args=parameters,
            pipeline_state={
                "source": "utcp_router_execute",
                "utcp_direct_admission": admission_evidence,
            },
            **({"direct_approval_context": direct_approval_context} if direct_approval_context is not None else {}),
        )

        inspection_method = getattr(executor, "inspect_result_contract", None)
        inspection = (
            inspection_method(result)
            if callable(inspection_method)
            else _RESULT_CONTRACT_INSPECTOR.inspect_result_contract(result)
        )
        outcome = str(inspection.get("outcome") or "success")
        payload = result.get("result")
        error_message = result.get("error")

        def _normalize_error_value(value: Any) -> Any:
            if value is None:
                return None
            if isinstance(value, dict):
                return value
            text = str(value)
            if "Missing required arguments" in text and "command_id" in text:
                return "command_id is required"
            return text

        if outcome in {"pending_approval", "interrupted", "non_terminal"}:
            return prune_null_values({
                "success": outcome == "non_terminal",
                "output": _project_public_tool_output(
                    result,
                    tool_name=normalized_tool_name,
                    tool_args=parameters,
                ),
            })

        if outcome == "success":
            return prune_null_values({
                "success": True,
                "output": _project_public_tool_output(payload, tool_name=normalized_tool_name, tool_args=parameters),
            })

        if isinstance(payload, dict):
            payload_error = _normalize_error_value(payload.get("error") or payload.get("message"))
            normalized_payload = dict(payload)
            if payload_error is not None:
                normalized_payload["error"] = payload_error
            return prune_null_values({
                "success": False,
                "output": _project_public_tool_output(
                    normalized_payload,
                    tool_name=normalized_tool_name,
                    tool_args=parameters,
                ),
            })

        normalized_error = _normalize_error_value(payload if payload is not None else error_message or "Tool execution failed")
        return prune_null_values({
            "success": False,
            "output": _project_public_tool_output(
                {"success": False, "status": "error", "error": normalized_error},
                tool_name=normalized_tool_name,
                tool_args=parameters,
            ),
        })
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[UTCP Execute] Unexpected error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if request_manuals_to_restore is not None:
            from kait_os_main.tools.tool_registry import set_request_utcp_manuals

            set_request_utcp_manuals(request_manuals_to_restore)


def _extract_bearer_token(request: Request) -> str | None:
    auth_header = request.headers.get("Authorization")
    if isinstance(auth_header, str) and auth_header:
        parts = auth_header.split()
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1]

    query_token = request.query_params.get("token")
    if query_token:
        return query_token
    return None


async def _require_active_user_for_utcp_execute(request: Request) -> Any:
    """
    Auth dependency is resolved lazily to keep router import light for contract/unit tests.
    """
    token = _extract_bearer_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Could not validate credentials")

    try:
        from kait_os_main.services.system.authn import (
            get_current_active_user_short,
            get_current_user_short_from_token,
        )
    except Exception as exc:
        logger.error("[UTCP Execute] Auth runtime unavailable: %s", exc)
        raise HTTPException(status_code=503, detail="Authentication service unavailable") from exc

    user = await get_current_user_short_from_token(token)
    return await get_current_active_user_short(current_user=user)


@router.post("/execute")
async def execute_utcp_tool_endpoint(
    request: dict[str, Any],
    db=Depends(get_db),
    current_user=Depends(_require_active_user_for_utcp_execute),
) -> dict[str, Any]:
    """Authenticated HTTP endpoint wrapper for direct UTCP execution."""
    if "approval_retry_key" in request:
        from kait_os_main.services.tools.direct_tool_approval import submit_direct_request

        async def execute(saved_request, channel):
            return await execute_utcp_tool(saved_request, db=db, current_user=current_user, direct_approval_context=channel)

        return await _direct_approval_call(submit_direct_request(
            store=_direct_approval_store(), owner=_direct_approval_owner(current_user),
            request=request, db=db, execute=execute,
        ))
    result = await execute_utcp_tool(request, db=db, current_user=current_user)

    if db is not None:
        if bool(result.get("success")):
            await db.commit()
        else:
            await db.rollback()

    return result


def _direct_approval_store():
    from kait_os_main.services.tools.direct_tool_approval import DirectToolApprovalStore
    return DirectToolApprovalStore()


def _direct_approval_owner(user):
    from kait_os_main.core.common.uuid_utils import resolve_user_uuid
    owner = resolve_user_uuid(user)
    if owner is None:
        raise HTTPException(status_code=401, detail='Valid owner identity required')
    return owner


async def _direct_approval_call(operation):
    from kait_os_main.services.tools.direct_tool_approval import ApprovalConflict, ApprovalNotFound
    try:
        return await operation
    except ApprovalNotFound:
        raise HTTPException(status_code=404, detail='Approval request not found') from None
    except ApprovalConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None


def _direct_approval_body(body, *, decision=False):
    expected = {'expected_version', 'decision'} if decision else {'expected_version'}
    if set(body) != expected or type(body.get('expected_version')) is not int or body['expected_version'] < 1:
        raise HTTPException(status_code=422, detail='Only the expected version and decision are accepted')
    if decision and body['decision'] not in {'approve', 'reject'}:
        raise HTTPException(status_code=422, detail='Expected approve or reject')
    return body['expected_version']


@router.get('/approvals')
async def list_direct_approvals(retry_key: str | None = None, current_user=Depends(_require_active_user_for_utcp_execute)):
    from kait_os_main.services.tools.direct_tool_approval import public_request
    records = await _direct_approval_call(_direct_approval_store().list(_direct_approval_owner(current_user), retry_key=retry_key))
    return {'requests': [public_request(record, summary=True) for record in records]}


@router.get('/approvals/{request_id}')
async def get_direct_approval(request_id: str, current_user=Depends(_require_active_user_for_utcp_execute)):
    from kait_os_main.services.tools.direct_tool_approval import public_request
    return public_request(await _direct_approval_call(_direct_approval_store().get(_direct_approval_owner(current_user), request_id)))


@router.post('/approvals/{request_id}/decision')
async def decide_direct_approval(request_id: str, body: dict[str, Any], current_user=Depends(_require_active_user_for_utcp_execute)):
    from kait_os_main.services.tools.direct_tool_approval import public_request
    version = _direct_approval_body(body, decision=True)
    result = await _direct_approval_call(_direct_approval_store().decide(_direct_approval_owner(current_user), request_id, version, body['decision']))
    return public_request(result)


@router.post('/approvals/{request_id}/cancel')
async def cancel_direct_approval(request_id: str, body: dict[str, Any], current_user=Depends(_require_active_user_for_utcp_execute)):
    from kait_os_main.services.tools.direct_tool_approval import public_request
    version = _direct_approval_body(body)
    result = await _direct_approval_call(_direct_approval_store().cancel(_direct_approval_owner(current_user), request_id, version))
    return public_request(result)


@router.post('/approvals/{request_id}/dispatch')
async def dispatch_direct_approval(request_id: str, body: dict[str, Any], db=Depends(get_db), current_user=Depends(_require_active_user_for_utcp_execute)):
    from kait_os_main.services.tools.direct_tool_approval import dispatch_direct_request
    version = _direct_approval_body(body)

    async def execute(saved_request, channel):
        return await execute_utcp_tool(saved_request, db=db, current_user=current_user, direct_approval_context=channel)

    return await _direct_approval_call(dispatch_direct_request(
        store=_direct_approval_store(), owner=_direct_approval_owner(current_user),
        request_id=request_id, version=version, db=db, execute=execute,
    ))

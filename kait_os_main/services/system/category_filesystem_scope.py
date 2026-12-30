"""User-owned category project scopes; no parallel filesystem policy engine.

Storage: UserExecutorConfig.custom_settings.category_filesystem_scopes. Keys are
existing AI taxonomy paths. Values are independent full filesystem snapshots.
Absent keys inherit; an empty allowed_paths list is a deny-all root.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select

from kait_os_main.contracts.intelligence_taxonomy import normalize_category_path
from kait_os_main.core.interfaces.filesystem import FileSystemConfig
from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.db_models.user_executor_config import UserExecutorConfig

SETTINGS_KEY = "category_filesystem_scopes"
EXECUTION_KEY = "_category_filesystem_scope_snapshot"


def resolve_category_override(roots: dict, category: str, *, include_self: bool = True):
    parts = normalize_category_path(category).split(".")
    for length in range(len(parts) if include_self else len(parts) - 1, 0, -1):
        ancestor = ".".join(parts[:length])
        if ancestor in roots:
            return ancestor, deepcopy(roots[ancestor])
    return None, None


def config_payload(config: FileSystemConfig) -> dict[str, Any]:
    return {"allowed_paths": list(config.allowed_paths), "read_only": bool(config.read_only),
            "unrestricted": bool(config.unrestricted), "dangerous_actions": dict(config.dangerous_actions or {}),
            "max_output_chars": config.max_output_chars}


def normalize_project_config(value: dict) -> dict:
    from kait_os_main.services.system.config_provider.runtime.filesystem import _parse_verified_filesystem_config, FileSystemPolicyResolutionError

    if not isinstance(value, dict) or set(value) - {"allowed_paths", "read_only", "unrestricted", "dangerous_actions", "max_output_chars", "shell_execution", "shell_network"}:
        raise ValueError("Invalid project filesystem config fields")
    if "allowed_paths" not in value or not isinstance(value["allowed_paths"], list):
        raise ValueError("allowed_paths must be an explicit list (empty means deny all)")
    if value.get("unrestricted", False) is not False:
        raise ValueError("Project scope cannot enable unrestricted access")
    if any(not isinstance(path, str) or not Path(path).expanduser().is_absolute() for path in value["allowed_paths"]):
        raise ValueError("Project roots must be absolute directory paths")
    actions = value.get("dangerous_actions", {})
    if not isinstance(actions, dict) or any(not isinstance(key, str) or not key or rule not in ("allow", "ask", "deny") for key, rule in actions.items()):
        raise ValueError("Invalid action policies")
    try:
        config = _parse_verified_filesystem_config({**value, "unrestricted": False})
    except FileSystemPolicyResolutionError as exc:
        raise ValueError(str(exc)) from exc
    if any(not Path(path).is_dir() for path in config.allowed_paths):
        raise ValueError("Project roots must be existing directories")
    mode = value.get("shell_execution", "isolated")
    if mode not in ("isolated", "local_workspace"):
        raise ValueError("Invalid project shell execution mode")
    network = value.get("shell_network", "none")
    if network not in ("none", "bridge"):
        raise ValueError("Project shell network must be none or bridge")
    return {**config_payload(config), **({"shell_execution": mode} if "shell_execution" in value else {}),
            **({"shell_network": network} if "shell_network" in value else {})}


def _within(path: str, root: str) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def constrain_project_config(value: dict, ceiling: FileSystemConfig | None = None) -> FileSystemConfig:
    """Parse a replacement snapshot; only an actual system ceiling may constrain it.

    User-global FILESYSTEM_CONFIG is a fallback, NOT a system security ceiling.
    Normal category resolution never supplies it here. Downstream Tool Gate,
    filesystem backend, and subprocess isolation retain their own enforcement.
    """
    from kait_os_main.services.system.config_provider.runtime.filesystem import parse_filesystem_config

    config = parse_filesystem_config(value)
    if ceiling is None:
        return config
    paths = list(config.allowed_paths)
    if not ceiling.unrestricted:
        # Intersection of directory trees: preserve the narrower directory.
        paths = list(dict.fromkeys(
            path if _within(path, root) else root
            for path in paths for root in ceiling.allowed_paths
            if _within(path, root) or _within(root, path)
        ))
    rank = {"allow": 0, "ask": 1, "deny": 2}
    actions = dict(config.dangerous_actions or {})
    for action, rule in (ceiling.dangerous_actions or {}).items():
        actions[action] = max(actions.get(action, "ask"), rule, key=lambda r: rank.get(r, 1))
    return FileSystemConfig(allowed_paths=paths, unrestricted=False,
                            read_only=config.read_only or ceiling.read_only,
                            dangerous_actions=actions, max_output_chars=ceiling.max_output_chars)


async def _settings(db, user_id, *, lock=False):
    query = select(UserExecutorConfig).where(UserExecutorConfig.user_id == UUID(str(user_id)))
    if lock:
        query = query.with_for_update()
    return await db.scalar(query)


async def _assert_owned_category(db, user_id, category: str) -> None:
    # Categories are virtual ancestor nodes of this user's AI declarations.
    categories = await db.scalars(select(AIInstance.category).where(AIInstance.user_id == UUID(str(user_id))))
    if not any(path == category or str(path).startswith(category + ".") for path in categories):
        raise LookupError("Category not found for current user")


async def get_category_scope(db, user_id, category: str, *, require_owned=True) -> dict:
    from kait_os_main.services.system.config_provider.runtime.filesystem import load_filesystem_config

    category = normalize_category_path(category)
    if require_owned:
        await _assert_owned_category(db, user_id, category)
    row = await _settings(db, user_id)
    roots = (row.custom_settings or {}).get(SETTINGS_KEY, {}) if row else {}
    if not isinstance(roots, dict):
        raise ValueError("Invalid stored category filesystem scopes")
    # Explicit opt-out prevents recursion and keeps legacy global precedence intact.
    global_config = await load_filesystem_config({"db": db, "user_id": user_id, "_skip_category_filesystem_scope": True})
    source, value = resolve_category_override(roots, category)
    inherited_source, inherited = resolve_category_override(roots, category, include_self=False)
    # A category snapshot replaces both ancestor and global fallback completely.
    # Never mistake the user's fallback roots/read-only/actions for system ceilings.
    effective = constrain_project_config(value) if value is not None else global_config
    parent = constrain_project_config(inherited) if inherited is not None else global_config
    return {"category": category, "independent": category in roots, "source_category": source,
            "config": deepcopy(roots.get(category)), "effective_config": config_payload(effective),
            "inherited_config": config_payload(parent), "inherited_source_category": inherited_source,
            "shell_execution": (value or {}).get("shell_execution", "isolated"),
            "inherited_shell_execution": (inherited or {}).get("shell_execution", "isolated"),
            "shell_network": (value or {}).get("shell_network", "none"),
            "inherited_shell_network": (inherited or {}).get("shell_network", "none"),
            "working_directory": effective.allowed_paths[0] if source and len(effective.allowed_paths) == 1 else None}


async def set_category_scope(db, user_id, category: str, *, independent: bool, config: dict | None) -> dict:
    category = normalize_category_path(category)
    await _assert_owned_category(db, user_id, category)
    normalized = normalize_project_config(config) if independent else None
    row = await _settings(db, user_id, lock=True)
    if row is None:
        from kait_os_main.crud.user import get_or_create_user_config
        row = await get_or_create_user_config(db, UUID(str(user_id)))
    settings = deepcopy(row.custom_settings or {})
    roots = settings.setdefault(SETTINGS_KEY, {})
    if independent:
        roots[category] = normalized
    else:
        roots.pop(category, None)
    row.custom_settings = settings
    await db.commit()
    return await get_category_scope(db, user_id, category)


async def resolve_execution_scope(db, user_id, ai_instance_id) -> dict | None:
    ai = await db.scalar(select(AIInstance).where(
        AIInstance.ai_instance_id == UUID(str(ai_instance_id)), AIInstance.user_id == UUID(str(user_id))))
    if ai is None:
        raise LookupError("Execution AI not found for current user")
    result = await get_category_scope(db, user_id, ai.category, require_owned=False)
    if result["source_category"] is None:
        return None
    return {"user_id": str(user_id), "ai_instance_id": str(ai_instance_id),
            "category": result["category"], "source_category": result["source_category"],
            "filesystem_config": result["effective_config"], "project_working_directory": result["working_directory"],
            "project_shell_execution": result["shell_execution"], "project_shell_network": result["shell_network"]}


def reparent_scope_roots(roots: dict, old: str, new: str) -> dict:
    """Move independent subtree snapshots with category identity, not inheritance."""
    old, new = normalize_category_path(old), normalize_category_path(new)
    if new.startswith(old + "."):
        raise ValueError("Cannot move a category into its descendant")
    moved = {key: value for key, value in roots.items() if key == old or key.startswith(old + ".")}
    result = deepcopy({key: value for key, value in roots.items() if key not in moved})
    for key, value in moved.items():
        target = new + key[len(old):]
        if target in result:
            raise ValueError("Destination already has an independent filesystem scope")
        result[target] = deepcopy(value)
    return result


async def move_category_subtree(db, user_id, old: str, new: str) -> int:
    """Atomic AI category move plus scope keys; running execution caches are untouched."""
    old, new = normalize_category_path(old), normalize_category_path(new)
    await _assert_owned_category(db, user_id, old)
    if old == new:
        return 0
    if new == "_uncategorized":
        raise ValueError("Use AI category updates to uncategorize individual AIs")
    row = await _settings(db, user_id, lock=True)
    settings = deepcopy(row.custom_settings or {}) if row else {}
    roots = settings.get(SETTINGS_KEY, {})
    settings[SETTINGS_KEY] = reparent_scope_roots(roots, old, new)
    ais = await db.scalars(select(AIInstance).where(AIInstance.user_id == UUID(str(user_id))))
    count = 0
    for ai in ais:
        if ai.category == old or ai.category.startswith(old + "."):
            ai.category = new + ai.category[len(old):]
            count += 1
    if row:
        row.custom_settings = settings
    await db.commit()
    return count

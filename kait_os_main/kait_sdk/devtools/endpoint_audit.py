#!/usr/bin/env python3
"""Endpoint contract audit between backend routers and kait_sdk.

- Parses startup/router_specs.py as the single source of router registration truth
- Statically resolves APIRouter routes (including include_router chains)
- Parses kait_sdk client/resources for HTTP call endpoints
- Reports SDK endpoints missing in backend and backend endpoints missing in SDK

Designed to run without importing backend modules.
"""

from __future__ import annotations

import ast
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

REPO_ROOT = Path(__file__).resolve().parents[3]
ROUTER_SPECS_FILE = REPO_ROOT / "kait_os_main" / "startup" / "router_specs.py"
SDK_DIR = REPO_ROOT / "kait_os_main" / "kait_sdk"

HTTP_METHODS = {
    "get",
    "post",
    "put",
    "delete",
    "patch",
    "options",
    "head",
}

SDK_SURFACE_EXCLUDED_BACKEND_PATHS = frozenset(
    {
        "/api/v1/connectors/auth/callback",
        "/api/v1/connectors/auth/universal-callback",
        "/api/v1/connectors/auth/{}/callback",
        # Google Pub/Sub invokes this authenticated service-to-service ingress;
        # it is not an end-user SDK operation.
        "/api/v1/connectors/gmail/push/{}",
        "/api/v1/providers/oauth/callback",
        "/api/v1/auth/social/{}/callback",
        # Legacy MCP tool_app aliases must not become required SDK surface.
        "/api/v1/tools/mcp/apps/bridge",
        "/api/v1/tools/mcp/apps/state/get",
        "/api/v1/tools/mcp/apps/state/set",
        "/api/v1/tools/mcp/apps/state/delete",
    }
)


@dataclass(frozen=True)
class RouteDef:
    method: str
    path: str
    source: str
    lineno: int


@dataclass(frozen=True)
class RouterRegistration:
    module_path: str
    prefix: str


@dataclass(frozen=True)
class RouterPathStyleIssue:
    module_path: str
    source: str
    lineno: int
    route_path: str


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _normalize_path(path: str) -> str:
    if not path:
        return "/"
    if "?" in path:
        path = path.split("?", 1)[0]
    import re

    path = re.sub(r"\{[^}]+\}", "{}", path)
    if path != "/" and path.endswith("/"):
        return path[:-1]
    return path


def _join_paths(*parts: str) -> str:
    out = ""
    for part in parts:
        if not part:
            continue
        if not part.startswith("/"):
            part = "/" + part
        if out.endswith("/"):
            out = out[:-1]
        out += part
    return out or "/"


def _const_str(value: ast.AST | None) -> str | None:
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return value.value
    return None


def _const_bool(value: ast.AST | None) -> bool | None:
    if isinstance(value, ast.Constant) and isinstance(value.value, bool):
        return value.value
    return None


def _resolve_module_source_path(module_path: str) -> Path | None:
    parts = module_path.split(".")
    if not parts or parts[0] != "kait_os_main":
        return None

    module_rel = Path(*parts[1:])
    py_path = REPO_ROOT / "kait_os_main" / module_rel.with_suffix(".py")
    if py_path.exists():
        return py_path

    package_init = REPO_ROOT / "kait_os_main" / module_rel / "__init__.py"
    if package_init.exists():
        return package_init

    return None


def _resolve_import_module(
    *,
    current_module: str,
    is_current_package: bool,
    module_name: str | None,
    level: int,
) -> str | None:
    if level == 0:
        return module_name

    if is_current_package:
        base_package = current_module
    else:
        if "." not in current_module:
            return None
        base_package = current_module.rsplit(".", 1)[0]

    base_parts = base_package.split(".")
    up = max(level - 1, 0)
    if up > len(base_parts):
        return None

    prefix_parts = base_parts[:-up] if up else base_parts
    module_parts = module_name.split(".") if module_name else []
    resolved_parts = [part for part in [*prefix_parts, *module_parts] if part]
    return ".".join(resolved_parts) if resolved_parts else None


def _eval_string_expr(value: ast.AST | None, constants: dict[str, str]) -> str | None:
    if value is None:
        return None
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return value.value
    if isinstance(value, ast.Name):
        return constants.get(value.id)
    if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add):
        left = _eval_string_expr(value.left, constants)
        right = _eval_string_expr(value.right, constants)
        if left is None or right is None:
            return None
        return left + right
    if isinstance(value, ast.JoinedStr):
        parts: list[str] = []
        for item in value.values:
            if isinstance(item, ast.Constant) and isinstance(item.value, str):
                parts.append(item.value)
                continue
            if isinstance(item, ast.FormattedValue):
                item_value = _eval_string_expr(item.value, constants)
                if item_value is None:
                    return None
                parts.append(item_value)
                continue
            return None
        return "".join(parts)
    return None


def _collect_module_string_constants(
    *,
    module_path: str,
    cache: dict[str, dict[str, str]],
    visiting: set[str],
) -> dict[str, str]:
    if module_path in cache:
        return cache[module_path]
    if module_path in visiting:
        return {}

    source_path = _resolve_module_source_path(module_path)
    if source_path is None:
        cache[module_path] = {}
        return {}

    visiting.add(module_path)
    tree = ast.parse(_read_text(source_path))
    constants: dict[str, str] = {}

    is_current_package = source_path.name == "__init__.py"
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom):
            continue
        target_module = _resolve_import_module(
            current_module=module_path,
            is_current_package=is_current_package,
            module_name=node.module,
            level=node.level,
        )
        if not target_module:
            continue

        imported_constants = _collect_module_string_constants(
            module_path=target_module,
            cache=cache,
            visiting=visiting,
        )
        for alias in node.names:
            if alias.name == "*":
                continue
            imported_name = alias.name
            local_name = alias.asname or imported_name
            value = imported_constants.get(imported_name)
            if value is not None:
                constants[local_name] = value

    changed = True
    while changed:
        changed = False
        for node in tree.body:
            if isinstance(node, ast.Assign):
                value = _eval_string_expr(node.value, constants)
                if value is None:
                    continue
                for target in node.targets:
                    if not isinstance(target, ast.Name):
                        continue
                    if constants.get(target.id) == value:
                        continue
                    constants[target.id] = value
                    changed = True
            elif isinstance(node, ast.AnnAssign):
                if not isinstance(node.target, ast.Name):
                    continue
                value = _eval_string_expr(node.value, constants)
                if value is None:
                    continue
                if constants.get(node.target.id) == value:
                    continue
                constants[node.target.id] = value
                changed = True

    visiting.remove(module_path)
    cache[module_path] = constants
    return constants


def _collect_router_registrations() -> list[RouterRegistration]:
    tree = ast.parse(_read_text(ROUTER_SPECS_FILE))
    constants = _collect_module_string_constants(
        module_path="kait_os_main.startup.router_specs",
        cache={},
        visiting=set(),
    )
    registrations: list[RouterRegistration] = []

    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "RouterSpec"):
            continue

        module_path: str | None = None
        prefix = ""

        if node.args:
            module_path = _eval_string_expr(node.args[0], constants)
        if len(node.args) >= 2:
            prefix = _eval_string_expr(node.args[1], constants) or ""

        for kw in node.keywords:
            if kw.arg == "module_path":
                module_path = _eval_string_expr(kw.value, constants) or module_path
            elif kw.arg == "prefix":
                prefix = _eval_string_expr(kw.value, constants) or prefix

        if module_path:
            registrations.append(RouterRegistration(module_path=module_path, prefix=prefix))

    return registrations


def _resolve_module_source(module_path: str) -> tuple[Path | None, bool]:
    """Resolve module path to source file.

    Returns:
        (path, is_package)
    """
    source_path = _resolve_module_source_path(module_path)
    if source_path is None:
        return None, False
    return source_path, source_path.name == "__init__.py"


def collect_router_spec_resolution_issues() -> tuple[list[RouterRegistration], list[RouterRegistration]]:
    """Return unresolved or package-based router spec registrations.

    - unresolved: module path does not map to source file/package
    - package_based: module path resolves to __init__.py package (facade indirection)
    """
    unresolved: list[RouterRegistration] = []
    package_based: list[RouterRegistration] = []

    for registration in _collect_router_registrations():
        source_path, is_package = _resolve_module_source(registration.module_path)
        if source_path is None:
            unresolved.append(registration)
            continue
        if is_package:
            package_based.append(registration)

    return unresolved, package_based


def _collect_import_maps(
    *,
    tree: ast.AST,
    current_module: str,
    is_current_package: bool,
) -> tuple[dict[str, str], dict[str, str]]:
    """Collect import aliases used by include_router chaining.

    Returns:
        (imported_router_aliases, imported_module_aliases)
    """
    imported_router_aliases: dict[str, str] = {}
    imported_module_aliases: dict[str, str] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            target_module = _resolve_import_module(
                current_module=current_module,
                is_current_package=is_current_package,
                module_name=node.module,
                level=node.level,
            )
            if not target_module:
                continue

            for alias in node.names:
                local_name = alias.asname or alias.name
                if alias.name == "router":
                    imported_router_aliases[local_name] = target_module
                else:
                    imported_module_aliases[local_name] = f"{target_module}.{alias.name}"

        elif isinstance(node, ast.Import):
            for alias in node.names:
                local_name = alias.asname or alias.name.split(".", 1)[0]
                imported_module_aliases[local_name] = alias.name

    return imported_router_aliases, imported_module_aliases


def _collect_router_prefixes(tree: ast.AST) -> dict[str, str]:
    router_prefixes: dict[str, str] = {}

    def _capture(target: ast.expr, value: ast.AST) -> None:
        if not (isinstance(target, ast.Name) and isinstance(value, ast.Call)):
            return
        func = value.func
        is_apirouter = (
            isinstance(func, ast.Name)
            and func.id == "APIRouter"
            or isinstance(func, ast.Attribute)
            and func.attr == "APIRouter"
        )
        if not is_apirouter:
            return

        prefix = ""
        for kw in value.keywords:
            if kw.arg == "prefix":
                prefix = _const_str(kw.value) or ""
                break
        router_prefixes[target.id] = prefix

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                _capture(target, node.value)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            _capture(node.target, node.value)

    return router_prefixes


def _collect_local_route_literals(
    *,
    tree: ast.AST,
    router_prefixes: dict[str, str],
) -> list[tuple[str, int]]:
    routes: list[tuple[str, int]] = []

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue

        for deco in node.decorator_list:
            if not isinstance(deco, ast.Call):
                continue
            if not isinstance(deco.func, ast.Attribute):
                continue
            if not isinstance(deco.func.value, ast.Name):
                continue

            router_name = deco.func.value.id
            if router_name not in router_prefixes:
                continue

            method = deco.func.attr.lower()
            if method not in HTTP_METHODS:
                continue
            if not deco.args:
                continue

            include_in_schema = True
            for kw in deco.keywords:
                if kw.arg == "include_in_schema":
                    include_in_schema = _const_bool(kw.value) is not False
                    break
            if not include_in_schema:
                continue

            route_path = _const_str(deco.args[0])
            if route_path is None:
                continue

            routes.append((route_path, deco.lineno))

    return routes


def collect_router_prefix_contract_issues() -> tuple[list[RouterPathStyleIssue], list[RouterPathStyleIssue]]:
    """Collect RouterSpec prefix style issues.

    Returns:
        - empty_prefix_versioned:
            spec.prefix is empty while local route literal starts with /api/v1/
        - prefixed_spec_absolute_api:
            spec.prefix is non-empty while local route literal starts with /api/
    """
    empty_prefix_versioned: list[RouterPathStyleIssue] = []
    prefixed_spec_absolute_api: list[RouterPathStyleIssue] = []

    for registration in _collect_router_registrations():
        source_path, _ = _resolve_module_source(registration.module_path)
        if source_path is None:
            continue

        tree = ast.parse(_read_text(source_path))
        router_prefixes = _collect_router_prefixes(tree)

        for route_path, lineno in _collect_local_route_literals(
            tree=tree,
            router_prefixes=router_prefixes,
        ):
            issue = RouterPathStyleIssue(
                module_path=registration.module_path,
                source=str(source_path),
                lineno=lineno,
                route_path=route_path,
            )
            if registration.prefix:
                if route_path.startswith("/api/"):
                    prefixed_spec_absolute_api.append(issue)
                continue

            if route_path.startswith("/api/v1/"):
                empty_prefix_versioned.append(issue)

    return empty_prefix_versioned, prefixed_spec_absolute_api


def _extract_local_routes(
    *,
    tree: ast.AST,
    source: Path,
    router_prefixes: dict[str, str],
    inherited_prefix: str,
) -> list[RouteDef]:
    routes: list[RouteDef] = []

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue

        for deco in node.decorator_list:
            if not isinstance(deco, ast.Call):
                continue
            if not isinstance(deco.func, ast.Attribute):
                continue
            if not isinstance(deco.func.value, ast.Name):
                continue

            router_name = deco.func.value.id
            if router_name not in router_prefixes:
                continue

            method = deco.func.attr.lower()
            if method not in HTTP_METHODS:
                continue
            if not deco.args:
                continue

            include_in_schema = True
            for kw in deco.keywords:
                if kw.arg == "include_in_schema":
                    include_in_schema = _const_bool(kw.value) is not False
                    break
            if not include_in_schema:
                continue

            path_arg = deco.args[0]
            route_path = _const_str(path_arg)
            if route_path is None:
                continue

            full_path = _join_paths(inherited_prefix, router_prefixes.get(router_name, ""), route_path)
            routes.append(
                RouteDef(
                    method=method.upper(),
                    path=full_path,
                    source=str(source),
                    lineno=deco.lineno,
                )
            )

    return routes


def _extract_include_router_links(
    *,
    tree: ast.AST,
    router_prefixes: dict[str, str],
    imported_router_aliases: dict[str, str],
    imported_module_aliases: dict[str, str],
    inherited_prefix: str,
) -> list[tuple[str, str]]:
    """Extract (child_module_path, child_inherited_prefix)."""
    links: list[tuple[str, str]] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not (isinstance(node.func, ast.Attribute) and node.func.attr == "include_router"):
            continue
        if not isinstance(node.func.value, ast.Name):
            continue
        if not node.args:
            continue

        parent_router_name = node.func.value.id
        if parent_router_name not in router_prefixes:
            continue

        child_module: str | None = None
        child_expr = node.args[0]

        if isinstance(child_expr, ast.Name):
            child_module = imported_router_aliases.get(child_expr.id)
        elif (
            isinstance(child_expr, ast.Attribute)
            and child_expr.attr == "router"
            and isinstance(child_expr.value, ast.Name)
        ):
            child_module = imported_module_aliases.get(child_expr.value.id)

        if not child_module:
            continue

        include_prefix = ""
        for kw in node.keywords:
            if kw.arg == "prefix":
                include_prefix = _const_str(kw.value) or ""
                break

        child_inherited_prefix = _join_paths(
            inherited_prefix,
            router_prefixes.get(parent_router_name, ""),
            include_prefix,
        )
        links.append((child_module, child_inherited_prefix))

    return links


def _collect_routes_from_module(
    *,
    module_path: str,
    inherited_prefix: str,
    trail: set[tuple[str, str]],
) -> list[RouteDef]:
    visit_key = (module_path, inherited_prefix)
    if visit_key in trail:
        return []

    source_path, is_package = _resolve_module_source(module_path)
    if source_path is None:
        return []

    tree = ast.parse(_read_text(source_path))

    router_prefixes = _collect_router_prefixes(tree)
    imported_router_aliases, imported_module_aliases = _collect_import_maps(
        tree=tree,
        current_module=module_path,
        is_current_package=is_package,
    )

    local_routes = _extract_local_routes(
        tree=tree,
        source=source_path,
        router_prefixes=router_prefixes,
        inherited_prefix=inherited_prefix,
    )

    next_trail = set(trail)
    next_trail.add(visit_key)

    routes = list(local_routes)

    include_links = _extract_include_router_links(
        tree=tree,
        router_prefixes=router_prefixes,
        imported_router_aliases=imported_router_aliases,
        imported_module_aliases=imported_module_aliases,
        inherited_prefix=inherited_prefix,
    )
    for child_module, child_prefix in include_links:
        routes.extend(
            _collect_routes_from_module(
                module_path=child_module,
                inherited_prefix=child_prefix,
                trail=next_trail,
            )
        )

    return routes


def collect_backend_routes() -> list[RouteDef]:
    routes: list[RouteDef] = []

    for registration in _collect_router_registrations():
        routes.extend(
            _collect_routes_from_module(
                module_path=registration.module_path,
                inherited_prefix=registration.prefix,
                trail=set(),
            )
        )

    return routes


def _string_from_expr(expr: ast.AST, constants: dict[str, str]) -> str | None:
    resolved = _eval_string_expr(expr, constants)
    if resolved is not None:
        return resolved

    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.JoinedStr):
        parts: list[str] = []
        for value in expr.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            elif isinstance(value, ast.FormattedValue):
                formatted_value = _eval_string_expr(value.value, constants)
                if formatted_value is not None:
                    parts.append(formatted_value)
                    continue
                try:
                    parts.append("{" + ast.unparse(value.value) + "}")
                except Exception:
                    parts.append("{}")
        return "".join(parts)
    return None


def _extract_path_from_url(raw: str) -> str | None:
    if not raw:
        return None
    if raw.startswith("/"):
        return raw
    for marker in ("/api", "/v1", "/context-visibility"):
        idx = raw.find(marker)
        if idx >= 0:
            return raw[idx:]
    return None


def _extract_sdk_endpoints_from_tree(
    tree: ast.AST,
    source: str,
    constants: dict[str, str],
) -> list[RouteDef]:
    endpoints: list[RouteDef] = []

    def add_endpoint(path: str | None, lineno: int, method: str | None = None) -> None:
        if not path:
            return
        endpoints.append(
            RouteDef(
                method=(method or "").upper(),
                path=path,
                source=source,
                lineno=lineno,
            )
        )

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue

        # self._request(method, endpoint, ...)
        if isinstance(node.func, ast.Attribute) and node.func.attr == "_request":
            if len(node.args) >= 2:
                endpoint_expr = node.args[1]
                endpoint_raw = _string_from_expr(endpoint_expr, constants)
                path = _extract_path_from_url(endpoint_raw) if endpoint_raw else None
                add_endpoint(path, node.lineno)
            else:
                for kw in node.keywords:
                    if kw.arg == "endpoint":
                        endpoint_raw = _string_from_expr(kw.value, constants)
                        path = _extract_path_from_url(endpoint_raw) if endpoint_raw else None
                        add_endpoint(path, node.lineno)
            continue

        # self._http_client.<method>(url, ...)
        if isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            if attr in {"get", "post", "put", "delete", "patch", "request", "stream"}:
                # url arg position depends on method
                url_arg_index = 1 if attr in {"request", "stream"} else 0
                url_expr = None
                if len(node.args) > url_arg_index:
                    url_expr = node.args[url_arg_index]
                else:
                    for kw in node.keywords:
                        if kw.arg == "url":
                            url_expr = kw.value
                            break
                if url_expr is not None:
                    url_raw = _string_from_expr(url_expr, constants)
                    path = _extract_path_from_url(url_raw) if url_raw else None
                    add_endpoint(path, node.lineno, method=attr)

    return endpoints


def collect_sdk_routes() -> list[RouteDef]:
    routes: list[RouteDef] = []
    constants_cache: dict[str, dict[str, str]] = {}
    visiting: set[str] = set()

    # client.py
    client_path = SDK_DIR / "client.py"
    client_tree = ast.parse(_read_text(client_path))
    client_constants = _collect_module_string_constants(
        module_path="kait_os_main.kait_sdk.client",
        cache=constants_cache,
        visiting=visiting,
    )
    routes.extend(_extract_sdk_endpoints_from_tree(client_tree, str(client_path), client_constants))

    # resources/*.py
    resources_dir = SDK_DIR / "resources"
    for resource_file in resources_dir.glob("*.py"):
        if resource_file.name == "__init__.py":
            continue
        tree = ast.parse(_read_text(resource_file))
        module_path = f"kait_os_main.kait_sdk.resources.{resource_file.stem}"
        constants = _collect_module_string_constants(
            module_path=module_path,
            cache=constants_cache,
            visiting=visiting,
        )
        routes.extend(_extract_sdk_endpoints_from_tree(tree, str(resource_file), constants))

    return routes


def _dedupe_by_path(routes: Iterable[RouteDef]) -> dict[str, list[RouteDef]]:
    out: dict[str, list[RouteDef]] = {}
    for route in routes:
        key = _normalize_path(route.path)
        out.setdefault(key, []).append(route)
    return out


def _derive_sdk_surface_prefix(path: str) -> str:
    parts = [part for part in path.split("/") if part]
    if not parts:
        return "/"

    if parts[0] == "api":
        if len(parts) >= 3 and parts[1] == "v1":
            return f"/api/v1/{parts[2]}"
        if len(parts) >= 2 and parts[1] == "execution":
            return "/api/execution"
        if len(parts) >= 3 and parts[1] == "pipeline" and parts[2] == "control":
            return "/api/pipeline/control"
        if len(parts) >= 2 and parts[1] == "intelligence-taxonomy":
            return "/api/intelligence-taxonomy"
        if len(parts) >= 2:
            return f"/api/{parts[1]}"
        return "/api"

    if parts[0] == "context-visibility":
        return "/context-visibility"
    if parts[0] == "v1":
        return "/v1"
    return f"/{parts[0]}"


def _path_matches_prefix(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _is_sdk_surface_backend_path(path: str) -> bool:
    return path not in SDK_SURFACE_EXCLUDED_BACKEND_PATHS


def collect_backend_missing_in_sdk_surface(
    backend_routes: Iterable[RouteDef] | None = None,
    sdk_routes: Iterable[RouteDef] | None = None,
) -> list[str]:
    if backend_routes is None:
        backend_routes = collect_backend_routes()
    if sdk_routes is None:
        sdk_routes = collect_sdk_routes()

    backend_map = _dedupe_by_path(backend_routes)
    sdk_map = _dedupe_by_path(sdk_routes)

    backend_paths = set(backend_map.keys())
    sdk_paths = set(sdk_map.keys())
    backend_missing = sorted(backend_paths - sdk_paths)
    sdk_surface_prefixes = sorted({_derive_sdk_surface_prefix(path) for path in sdk_paths})

    return sorted(
        path
        for path in backend_missing
        if _is_sdk_surface_backend_path(path)
        and any(_path_matches_prefix(path, prefix) for prefix in sdk_surface_prefixes)
    )


def main() -> int:
    unresolved_specs, package_specs = collect_router_spec_resolution_issues()
    if unresolved_specs or package_specs:
        print("Router spec resolution errors:")
        for spec in unresolved_specs:
            print(f"  unresolved: {spec.module_path}")
        for spec in package_specs:
            print(f"  package facade not allowed: {spec.module_path}")
        print()
        return 2

    empty_prefix_versioned, prefixed_spec_absolute_api = collect_router_prefix_contract_issues()
    if empty_prefix_versioned or prefixed_spec_absolute_api:
        print("Router path prefix style errors:")
        for issue in empty_prefix_versioned:
            print(
                "  empty RouterSpec prefix with versioned route path: "
                f"{issue.module_path}:{issue.lineno} ({issue.route_path})"
            )
        for issue in prefixed_spec_absolute_api:
            print(
                "  non-empty RouterSpec prefix with absolute /api route path: "
                f"{issue.module_path}:{issue.lineno} ({issue.route_path})"
            )
        print()
        return 2

    backend_routes = collect_backend_routes()
    sdk_routes = collect_sdk_routes()

    backend_map = _dedupe_by_path(backend_routes)
    sdk_map = _dedupe_by_path(sdk_routes)

    backend_paths = set(backend_map.keys())
    sdk_paths = set(sdk_map.keys())

    sdk_missing = sorted(sdk_paths - backend_paths)
    backend_missing = sorted(backend_paths - sdk_paths)
    sdk_surface_prefixes = sorted({_derive_sdk_surface_prefix(path) for path in sdk_paths})
    backend_missing_in_sdk_surface = collect_backend_missing_in_sdk_surface(
        backend_routes=backend_routes,
        sdk_routes=sdk_routes,
    )

    print("Backend endpoints:", len(backend_paths))
    print("SDK endpoints:", len(sdk_paths))
    print()

    if sdk_missing:
        print("SDK -> Backend missing (SDK references not found in backend):")
        for path in sdk_missing:
            samples = sdk_map[path][:2]
            locations = ", ".join(f"{Path(s.source).name}:{s.lineno}" for s in samples)
            print(f"  {path}  [{locations}]")
        print()
    else:
        print("SDK -> Backend missing: none")
        print()

    if backend_missing:
        print("Backend -> SDK missing (backend endpoints not referenced in SDK):")
        for path in backend_missing:
            samples = backend_map[path][:2]
            locations = ", ".join(f"{Path(s.source).name}:{s.lineno}" for s in samples)
            print(f"  {path}  [{locations}]")
        print()
    else:
        print("Backend -> SDK missing: none")
        print()

    if backend_missing_in_sdk_surface:
        print("Backend -> SDK missing within SDK-owned API surface:")
        print(f"  total: {len(backend_missing_in_sdk_surface)}")

        grouped: dict[str, int] = {}
        for path in backend_missing_in_sdk_surface:
            matched_prefix = next(
                (prefix for prefix in sdk_surface_prefixes if _path_matches_prefix(path, prefix)),
                None,
            )
            if not matched_prefix:
                continue
            grouped[matched_prefix] = grouped.get(matched_prefix, 0) + 1

        for prefix, count in sorted(grouped.items(), key=lambda item: (-item[1], item[0])):
            print(f"  {prefix}: {count}")
        print()
    else:
        print("Backend -> SDK missing within SDK-owned API surface: none")
        print()

    # Exit code: 0 only when the SDK surface fully converges with the backend.
    return 1 if sdk_missing or backend_missing_in_sdk_surface else 0


if __name__ == "__main__":
    sys.exit(main())

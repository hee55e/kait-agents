"""
Client Build Profile (manifest-driven, packaging-safe).

Goals:
- 자동 스캔으로 동적 모듈/리소스 누락 방지
- gitignore + profile 기반 필터링 일관화
- PyInstaller/Nuitka 공통 입력(모듈/데이터 리스트) 제공
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

DEFAULT_PROFILE = {
    "profile_name": "client_local",
    "mode": "balanced",  # balanced | full
    "use_gitignore": True,
    "exclude_dirs": [
        ".git",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        "node_modules",
        "dist",
        "build",
        "out",
        "target",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "kait_sdk",
        "tests",
        "test",
        "docs",
        "External sources",
        "openclaw-main",
        "kait_desktop",
    ],
    "exclude_globs": [
        "*.pyc",
        "*.pyo",
        "*.pyd",
        "*.so",
        "*.dll",
        "*.dylib",
        "*.log",
        "*.tmp",
        "*.swp",
    ],
    # .gitignore에 의해 제외되더라도 강제로 포함할 경로
    "force_include_globs": [
        "kait_studio/dist/**",
        "kait_os_main/builtin_assets/**",
        "kait_os_main/platforms/client/assets/**",
        "kait_os_main/core/storage/**",
    ],
    "extra_module_imports": [
        "kait_os_main.app",
        "kait_os_main.run",
        "kait_os_main.platforms.client.main",
    ],
    # 추가로 전체 디렉토리 단위 포함 (프로젝트 루트 기준 상대경로)
    "data_dirs": [
        "kait_studio/dist",
    ],
    # 패키지 루트(kait_os_main) 내부에서 확장자 기반 데이터 스캔
    "data_extensions": [
        ".json",
        ".yaml",
        ".yml",
        ".ini",
        ".sql",
        ".txt",
        ".md",
        ".j2",
        ".mako",
        ".html",
        ".css",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".png",
        ".webp",
        ".jpg",
        ".jpeg",
        ".svg",
        ".gif",
        ".ico",
    ],
    # PyInstaller 보완용 (spec에서 사용)
    "extra_hiddenimports": [
        "aiosqlite",
        "sqlalchemy.dialects.sqlite.aiosqlite",
        "passlib.handlers.bcrypt",
        "tiktoken_ext.openai_public",
    ],
    "extra_submodule_packages": [
        "aiosqlite",
        "sqlalchemy",
        "openai",
        "anthropic",
        "groq",
        "chromadb",
        "websockets",
        "wsproto",
        "tiktoken",
        "browser_use",
    ],
    "collect_all_packages": [
        "aiosqlite",
        "sqlalchemy",
        "browser_use",
    ],
    "pyinstaller_excludes": [
        "kait_sdk",
    ],
}


@dataclass
class BuildProfileResult:
    module_imports: list[str]
    hiddenimports: list[str]
    datas: list[tuple[str, str]]
    binaries: list[tuple[str, str]]
    warnings: list[str]
    config: dict[str, Any]

    def to_payload(self) -> dict[str, Any]:
        return {
            "profile_name": self.config.get("profile_name"),
            "mode": self.config.get("mode"),
            "module_imports": self.module_imports,
            "hiddenimports": self.hiddenimports,
            "datas": self.datas,
            "binaries": self.binaries,
            "warnings": self.warnings,
        }


# Source-compatible runtime stores are not product resources. This boundary is
# mandatory even when a profile or .gitignore force-includes a parent directory.
_RUNTIME_INPUT_ROOTS = frozenset({
    "assets", "files", "storage", "user_data", "mcp_state", "recordings",
    "terminal", "plugins", "logs", "cache", ".kait-runtime", ".git", ".venv", "venv",
})


_NON_PRODUCT_PARTS = frozenset({
    "test", "tests", "docs", "qa", "fixtures", "fixture", "evals", "examples", "scratch", "tmp", "temp", "workbench",
})


class BuildFilter:
    def __init__(
        self,
        root: Path,
        *,
        use_gitignore: bool,
        exclude_dirs: Iterable[str],
        exclude_globs: Iterable[str],
        force_include_globs: Iterable[str],
    ) -> None:
        self.root = root
        self.exclude_dirs = {d for d in exclude_dirs if d}
        self.exclude_globs = {g for g in exclude_globs if g}
        self.force_include_globs = {g for g in force_include_globs if g}
        self.gitignore_patterns, self.gitignore_allow = self._load_gitignore() if use_gitignore else (set(), set())

    def _load_gitignore(self) -> tuple[set[str], set[str]]:
        gitignore_path = self.root / ".gitignore"
        patterns: set[str] = set()
        allow: set[str] = set()
        if not gitignore_path.exists():
            return patterns, allow
        try:
            for line in gitignore_path.read_text(encoding="utf-8").splitlines():
                raw = line.strip()
                if not raw or raw.startswith("#"):
                    continue
                if raw.startswith("!"):
                    allow.add(raw[1:])
                else:
                    patterns.add(raw)
        except Exception:
            return patterns, allow
        return patterns, allow

    def _matches(self, rel: str, name: str, patterns: Iterable[str]) -> bool:
        for pattern in patterns:
            if not pattern:
                continue
            cleaned = pattern.rstrip("/")
            if fnmatch.fnmatch(rel, cleaned) or fnmatch.fnmatch(name, cleaned):
                return True
            # 단순 단어 패턴은 디렉토리/파일명과 정확히 일치할 때 제외
            if not any(ch in cleaned for ch in "*?[]") and cleaned == name:
                return True
        return False

    def _has_force_included_descendant(self, rel: str) -> bool:
        """
        Return True when a force-include glob targets a descendant of `rel`.

        This prevents os.walk directory pruning from dropping subtrees that
        are force-included only via deeper paths (e.g. core/storage/providers/**).
        """
        rel_prefix = rel.rstrip("/") + "/"
        for pattern in self.force_include_globs:
            normalized = pattern.strip().lstrip("./").replace("\\", "/")
            if normalized.startswith(rel_prefix):
                return True
        return False

    def is_forbidden_input(self, path: Path) -> bool:
        try:
            parts = path.relative_to(self.root).parts
        except ValueError:
            return True
        lowered = tuple(part.lower() for part in parts)
        store_parts = lowered[1:] if lowered[:1] == ("kait_os_main",) else lowered
        if store_parts and store_parts[0] in _RUNTIME_INPUT_ROOTS:
            return True
        # The WPF launcher ships separately. Never collect its art or authoring
        # notes a second time in the engine, even under a force-included tree.
        if store_parts[:3] == ("platforms", "launcher", "native_windows"):
            return True
        if any(part in {"..", ".git", ".kait-runtime", "adult", "nsfw", "user_data", "mcp_state"}
               or part == ".env" or part.startswith(".env.") for part in lowered):
            return True
        return path.name.lower() == "client_profile.resolved.json" or path.suffix.lower() in {
            ".key", ".pfx", ".p12", ".db", ".sqlite", ".sqlite3", ".log", ".tmp", ".bak", ".swp",
        }

    def should_ignore(self, path: Path) -> bool:
        if self.is_forbidden_input(path):
            return True
        try:
            relative = path.relative_to(self.root)
            # Skill scripts are file resources, not importable application modules.
            # Only the explicit runtime inventory below may add a system skill.
            parts = tuple(part.casefold() for part in relative.parts)
            if parts[:1] == ("kait_os_main",) and (
                parts[1:2] == ("skills",) or _NON_PRODUCT_PARTS.intersection(parts[1:])
            ):
                return True
            rel = relative.as_posix()
        except ValueError:
            return True
        name = path.name

        if self._matches(rel, name, self.force_include_globs):
            return False
        if self._matches(rel, name, self.gitignore_allow):
            return False

        if any(part in self.exclude_dirs for part in path.parts):
            return True
        if self._matches(rel, name, self.exclude_globs):
            return True
        if self._matches(rel, name, self.gitignore_patterns):
            if path.is_dir() and self._has_force_included_descendant(rel):
                return False
            return True
        return False


def _merge_dict(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge_dict(result[key], value)
        else:
            result[key] = value
    return result


def load_profile_config(config_path: Path | None) -> dict[str, Any]:
    config = dict(DEFAULT_PROFILE)
    if config_path and config_path.exists():
        try:
            override = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(override, dict):
                config = _merge_dict(config, override)
        except Exception:
            pass
    return config


def _iter_files(root: Path, build_filter: BuildFilter) -> Iterable[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dir_path = Path(dirpath)
        pruned = []
        for dirname in dirnames:
            candidate = dir_path / dirname
            if build_filter.should_ignore(candidate):
                continue
            pruned.append(dirname)
        dirnames[:] = pruned
        for filename in filenames:
            path = dir_path / filename
            if build_filter.should_ignore(path):
                continue
            yield path


def _module_from_path(path: Path, package_root: Path) -> str | None:
    try:
        rel = path.relative_to(package_root)
    except ValueError:
        return None
    module = "kait_os_main." + rel.with_suffix("").as_posix().replace("/", ".")
    return module


def _resolve_entry_point(entry_point: str, manifest_path: Path, package_root: Path) -> tuple[str | None, str | None]:
    if not entry_point:
        return None, "empty entry_point"

    ep = entry_point.strip()
    if not ep:
        return None, "blank entry_point"

    # Module path form (e.g. kait_os_main.services.connector_handlers.rest_handler)
    if "/" not in ep and "\\" not in ep and ep.endswith(".py") is False and "." in ep:
        return ep, None

    # File path form (relative to manifest dir)
    candidate = Path(ep)
    if candidate.suffix == "":
        candidate = candidate.with_suffix(".py")
    module_path = (manifest_path.parent / candidate).resolve()
    if not module_path.exists():
        return None, f"entry_point not found: {ep}"

    module = _module_from_path(module_path, package_root)
    if not module:
        return None, f"entry_point outside package: {module_path}"
    return module, None


def _extract_entry_points(manifest_data: dict[str, Any]) -> list[str]:
    entries: list[str] = []
    ep = manifest_data.get("entry_point")
    if isinstance(ep, str):
        entries.append(ep)
    elif isinstance(ep, list):
        entries.extend([e for e in ep if isinstance(e, str)])

    additional = manifest_data.get("additional_handlers")
    if isinstance(additional, list):
        for item in additional:
            if isinstance(item, dict):
                extra_ep = item.get("entry_point") or item.get("entrypoint")
                if isinstance(extra_ep, str):
                    entries.append(extra_ep)

    extra_list = manifest_data.get("entry_points") or manifest_data.get("entrypoints")
    if isinstance(extra_list, list):
        entries.extend([e for e in extra_list if isinstance(e, str)])

    return entries


def _collect_runtime_port_modules(
    package_root: Path, build_filter: BuildFilter
) -> tuple[set[str], list[str], list[Path]]:
    """Collect the named JSON registry and its lazy ImportSymbolProvider targets.

    Scope deliberately matches RuntimePortRegistry, not arbitrary product JSON.
    Both provider and target must be admitted first-party source; importing the
    provider alone does not make importlib's manifest target visible to Nuitka.
    """
    modules: set[str] = set()
    warnings: list[str] = []
    paths: list[Path] = []
    root = package_root / "core/runtime/ports/manifests"
    for path in sorted(root.glob("*.json")):
        if build_filter.should_ignore(path):
            continue
        paths.append(path)
        try:
            if path.is_symlink() or not path.resolve().is_relative_to(package_root.resolve()):
                raise ValueError("runtime-port manifest escaped admitted package")
            data = json.loads(path.read_text(encoding="utf-8"))
            required = ("type_name", "entry_point", "class_name", "target_module", "target_symbol")
            if not isinstance(data, dict) or any(
                not isinstance(data.get(key), str) or not data[key].strip() for key in required
            ):
                raise ValueError("runtime-port manifest requires non-empty " + ", ".join(required))
            provider, error = _resolve_entry_point(data["entry_point"], path, package_root)
            if error:
                raise ValueError(error)
            for module in (provider, data["target_module"]):
                if (not module or not module.startswith("kait_os_main.")
                        or not all(part.isidentifier() for part in module.split("."))):
                    raise ValueError(f"invalid first-party runtime-port module: {module!r}")
                relative = Path(*module.split(".")[1:])
                candidate = package_root / relative.with_suffix(".py")
                if not candidate.is_file():
                    candidate = package_root / relative / "__init__.py"
                resolved = candidate.resolve()
                if (not candidate.is_file() or candidate.is_symlink()
                        or not resolved.is_relative_to(package_root.resolve())
                        or build_filter.should_ignore(candidate) or build_filter.should_ignore(resolved)):
                    raise ValueError(f"runtime-port module missing or excluded: {module}")
                modules.add(module)
        except (OSError, ValueError) as exc:
            warnings.append(f"{path}: {exc}")
    return modules, warnings, paths


def _collect_manifest_modules(
    package_root: Path, build_filter: BuildFilter
) -> tuple[set[str], list[str], list[Path]]:
    modules, warnings, manifest_paths = _collect_runtime_port_modules(package_root, build_filter)

    for path in package_root.rglob("manifest.json"):
        if build_filter.should_ignore(path):
            continue
        manifest_paths.append(path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            warnings.append(f"manifest parse failed: {path} ({exc})")
            continue
        if not isinstance(data, dict):
            continue
        for entry in _extract_entry_points(data):
            module, warn = _resolve_entry_point(entry, path, package_root)
            if module:
                modules.add(module)
            elif warn:
                warnings.append(f"{path}: {warn}")

    return modules, warnings, manifest_paths


def _collect_router_spec_modules() -> tuple[set[str], list[str]]:
    modules: set[str] = set()
    warnings: list[str] = []

    try:
        from kait_os_main.startup.router_specs import ROUTER_SPECS
    except Exception as exc:
        warnings.append(f"router specs import failed: {type(exc).__name__}: {exc}")
        return modules, warnings

    for spec in ROUTER_SPECS:
        module_path = str(getattr(spec, "module_path", "") or "").strip()
        if module_path:
            modules.add(module_path)

    return modules, warnings


def _collect_optional_router_modules(package_root: Path) -> set[str]:
    app_path = package_root / "app.py"
    if not app_path.exists():
        return set()
    try:
        text = app_path.read_text(encoding="utf-8")
    except Exception:
        return set()

    import re

    pattern = re.compile(r"_register_optional_router\s*\(\s*app\s*,\s*['\"]([^'\"]+)['\"]", re.S)
    return {m for m in pattern.findall(text) if m}


def _package_module_from_init_path(init_path: Path, package_root: Path) -> str | None:
    try:
        rel_dir = init_path.parent.relative_to(package_root)
    except ValueError:
        return None
    if rel_dir == Path("."):
        return "kait_os_main"
    return "kait_os_main." + rel_dir.as_posix().replace("/", ".")


def _extract_lazy_export_module_refs(init_path: Path) -> list[str]:
    try:
        tree = ast.parse(init_path.read_text(encoding="utf-8"))
    except Exception:
        return []

    refs: list[str] = []
    for node in ast.walk(tree):
        value = None
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "_EXPORT_MAP":
                    value = node.value
                    break
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == "_EXPORT_MAP":
                value = node.value

        if not isinstance(value, ast.Dict):
            continue

        for dict_value in value.values:
            if not isinstance(dict_value, (ast.Tuple, ast.List)) or not dict_value.elts:
                continue
            first = dict_value.elts[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str) and first.value.strip():
                refs.append(first.value.strip())
        break

    return refs


def _expand_module_chain(module_name: str, *, stop_prefix: str) -> set[str]:
    expanded: set[str] = set()
    current = module_name.strip()
    boundary = stop_prefix.strip()
    while current and current.startswith(boundary + "."):
        expanded.add(current)
        if "." not in current:
            break
        current = current.rsplit(".", 1)[0]
    return expanded


def _collect_lazy_export_modules(package_root: Path, build_filter: BuildFilter) -> tuple[set[str], list[str]]:
    modules: set[str] = set()
    warnings: list[str] = []

    for path in _iter_files(package_root, build_filter):
        if path.name != "__init__.py":
            continue

        package_module = _package_module_from_init_path(path, package_root)
        if not package_module:
            continue

        for module_ref in _extract_lazy_export_module_refs(path):
            try:
                if module_ref.startswith("."):
                    resolved = importlib.util.resolve_name(module_ref, package_module)
                else:
                    resolved = f"{package_module}.{module_ref}"
            except Exception as exc:
                warnings.append(f"lazy export resolution failed: {path} ({module_ref}: {exc})")
                continue

            modules.update(_expand_module_chain(resolved, stop_prefix=package_module))

    return modules, warnings


def _collect_all_python_modules(package_root: Path, build_filter: BuildFilter) -> set[str]:
    modules: set[str] = set()
    for path in _iter_files(package_root, build_filter):
        if path.suffix != ".py":
            continue
        module = _module_from_path(path, package_root)
        if module:
            modules.add(module)
    return modules


# Dynamic registrations are selected by their runtime loaders, not by suffix
# alone. Other first-party data has an exact, content-bound inventory.
_CLIENT_JSON = frozenset({
    "ai_management_schemas.json", "config/managed_custom_guard_policies.json",
    "connectors/generated/catalog_snapshot.json", "connectors/manifest.schema.json",
    "core/ai_package/finding_codes.json", "core/plugins/kait_plugin_manifest.schema.json",
    "core/llm_direct/providers/antigravity/supported_models.json",
    "core/llm_direct/providers/profiles/openrouter/chain_pin.json",
    "core/viewport/slots/simulator/map_manifest.json",
    "services/computer_use/js_runtime/package.json", "services/computer_use/js_runtime/package-lock.json",
})


def _runtime_json(rel: Path) -> bool:
    if rel.suffix != ".json" or any(part.startswith(".") or part.casefold() in _NON_PRODUCT_PARTS
                                    for part in rel.parts):
        return False
    if any(token in {"tmp", "temp", "bak", "old", "swp", "test", "qa", "scratch", "draft"}
           for token in rel.stem.casefold().split(".")):
        return False
    parts = rel.parts
    if parts[:2] == ("utcp", "categories"):
        # Matches tool_registry_loader._load_category_manuals, including case variants.
        return len(parts) >= 4 and parts[2].casefold() != "test"
    if rel.name == "manifest.json" and parts[0] in {"core", "connectors", "domains", "services", "tools"}:
        return True
    return (rel.as_posix() in _CLIENT_JSON or rel.match("contracts/*_surface.json") and len(parts) == 2
            or parts[:2] == ("template_catalog", "system")
            or parts[:2] == ("connectors", "external") and rel.name == "template.json"
            or parts[0] == "domains" and len(parts) == 4 and parts[2] in {"capabilities", "workflows"}
            or parts[:-1] in {("core", "runtime", "ports", "manifests"), ("core", "ui", "components"),
                              ("core", "common", "segment_registry", "styles"),
                              ("core", "common", "segment_registry", "types")})


def _validate_package_file(source: Path) -> None:
    info = source.lstat()
    if (not stat.S_ISREG(info.st_mode) or source.resolve() != source.absolute()
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Invalid or linked client package resource")


def _collect_data_files(
    project_root: Path,
    package_root: Path,
    build_filter: BuildFilter,
    data_extensions: Iterable[str],
    extra_dirs: Iterable[str],
) -> list[tuple[str, str]]:
    data_items: dict[tuple[str, str], tuple[str, str]] = {}
    ext_set = {e.lower() for e in data_extensions if e}

    # 1) Registry-backed data only. Never expand markdown, media or arbitrary
    # build inputs from the development checkout via an extension wildcard.
    for path in _iter_files(package_root, build_filter):
        if path.suffix.lower() not in ext_set or not _runtime_json(path.relative_to(package_root)):
            continue
        _validate_package_file(path)
        rel = path.relative_to(project_root)
        dest = rel.parent.as_posix()
        key = (str(path), dest)
        data_items[key] = key

    # 2) 추가 디렉토리 포함
    for rel_dir in extra_dirs:
        if not rel_dir:
            continue
        candidate = project_root / rel_dir
        src = candidate.resolve()
        if (Path(rel_dir).is_absolute() or ".." in Path(rel_dir).parts
                or src != candidate.absolute() or not src.is_relative_to(project_root.resolve())
                or src.is_relative_to(package_root.resolve()) or package_root.resolve().is_relative_to(src)
                or build_filter.is_forbidden_input(candidate)):
            raise ValueError(f"Forbidden data directory: {rel_dir}")
        if not src.exists():
            continue
        if not src.is_dir():
            raise ValueError(f"Expected data directory: {rel_dir}")
        # A directory mapping recursively includes every child in both packagers.
        # Reject, rather than silently widen an otherwise exact file selection.
        for child in src.rglob("*"):
            if child.resolve() != child.absolute() or child.is_symlink() or build_filter.should_ignore(child):
                raise ValueError(f"Unadmitted input in data directory {rel_dir}: {child.relative_to(src)}")
        dest = Path(rel_dir).as_posix()
        key = (str(src), dest)
        data_items[key] = key

    return list(data_items.values())


def build_profile(
    *,
    project_root: Path | None = None,
    config_path: Path | None = None,
    mode_override: str | None = None,
) -> BuildProfileResult:
    here = Path(__file__).resolve()
    package_root = here.parents[2]
    root = project_root or package_root.parent

    config = load_profile_config(config_path)
    if mode_override:
        config["mode"] = mode_override

    build_filter = BuildFilter(
        root,
        use_gitignore=bool(config.get("use_gitignore")),
        exclude_dirs=config.get("exclude_dirs", []),
        exclude_globs=config.get("exclude_globs", []),
        force_include_globs=config.get("force_include_globs", []),
    )

    manifest_modules, warnings, _manifest_paths = _collect_manifest_modules(package_root, build_filter)
    router_spec_modules, router_spec_warnings = _collect_router_spec_modules()
    lazy_export_modules, lazy_export_warnings = _collect_lazy_export_modules(package_root, build_filter)
    optional_router_modules = _collect_optional_router_modules(package_root)

    warnings.extend(router_spec_warnings)
    warnings.extend(lazy_export_warnings)

    modules = set(manifest_modules)
    modules.update(router_spec_modules)
    modules.update(lazy_export_modules)
    modules.update(optional_router_modules)
    for extra in config.get("extra_module_imports", []):
        if isinstance(extra, str) and extra:
            modules.add(extra)

    if config.get("mode") == "full":
        modules.update(_collect_all_python_modules(package_root, build_filter))

    module_imports = sorted(modules)

    datas = _collect_data_files(
        root,
        package_root,
        build_filter,
        config.get("data_extensions", []),
        config.get("data_dirs", []),
    )
    if config.get("profile_name") == "client_local":
        for name in _read_asset_pins(CLIENT_PINS):
            source = package_root / name
            if build_filter.is_forbidden_input(source) or not source.is_file():
                raise ValueError(f"Forbidden or missing pinned client resource: {name}")
            _validate_package_file(source)
            datas.append((str(source), source.parent.relative_to(root).as_posix()))

    return BuildProfileResult(
        module_imports=module_imports,
        hiddenimports=module_imports.copy(),
        datas=datas,
        binaries=[],
        warnings=sorted(set(warnings)),
        config=config,
    )


CLIENT_PINS = Path(__file__).with_name("client_runtime.sha256")
STUDIO_PINS = Path(__file__).with_name("studio_assets.sha256")
_STUDIO_PAGES = {"index.html", "mobile-public.html", "motion-avatar-overlay.html"}
# Internal compiler output only. This is not permission to release JS, inline
# resources or dependencies. The final product still needs its own byte review.
_STUDIO_BUNDLE = re.compile(
    r"assets/[a-zA-Z0-9_@.()+-]+-[a-zA-Z0-9_-]{8}\."
    r"(?:js|css|json|txt|ttf|woff2?|wasm|html|tmLanguage|code-snippets)"
)


def _read_asset_pins(inventory: Path) -> dict[str, str]:
    _validate_package_file(inventory)
    pins: dict[str, str] = {}
    seen: set[str] = set()
    for line in inventory.read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition("  ")
        if (not re.fullmatch(r"[a-f0-9]{64}", digest) or name.casefold() in seen
                or not re.fullmatch(r"[a-zA-Z0-9_.@+-]+(?:/[a-zA-Z0-9_.@+-]+)*", name)
                or any(part.endswith(".") for part in name.split("/"))):
            raise ValueError("Invalid asset inventory")
        pins[name] = digest
        seen.add(name.casefold())
    if not pins:
        raise ValueError("Empty asset inventory")
    return pins


def _studio_asset_pins() -> dict[str, str]:
    pins = _read_asset_pins(STUDIO_PINS)
    if any(name.casefold().startswith(("img/", "assets/landing/")) or name.casefold() == "hover-compare.html"
           for name in pins):
        raise ValueError("Invalid Studio asset inventory")
    return pins


def _stage_studio(source: Path, destination: Path) -> None:
    pins = _studio_asset_pins()
    pages = _STUDIO_PAGES.copy()
    if not source.is_dir() or source.is_symlink() or source.resolve() != source.absolute():
        raise ValueError("Invalid Studio input directory")
    if destination.resolve().is_relative_to(source.resolve()):
        raise ValueError("Studio stage must be separate")
    destination.mkdir(parents=True, exist_ok=False)
    pending = [source]
    while pending:
        for entry in pending.pop().iterdir():
            info = entry.lstat()
            if entry.is_symlink() or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("Linked Studio asset")
            if stat.S_ISDIR(info.st_mode):
                pending.append(entry)
                continue
            rel = entry.relative_to(source)
            name = rel.as_posix()
            expected = pins.pop(name, None)
            if expected is None and name not in pages:
                if not _STUDIO_BUNDLE.fullmatch(name):
                    continue
                # A loose public file cannot impersonate a compiler output.
                if (source.parent / "public" / rel).exists():
                    raise ValueError("Unpinned public file in Studio bundle namespace")
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 256 * 1024**2:
                raise ValueError("Invalid Studio file")
            pages.discard(name)
            target = destination / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with entry.open("rb") as original, target.open("xb") as out:
                shutil.copyfileobj(original, out, 1024**2)
            if expected is None:
                continue
            if rel.suffix in {".png", ".jpg", ".jpeg", ".webp", ".ico", ".onnx", ".wasm"}:
                with target.open("rb") as stream:
                    actual = hashlib.file_digest(stream, "sha256").hexdigest()
            else:
                # Only canonicalize text in the temporary stage, not the live tree.
                raw = target.read_bytes()
                if b"\r\n" in raw:
                    target.write_bytes(raw.replace(b"\r\n", b"\n"))
                actual = hashlib.sha256(target.read_bytes()).hexdigest()
            if actual != expected:
                raise ValueError(f"Studio asset digest mismatch: {name}")
    if pins or pages:
        raise ValueError(f"Studio assets missing: {len(pins) + len(pages)}")


_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
_ASSET_ID = re.compile(r"(/api/v1/(?:image|audio|video)-search/assets/|/files/attachments/|assets://attachments/)"
                       r"[a-f0-9-]{24,}", re.I)
_PRIVATE_DRIVE = re.compile(r"(?<![a-z])[a-z]:[\\/]+(?:users|kait_version|onedrive)[\\/]", re.I)


def _client_json_bytes(rel: Path, data: bytes) -> bytes:
    """Only project sample values, never rewrite a tool schema, endpoint or provider ID."""
    def unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError(f"Duplicate JSON field in client resource: {rel}")
        return result

    doc = json.loads(data, object_pairs_hook=unique_fields)
    manual = rel.parts[:2] == ("utcp", "categories")
    if manual and (not isinstance(doc, dict) or not isinstance(doc.get("name"), str) or not doc["name"].strip()
                   or (rel.name != "category.json" and not all(isinstance(doc.get(key), dict)
                                                               for key in ("tool_provider", "inputs")))):
        raise ValueError(f"Invalid client tool manual: {rel}")
    changed = False

    def visit(value: Any, path: tuple[str, ...]) -> Any:
        nonlocal changed
        if isinstance(value, dict):
            return {key: visit(item, (*path, key)) for key, item in value.items()}
        if isinstance(value, list):
            return [visit(item, (*path, "*")) for item in value]
        if not isinstance(value, str):
            return value
        example = path[1:] if path[:1] == ("metadata",) else path
        projected = value
        if example[:3] == ("examples", "*", "input"):
            if path[-1] == "processor_id" and _UUID.fullmatch(value):
                projected = "00000000-0000-0000-0000-000000000000"
            elif path[-1] == "profile_image_url" and _ASSET_ID.fullmatch(value):
                projected = _ASSET_ID.sub(r"\g<1>example-image", value)
            elif example[3:] == ("targets", "*", "source") and _PRIVATE_DRIVE.match(value):
                projected = "C:/Example/image.png"
        elif path == ("inputs", "properties", "filename", "description") and doc["name"] == "qwen_image_edit":
            projected = _UUID.sub("image", value)
        changed |= projected != value
        return projected

    if manual:
        category = str(doc.get("category") or "")
        if any(part.strip().casefold() in _NON_PRODUCT_PARTS for part in re.split(r"[/\\]", category)):
            raise ValueError(f"Non-product client category: {rel}")
        doc = visit(doc, ())
    # JSON escapes must not hide an unprojected private reference. Provider
    # client IDs and URL syntax outside examples remain part of the protocol.
    decoded = json.dumps(doc, ensure_ascii=False, indent=2 if changed else None)
    if _PRIVATE_DRIVE.search(decoded) or _ASSET_ID.search(decoded):
        raise ValueError(f"Unexpected private client reference: {rel}")
    return decoded.encode("utf-8") if changed else data


# Pin the *projected* registry, never the developer's example values. A new
# plausible-looking manual or changes within an existing file need review too.
_CLIENT_REGISTRY_SHA256 = "24d5e196b05b464fa5558932123cd27fdae2fb466c945147d893b3cdcd74b067"


def _stage_client(files: dict[str, Path], scratch: Path, *, complete: bool) -> list[tuple[str, str]]:
    pins = _read_asset_pins(CLIENT_PINS)
    if complete and not pins.keys() <= files.keys():
        raise ValueError("Pinned client resources missing")
    # A single closed data tree avoids hundreds of Windows compiler arguments.
    # Pass Python scripts as explicit files, not discoverable application modules.
    root = scratch / "client"
    root.mkdir(parents=True, exist_ok=False)
    result = [(str(root), "kait_os_main")]
    registry = hashlib.sha256()
    for name, source in sorted(files.items()):
        rel = Path(name)
        _validate_package_file(source)
        raw = source.read_bytes()
        if rel.suffix not in {".png", ".webp", ".jpg", ".jpeg", ".ico", ".gif"}:
            raw = raw.replace(b"\r\n", b"\n")
        if name in pins:
            if hashlib.sha256(raw).hexdigest() != pins[name]:
                raise ValueError(f"Client asset digest mismatch: {name}")
        elif _runtime_json(rel):
            raw = _client_json_bytes(rel, raw)
            registry.update(f"{hashlib.sha256(raw).hexdigest()}  {name}\n".encode("utf-8"))
        else:
            raise ValueError(f"Unadmitted client resource: {name}")
        if rel.suffix == ".py":
            target = scratch / "py" / str(len(result)) / rel.name
            result.append((str(target), (Path("kait_os_main") / rel.parent).as_posix()))
        else:
            target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(raw)
    if complete and registry.hexdigest() != _CLIENT_REGISTRY_SHA256:
        raise ValueError(f"Client registry digest mismatch; review projected files: {registry.hexdigest()}")
    return result


def packaging_data(datas: list[tuple[str, str]], scratch: Path, *, require_studio: bool = False) -> list[tuple[str, str]]:
    """Bind both packagers to private copies of the admitted product resources."""
    result = []
    client: dict[str, Path] = {}
    seen: set[str] = set()
    found = False
    for src, dest in datas:
        folder = Path(dest)
        if (not folder.parts or folder.is_absolute() or folder.drive or ".." in folder.parts
                or dest != folder.as_posix() or "\\" in dest or any(p.endswith((".", " ")) or ":" in p for p in folder.parts)):
            raise ValueError("Invalid client data destination")
        if folder.parts and folder.parts[0].casefold() == "kait_os_main":
            source = Path(src)
            name = folder.relative_to("kait_os_main").joinpath(source.name).as_posix()
            if (folder.parts[0] != "kait_os_main" or name.casefold() in seen
                    or any(p.endswith((".", " ")) or ":" in p for p in Path(name).parts)):
                raise ValueError("Ambiguous client data mapping")
            seen.add(name.casefold())
            client[name] = source
            continue
        if folder.parts[0].casefold() == "kait_studio":
            if found or dest != "kait_studio/dist":
                raise ValueError("Ambiguous Studio mapping")
            found = True
            stage = scratch / "studio"
            _stage_studio(Path(src), stage)
            src = str(stage)
        result.append((src, dest))
    if require_studio and not found:
        raise ValueError("Studio mapping missing")
    if client or require_studio:
        result.extend(_stage_client(client, scratch, complete=found or require_studio))
    if require_studio:
        from kait_os_main.platforms.client.tokenizer_assets import stage_tokenizer_assets

        stage_tokenizer_assets(scratch / 'client/platforms/client/tokenizer')
    return result


def write_resolved_profile(result: BuildProfileResult, output_path: Path) -> None:
    """Write the frozen runtime contract only. Never serialize build-host paths."""
    modules = result.module_imports
    # importlib also loads revision names starting with digits and module paths
    # with hyphens. Validate the dotted path, not Python's import-statement grammar.
    if not modules or any(not isinstance(name, str) or not re.fullmatch(r"[\w-]+(?:\.[\w-]+)*", name)
                          for name in modules):
        raise ValueError("Invalid or empty runtime module list")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps({"module_imports": modules}, ensure_ascii=False, indent=2), encoding="utf-8")


def _print_summary(result: BuildProfileResult) -> None:
    print("[Client Build Profile]")
    print(f"- profile: {result.config.get('profile_name')} ({result.config.get('mode')})")
    print(f"- module_imports: {len(result.module_imports)}")
    print(f"- datas: {len(result.datas)}")
    print(f"- warnings: {len(result.warnings)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="KAIT Client Build Profile Generator")
    parser.add_argument("--config", default=None, help="Profile config path (json)")
    parser.add_argument("--mode", choices=["balanced", "full"], default=None)
    parser.add_argument("--emit", default=None, help="Write private build diagnostics (includes local file paths)")
    parser.add_argument("--list-modules", action="store_true")
    parser.add_argument("--list-data", action="store_true")
    args = parser.parse_args()

    config_path = Path(args.config).resolve() if args.config else None
    result = build_profile(config_path=config_path, mode_override=args.mode)

    if args.emit:
        output_path = Path(args.emit).resolve()
        if output_path.name.lower() == "client_profile.resolved.json":
            raise ValueError("Reserved runtime profile filename; use a separate diagnostic path")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(result.to_payload(), ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"private build diagnostics written: {output_path}")

    _print_summary(result)

    if args.list_modules:
        for item in result.module_imports:
            print(item)
    if args.list_data:
        for src, dest in result.datas:
            print(f"{src} -> {dest}")


if __name__ == "__main__":
    main()

"""
Runtime plugin loader for `kait.plugin.json`.

Goals:
- Discover external plugin roots by `kait.plugin.json`
- Validate manifest contracts before runtime registration
- Inject plugin paths into each registry via `add_plugin_path()`
"""

from __future__ import annotations

import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from kait_os_main.core.plugins.contracts import (
    PluginContractIssue,
    discover_plugin_roots,
    resolve_registry_plugin_paths,
    validate_plugin_manifest,
)
from kait_os_main.core.common.env_flags import is_truthy_env_value
from kait_os_main.core.runtime.service_ports import get_connector_registry
from kait_os_main.core.system.path_provider import get_app_data_root, get_package_root, is_packaged_runtime


ENV_RUNTIME_PLUGIN_ROOTS = "KAIT_PLUGIN_ROOTS"
ENV_RUNTIME_STRICT = "KAIT_PLUGIN_RUNTIME_STRICT"


@dataclass
class RuntimeInjection:
    registry_name: str
    requested_path: str
    injected_path: str
    added: bool


@dataclass
class RuntimePluginEntry:
    plugin_root: str
    plugin_id: str | None
    loaded: bool
    error_count: int
    warning_count: int
    issues: list[dict[str, Any]]
    injections: list[RuntimeInjection]


@dataclass
class RuntimePluginReport:
    status: str
    strict: bool
    searched_roots: list[str]
    discovered_plugin_roots: list[str]
    plugin_count: int
    loaded_plugin_count: int
    skipped_plugin_count: int
    injected_path_count: int
    error_count: int
    warning_count: int
    plugins: list[RuntimePluginEntry]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


RegistryResolver = Callable[[], Any]


def get_runtime_plugin_search_roots(roots: Iterable[Path | str] | None = None) -> list[Path]:
    """Resolve search roots for runtime plugin discovery."""
    if roots is not None:
        candidates = list(roots)
    else:
        raw = os.getenv(ENV_RUNTIME_PLUGIN_ROOTS, "")
        if raw.strip():
            candidates = [item.strip() for item in raw.split(",") if item.strip()]
        else:
            candidates = _default_runtime_roots()

    return _normalize_search_roots(candidates)


def load_runtime_plugins(
    *,
    roots: Iterable[Path | str] | None = None,
    strict: bool | None = None,
    registry_resolvers: Mapping[str, RegistryResolver] | None = None,
    discovered_roots: Iterable[Path | str] | None = None,
    changed_paths: Iterable[Path | str] | None = None,
) -> RuntimePluginReport:
    """
    Discover, validate, and inject runtime plugins.

    strict=True means warnings are treated as failures in final report status.
    Missing resolvers remain warnings, but their entries are not fully loaded.
    Resolver/injection exceptions are errors regardless of strict mode.
    A successful call returning added=False is an accepted no-op, not a failure.
    """
    strict_mode = strict if strict is not None else is_truthy_env_value(
        os.getenv(ENV_RUNTIME_STRICT), default="false"
    )
    search_roots = get_runtime_plugin_search_roots(roots)
    resolved_discovered_roots = (
        [Path(root).expanduser().resolve() for root in discovered_roots]
        if discovered_roots is not None
        else list(discover_plugin_roots(search_roots))
    )
    resolvers = dict(registry_resolvers or _default_registry_resolvers())
    normalized_changed_paths = tuple(changed_paths or ())

    entries: list[RuntimePluginEntry] = []
    total_errors = 0
    total_warnings = 0
    loaded_plugin_count = 0
    injected_path_count = 0

    for plugin_root in resolved_discovered_roots:
        manifest, issues = validate_plugin_manifest(plugin_root)
        plugin_id = manifest.get("id") if isinstance(manifest, dict) else None

        issue_objects = list(issues)
        injections: list[RuntimeInjection] = []

        has_manifest_errors = any(issue.level == "error" for issue in issue_objects)

        if not has_manifest_errors and isinstance(manifest, dict):
            resolved = resolve_registry_plugin_paths(manifest, plugin_root)
            seen_injections: set[tuple[str, Path]] = set()

            for registry_name in sorted(resolved.keys()):
                resolver = resolvers.get(registry_name)
                if resolver is None:
                    issue_objects.append(
                        PluginContractIssue(
                            level="warning",
                            code="registry_resolver_missing",
                            message=f"No runtime resolver for registry '{registry_name}'",
                            plugin_root=str(plugin_root),
                            manifest_path=str(plugin_root / "kait.plugin.json"),
                        )
                    )
                    continue

                try:
                    registry = resolver()
                except Exception as exc:
                    issue_objects.append(
                        PluginContractIssue(
                            level="error",
                            code="registry_resolver_error",
                            message=f"Failed to resolve registry '{registry_name}': {exc}",
                            plugin_root=str(plugin_root),
                            manifest_path=str(plugin_root / "kait.plugin.json"),
                        )
                    )
                    continue

                for requested_path in resolved[registry_name]:
                    injected_path = _normalize_registry_path(
                        registry_name=registry_name,
                        plugin_root=plugin_root,
                        requested_path=requested_path,
                    )
                    dedupe_key = (registry_name, injected_path)
                    if dedupe_key in seen_injections:
                        continue
                    seen_injections.add(dedupe_key)

                    try:
                        added = _inject_registry_path(registry, injected_path)
                        if registry_name in {"ProcessorTypeRegistry", "FilterRegistry"} and not added and normalized_changed_paths:
                            delta = registry.reload_changed_paths(list(normalized_changed_paths))
                            if delta.errors:
                                raise RuntimeError("; ".join(delta.errors))
                        if registry_name == "FilterRegistry":
                            # Discovery records individual manifest rejection rather
                            # than aborting the whole path. Propagate this admission
                            # result so context publication cannot call it success.
                            failed = registry.get_failed_manifests()
                            local_failures = [
                                f"{manifest}: {error}" for manifest, error in failed.items()
                                if Path(manifest).resolve().is_relative_to(injected_path.resolve())
                            ]
                            if local_failures:
                                raise RuntimeError("; ".join(local_failures))
                    except Exception as exc:
                        issue_objects.append(
                            PluginContractIssue(
                                level="error",
                                code="registry_injection_failed",
                                message=(
                                    f"Registry '{registry_name}' failed to add plugin path "
                                    f"'{injected_path}': {exc}"
                                ),
                                plugin_root=str(plugin_root),
                                manifest_path=str(plugin_root / "kait.plugin.json"),
                            )
                        )
                        added = False

                    injections.append(
                        RuntimeInjection(
                            registry_name=registry_name,
                            requested_path=str(requested_path),
                            injected_path=str(injected_path),
                            added=added,
                        )
                    )
                    if added:
                        injected_path_count += 1

        error_count = sum(1 for issue in issue_objects if issue.level == "error")
        warning_count = sum(1 for issue in issue_objects if issue.level == "warning")
        loaded = error_count == 0 and not any(
            issue.code == "registry_resolver_missing" for issue in issue_objects
        )

        if loaded:
            loaded_plugin_count += 1

        total_errors += error_count
        total_warnings += warning_count

        entries.append(
            RuntimePluginEntry(
                plugin_root=str(plugin_root),
                plugin_id=str(plugin_id) if isinstance(plugin_id, str) else None,
                loaded=loaded,
                error_count=error_count,
                warning_count=warning_count,
                issues=[issue.to_dict() for issue in issue_objects],
                injections=injections,
            )
        )

    has_failure = total_errors > 0 or (strict_mode and total_warnings > 0)

    return RuntimePluginReport(
        status="failed" if has_failure else "passed",
        strict=strict_mode,
        searched_roots=[str(path) for path in search_roots],
        discovered_plugin_roots=[str(path) for path in resolved_discovered_roots],
        plugin_count=len(resolved_discovered_roots),
        loaded_plugin_count=loaded_plugin_count,
        skipped_plugin_count=len(resolved_discovered_roots) - loaded_plugin_count,
        injected_path_count=injected_path_count,
        error_count=total_errors,
        warning_count=total_warnings,
        plugins=entries,
    )


def _normalize_search_roots(candidates: Iterable[Path | str]) -> list[Path]:
    package_root = get_package_root()
    project_root = package_root.parent

    normalized: list[Path] = []
    seen: set[Path] = set()

    for raw in candidates:
        path = Path(raw).expanduser() if not isinstance(raw, Path) else raw.expanduser()
        if not path.is_absolute():
            path = (project_root / path).resolve()
        else:
            path = path.resolve()
        if path in seen:
            continue
        seen.add(path)
        normalized.append(path)

    return normalized


def _default_runtime_roots() -> list[Path]:
    from kait_os_main.core.config import config

    package_root = get_package_root()
    project_root = package_root.parent

    roots: list[Path] = [
        project_root / "kait_plugins",
        project_root / "plugins",
        get_app_data_root() / "plugins",
    ]

    if is_packaged_runtime():
        roots.append(Path(sys.executable).resolve().parent / "plugins")

    for plugin_dir in getattr(config, "PROCESSOR_PLUGIN_DIRS", []):
        path = Path(plugin_dir).expanduser()
        if not path.is_absolute():
            path = package_root / path
        roots.append(path)

    custom_filters = str(getattr(config, "CUSTOM_FILTERS_PATHS", "") or "")
    for path_str in custom_filters.split(","):
        path_str = path_str.strip()
        if not path_str:
            continue
        path = Path(path_str).expanduser()
        if not path.is_absolute():
            path = package_root / path
        roots.append(path)

    return roots


def _default_registry_resolvers() -> dict[str, RegistryResolver]:
    return {
        "ProcessorTypeRegistry": _resolve_processor_type_registry,
        "FilterRegistry": _resolve_filter_registry,
        "SegmentRegistry": _resolve_segment_registry,
        "HandlerRegistry": _resolve_handler_registry,
        "NodeTypeRegistry": _resolve_node_registry,
        "EdgeRegistry": _resolve_edge_registry,
        "DirectRegistry": _resolve_direct_registry,
        "InputParserRegistry": _resolve_input_parser_registry,
        "SessionRegistry": _resolve_session_registry,
        "ViewportSlotRegistry": _resolve_viewport_slot_registry,
        "LLMProviderRegistry": _resolve_llm_provider_registry,
        "FormatterRegistry": _resolve_formatter_registry,
        "EmbeddingProviderRegistry": _resolve_embedding_provider_registry,
        "RAGProviderRegistry": _resolve_rag_provider_registry,
        "STTProviderRegistry": _resolve_stt_provider_registry,
        "TTSProviderRegistry": _resolve_tts_provider_registry,
        "RealtimeProviderRegistry": _resolve_realtime_provider_registry,
        "MusicGenerationProviderRegistry": _resolve_music_generation_provider_registry,
        "OCRProviderRegistry": _resolve_ocr_provider_registry,
        "ImageEditingProviderRegistry": _resolve_image_editing_registry,
        "ConnectorRegistry": _resolve_connector_registry,
    }


def _normalize_registry_path(*, registry_name: str, plugin_root: Path, requested_path: Path) -> Path:
    if registry_name == "SegmentRegistry":
        return plugin_root

    if registry_name == "ConnectorRegistry" and requested_path.is_file():
        return requested_path.parent

    return requested_path


def _inject_registry_path(registry: Any, path: Path) -> bool:
    add_path = getattr(registry, "add_plugin_path", None)
    if not callable(add_path):
        raise TypeError("registry has no callable add_plugin_path()")

    try:
        result = add_path(path, discover=True)
    except TypeError:
        result = add_path(path)
        discover = getattr(registry, "discover_plugins", None)
        if callable(discover):
            discover()

    if result is None:
        return True
    return bool(result)


def _resolve_processor_type_registry() -> Any:
    from kait_os_main.core.execution.processor_types.registry import ProcessorTypeRegistry

    return ProcessorTypeRegistry.get_instance()


def _resolve_filter_registry() -> Any:
    from kait_os_main.core.context.filters.registry import FilterRegistry

    return FilterRegistry.get_instance()


def _resolve_segment_registry() -> Any:
    from kait_os_main.core.common.segment_registry import segment_registry

    return segment_registry


def _resolve_handler_registry() -> Any:
    from kait_os_main.tools.handlers.registry import HandlerRegistry

    return HandlerRegistry.get_instance()


def _resolve_node_registry() -> Any:
    from kait_os_main.core.orchestration.graph.nodes.registry import NodeTypeRegistry

    return NodeTypeRegistry.get_initialized_instance()


def _resolve_edge_registry() -> Any:
    from kait_os_main.core.orchestration.graph.edges.registry import EdgeRegistry

    return EdgeRegistry.get_instance()


def _resolve_direct_registry() -> Any:
    from kait_os_main.core.directs.registry import DirectRegistry

    return DirectRegistry.get_instance()


def _resolve_input_parser_registry() -> Any:
    from kait_os_main.core.input.registry import InputParserRegistry

    return InputParserRegistry.get_instance()


def _resolve_session_registry() -> Any:
    from kait_os_main.core.sessions.registry import SessionRegistry

    return SessionRegistry.get_instance()


def _resolve_viewport_slot_registry() -> Any:
    from kait_os_main.core.viewport.registry import ViewportSlotRegistry

    return ViewportSlotRegistry.get_instance()


def _resolve_llm_provider_registry() -> Any:
    from kait_os_main.core.llm_direct.providers.registry import ProviderRegistry

    return ProviderRegistry.get_instance()


def _resolve_formatter_registry() -> Any:
    from kait_os_main.core.llm_direct.formatters.registry import FormatterRegistry

    return FormatterRegistry.get_instance()


def _resolve_embedding_provider_registry() -> Any:
    from kait_os_main.core.embedding_direct.registry import EmbeddingProviderRegistry

    return EmbeddingProviderRegistry.get_instance()


def _resolve_rag_provider_registry() -> Any:
    from kait_os_main.core.rag_direct.registry import RAGProviderRegistry

    return RAGProviderRegistry.get_instance()


def _resolve_stt_provider_registry() -> Any:
    from kait_os_main.core.stt_direct.registry import STTProviderRegistry

    return STTProviderRegistry.get_instance()


def _resolve_tts_provider_registry() -> Any:
    from kait_os_main.core.tts_direct.registry import TTSProviderRegistry

    return TTSProviderRegistry.get_instance()


def _resolve_realtime_provider_registry() -> Any:
    from kait_os_main.core.realtime_direct.registry import RealtimeProviderRegistry

    return RealtimeProviderRegistry.get_instance()


def _resolve_music_generation_provider_registry() -> Any:
    from kait_os_main.core.music_generation_direct.registry import MusicGenerationProviderRegistry

    return MusicGenerationProviderRegistry.get_instance()


def _resolve_ocr_provider_registry() -> Any:
    from kait_os_main.core.ocr_direct.registry import OCRProviderRegistry

    return OCRProviderRegistry.get_instance()


def _resolve_image_editing_registry() -> Any:
    from kait_os_main.core.image_editing_direct.factory import ProviderRegistry

    return ProviderRegistry.get_instance()


def _resolve_connector_registry() -> Any:
    return get_connector_registry().get_instance()

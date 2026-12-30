"""
KAIT plugin manifest contract helpers.

OpenClaw의 plugin manifest 전략(id + config schema + strict validation)을
KAIT 플러그인 생태계에 맞게 적용하기 위한 공통 유틸리티.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError


PLUGIN_MANIFEST_FILENAME = "kait.plugin.json"
PLUGIN_SCHEMA_FILENAME = "kait_plugin_manifest.schema.json"


# extension key -> static contract
EXTENSION_CONTRACTS: dict[str, dict[str, str]] = {
    "processor_types": {"path_kind": "dir", "manifest_glob": "*/manifest.json"},
    "context_filters": {"path_kind": "dir", "manifest_glob": "**/manifest.json"},
    "segment_types": {"path_kind": "dir", "manifest_glob": "*.json"},
    "segment_styles": {"path_kind": "dir", "manifest_glob": "*.json"},
    "tool_handlers": {"path_kind": "dir", "manifest_glob": "**/manifest.json"},
    "node_executors": {"path_kind": "dir", "manifest_glob": "*/manifest.json"},
    "edge_types": {"path_kind": "dir", "manifest_glob": "*/manifest.json"},
    "direct_providers": {"path_kind": "dir", "manifest_glob": "*/manifest.json"},
    "input_parsers": {"path_kind": "dir", "manifest_glob": "**/manifest.json"},
    "session_types": {"path_kind": "dir", "manifest_glob": "*/manifest.json"},
    "viewport_slots": {"path_kind": "dir", "manifest_glob": "*/manifest.json"},
    "llm_providers": {"path_kind": "dir", "manifest_glob": "**/manifest.json"},
    "llm_formatters": {"path_kind": "dir", "manifest_glob": "**/manifest.json"},
    "embedding_providers": {"path_kind": "dir", "manifest_glob": "*/manifest.json"},
    "rag_providers": {"path_kind": "dir", "manifest_glob": "*/manifest.json"},
    "stt_providers": {"path_kind": "dir", "manifest_glob": "*/manifest.json"},
    "tts_providers": {"path_kind": "dir", "manifest_glob": "*/manifest.json"},
    "realtime_providers": {"path_kind": "dir", "manifest_glob": "*/manifest.json"},
    "music_generation_providers": {"path_kind": "dir", "manifest_glob": "*/manifest.json"},
    "ocr_providers": {"path_kind": "dir", "manifest_glob": "*/manifest.json"},
    "image_editing_providers": {"path_kind": "dir", "manifest_glob": "*/manifest.json"},
    "connector_manifests": {"path_kind": "file_or_dir", "manifest_glob": "*.json"},
}


# extension key -> registry logical name (future runtime wiring)
REGISTRY_EXTENSION_MAP: dict[str, str] = {
    "processor_types": "ProcessorTypeRegistry",
    "context_filters": "FilterRegistry",
    "segment_types": "SegmentRegistry",
    "segment_styles": "SegmentRegistry",
    "tool_handlers": "HandlerRegistry",
    "node_executors": "NodeTypeRegistry",
    "edge_types": "EdgeRegistry",
    "direct_providers": "DirectRegistry",
    "input_parsers": "InputParserRegistry",
    "session_types": "SessionRegistry",
    "viewport_slots": "ViewportSlotRegistry",
    "llm_providers": "LLMProviderRegistry",
    "llm_formatters": "FormatterRegistry",
    "embedding_providers": "EmbeddingProviderRegistry",
    "rag_providers": "RAGProviderRegistry",
    "stt_providers": "STTProviderRegistry",
    "tts_providers": "TTSProviderRegistry",
    "realtime_providers": "RealtimeProviderRegistry",
    "music_generation_providers": "MusicGenerationProviderRegistry",
    "ocr_providers": "OCRProviderRegistry",
    "image_editing_providers": "ImageEditingProviderRegistry",
    "connector_manifests": "ConnectorRegistry",
}


@dataclass(frozen=True)
class PluginContractIssue:
    level: str
    code: str
    message: str
    plugin_root: str
    manifest_path: str | None = None
    field: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def get_plugin_schema_path() -> Path:
    """Return canonical schema path for kait.plugin.json."""
    return Path(__file__).with_name(PLUGIN_SCHEMA_FILENAME)


def discover_plugin_roots(search_roots: Iterable[Path | str]) -> list[Path]:
    """
    Discover plugin roots by kait.plugin.json.

    Each returned path is the directory that directly owns kait.plugin.json.
    """
    roots: set[Path] = set()
    for raw_root in search_roots:
        root = Path(raw_root).expanduser().resolve()
        if root.is_file():
            if root.name == PLUGIN_MANIFEST_FILENAME:
                roots.add(root.parent)
            continue
        if not root.exists():
            continue

        direct_manifest = root / PLUGIN_MANIFEST_FILENAME
        if direct_manifest.exists():
            roots.add(root)

        for manifest_path in root.rglob(PLUGIN_MANIFEST_FILENAME):
            roots.add(manifest_path.parent.resolve())

    return sorted(roots, key=lambda path: str(path))


def load_plugin_manifest(plugin_root: Path) -> dict[str, Any]:
    """Load kait.plugin.json from a plugin root."""
    manifest_path = plugin_root / PLUGIN_MANIFEST_FILENAME
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def validate_plugin_manifest(
    plugin_root: Path | str,
    *,
    schema_path: Path | None = None,
) -> tuple[dict[str, Any] | None, list[PluginContractIssue]]:
    """
    Validate a single plugin manifest with schema + path contracts.
    """
    root = Path(plugin_root).expanduser().resolve()
    manifest_path = root / PLUGIN_MANIFEST_FILENAME
    issues: list[PluginContractIssue] = []

    if not manifest_path.exists():
        issues.append(
            PluginContractIssue(
                level="error",
                code="manifest_not_found",
                message=f"Manifest not found: {manifest_path}",
                plugin_root=str(root),
                manifest_path=str(manifest_path),
            )
        )
        return None, issues

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        issues.append(
            PluginContractIssue(
                level="error",
                code="manifest_json_parse_error",
                message=f"Failed to parse JSON: {exc}",
                plugin_root=str(root),
                manifest_path=str(manifest_path),
            )
        )
        return None, issues

    schema_file = (schema_path or get_plugin_schema_path()).expanduser().resolve()
    try:
        schema = json.loads(schema_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        issues.append(
            PluginContractIssue(
                level="error",
                code="schema_not_found",
                message=f"Schema file not found: {schema_file}",
                plugin_root=str(root),
                manifest_path=str(manifest_path),
            )
        )
        return manifest if isinstance(manifest, dict) else None, issues
    except json.JSONDecodeError as exc:
        issues.append(
            PluginContractIssue(
                level="error",
                code="schema_json_parse_error",
                message=f"Schema JSON parse error: {exc}",
                plugin_root=str(root),
                manifest_path=str(manifest_path),
            )
        )
        return manifest if isinstance(manifest, dict) else None, issues

    validator = Draft202012Validator(schema)
    for error in sorted(validator.iter_errors(manifest), key=lambda item: str(item.path)):
        field = "/" + "/".join(str(part) for part in error.path) if error.path else "/"
        issues.append(
            PluginContractIssue(
                level="error",
                code="schema_validation_error",
                message=error.message,
                plugin_root=str(root),
                manifest_path=str(manifest_path),
                field=field,
            )
        )

    if not isinstance(manifest, dict):
        return None, issues

    config_schema = manifest.get("configSchema")
    if isinstance(config_schema, dict):
        try:
            Draft202012Validator.check_schema(config_schema)
        except SchemaError as exc:
            issues.append(
                PluginContractIssue(
                    level="error",
                    code="config_schema_invalid",
                    message=f"configSchema is not a valid JSON Schema: {exc.message}",
                    plugin_root=str(root),
                    manifest_path=str(manifest_path),
                    field="/configSchema",
                )
            )

    issues.extend(_validate_extension_contracts(root, manifest))
    return manifest, issues


def resolve_registry_plugin_paths(manifest: dict[str, Any], plugin_root: Path | str) -> dict[str, list[Path]]:
    """
    Map manifest extensions to registry-friendly plugin paths.

    This is runtime wiring-ready but optional for now.
    """
    root = Path(plugin_root).expanduser().resolve()
    extensions = manifest.get("extensions")
    if not isinstance(extensions, dict):
        return {}

    resolved: dict[str, list[Path]] = {}
    for extension_key, registry_name in REGISTRY_EXTENSION_MAP.items():
        raw_paths = extensions.get(extension_key)
        if not isinstance(raw_paths, list):
            continue
        for raw_path in raw_paths:
            if not isinstance(raw_path, str):
                continue
            candidate, error_message = _resolve_declared_path(root, raw_path)
            if error_message or candidate is None:
                continue
            resolved.setdefault(registry_name, [])
            resolved[registry_name].append(candidate)
    return resolved


def _validate_extension_contracts(plugin_root: Path, manifest: dict[str, Any]) -> list[PluginContractIssue]:
    manifest_path = plugin_root / PLUGIN_MANIFEST_FILENAME
    extensions = manifest.get("extensions")
    if not isinstance(extensions, dict):
        return []

    issues: list[PluginContractIssue] = []
    for extension_key, raw_paths in extensions.items():
        contract = EXTENSION_CONTRACTS.get(extension_key)
        if contract is None or not isinstance(raw_paths, list):
            continue

        for index, raw_path in enumerate(raw_paths):
            field = f"/extensions/{extension_key}/{index}"
            if not isinstance(raw_path, str):
                continue

            resolved, error_message = _resolve_declared_path(plugin_root, raw_path)
            if error_message:
                issues.append(
                    PluginContractIssue(
                        level="error",
                        code="invalid_extension_path",
                        message=error_message,
                        plugin_root=str(plugin_root),
                        manifest_path=str(manifest_path),
                        field=field,
                    )
                )
                continue

            assert resolved is not None
            if not resolved.exists():
                issues.append(
                    PluginContractIssue(
                        level="error",
                        code="extension_path_not_found",
                        message=f"Declared extension path does not exist: {raw_path}",
                        plugin_root=str(plugin_root),
                        manifest_path=str(manifest_path),
                        field=field,
                    )
                )
                continue

            path_kind = contract["path_kind"]
            if path_kind == "dir" and not resolved.is_dir():
                issues.append(
                    PluginContractIssue(
                        level="error",
                        code="extension_path_not_directory",
                        message=f"Expected directory path for '{extension_key}': {raw_path}",
                        plugin_root=str(plugin_root),
                        manifest_path=str(manifest_path),
                        field=field,
                    )
                )
                continue

            if path_kind == "file_or_dir" and not (resolved.is_dir() or resolved.is_file()):
                issues.append(
                    PluginContractIssue(
                        level="error",
                        code="extension_path_invalid_type",
                        message=f"Expected file or directory for '{extension_key}': {raw_path}",
                        plugin_root=str(plugin_root),
                        manifest_path=str(manifest_path),
                        field=field,
                    )
                )
                continue

            manifests = _collect_extension_manifests(resolved, contract["manifest_glob"])
            if not manifests:
                issues.append(
                    PluginContractIssue(
                        level="error",
                        code="extension_manifest_missing",
                        message=f"No extension manifest found under '{raw_path}' (pattern: {contract['manifest_glob']})",
                        plugin_root=str(plugin_root),
                        manifest_path=str(manifest_path),
                        field=field,
                    )
                )
                continue

            for manifest_file in manifests:
                try:
                    manifest_json = json.loads(manifest_file.read_text(encoding="utf-8"))
                except json.JSONDecodeError as exc:
                    issues.append(
                        PluginContractIssue(
                            level="error",
                            code="extension_manifest_json_parse_error",
                            message=f"Invalid JSON in extension manifest: {manifest_file} ({exc})",
                            plugin_root=str(plugin_root),
                            manifest_path=str(manifest_path),
                            field=field,
                        )
                    )
                    continue

                if not isinstance(manifest_json, dict):
                    issues.append(
                        PluginContractIssue(
                            level="error",
                            code="extension_manifest_not_object",
                            message=f"Extension manifest must be a JSON object: {manifest_file}",
                            plugin_root=str(plugin_root),
                            manifest_path=str(manifest_path),
                            field=field,
                        )
                    )

    return issues


def _resolve_declared_path(plugin_root: Path, raw_path: str) -> tuple[Path | None, str | None]:
    declared = Path(raw_path)
    if declared.is_absolute():
        return None, f"Absolute paths are not allowed in extension declarations: {raw_path}"
    if ".." in declared.parts:
        return None, f"Parent traversal ('..') is not allowed in extension declarations: {raw_path}"

    resolved = (plugin_root / declared).resolve()
    try:
        resolved.relative_to(plugin_root)
    except ValueError:
        return None, f"Extension path escapes plugin root: {raw_path}"

    return resolved, None


def _collect_extension_manifests(target: Path, manifest_glob: str) -> list[Path]:
    if target.is_file():
        return [target] if target.suffix == ".json" else []
    return sorted(target.glob(manifest_glob), key=lambda item: str(item))

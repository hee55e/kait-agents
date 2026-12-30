"""Provider manifest catalog SSOT.

라우터와 서비스가 동일한 규칙으로 provider manifest를 조회/목록화하기 위한 공용 모듈.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Literal

from kait_os_main.services.system import app_paths

logger = logging.getLogger(__name__)

PROVIDER_TYPE_DIRS: dict[str, str] = {
    "llm": "llm_direct",
    "stt": "stt_direct",
    "tts": "tts_direct",
    "music_generation": "music_generation_direct",
    "system_one": "system_one_direct",
}

ProviderType = Literal["llm", "stt", "tts", "music_generation", "system_one"]


def _iter_manifest_paths(provider_type: ProviderType) -> list[Path]:
    type_dir = PROVIDER_TYPE_DIRS.get(provider_type, "llm_direct")
    providers_dir = app_paths.get_package_root() / "core" / type_dir / "providers"
    if not providers_dir.exists():
        return []
    return sorted(providers_dir.glob("**/manifest.json"), key=lambda path: str(path))


def _load_manifest_from_disk(provider: str, provider_type: ProviderType) -> dict[str, Any] | None:
    provider_lower = provider.lower()
    for manifest_path in _iter_manifest_paths(provider_type):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            continue

        manifest_provider = str(manifest.get("provider", "")).strip().lower()
        manifest_aliases = {
            str(alias).strip().lower()
            for alias in (manifest.get("aliases") or [])
            if str(alias).strip()
        }
        if provider_lower == manifest_provider or provider_lower in manifest_aliases:
            return manifest
    return None


def llm_connection_manifests(*, require_runtime: bool = False) -> dict[str, dict[str, Any]]:
    """Project connection metadata without cold-starting provider implementations.

    Before Direct is ready the bundled manifests are a discovery hint only.
    Execution requires a fresh projection of the initialized registry. Never
    publish a partial singleton or treat the on-disk list as runtime authority.
    """
    from kait_os_main.core.llm_direct.providers.registry import ProviderRegistry
    from kait_os_main.core.llm_direct.providers.registry_parts import PROVIDER_ALIASES, ensure_auth_methods

    manifests: dict[str, dict[str, Any]] = {}
    registry = ProviderRegistry.initialized_instance()
    if registry is not None:
        aliases = registry.all_aliases
        for name in registry.list_types():
            manifest = registry.get_manifest(name)
            if manifest and registry.can_handle(name):
                manifests[name] = manifest
    elif require_runtime:
        return {}
    else:
        aliases = dict(PROVIDER_ALIASES)
        for path in _iter_manifest_paths("llm"):
            try:
                manifest = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(manifest, dict):
                    continue
                name = str(manifest.get("provider") or "").strip().lower()
                if not name or not (manifest.get("base_provider") or (manifest.get("entry_point") and manifest.get("class_name"))):
                    continue
                ensure_auth_methods(manifest)
                manifests[name] = manifest
                for alias in manifest.get("aliases") or ():
                    if isinstance(alias, str) and alias.strip():
                        aliases[alias.strip().lower()] = name
            except (OSError, ValueError, TypeError):
                logger.warning("Skipping unreadable LLM connection manifest: %s", path.name)
        for name, manifest in list(manifests.items()):
            base = manifest.get("base_provider")
            if base and (not isinstance(base, str) or aliases.get(base, base) not in manifests):
                del manifests[name]
    for alias, name in aliases.items():
        if name in manifests:
            manifests[alias] = manifests[name]
    return manifests


def load_provider_manifest(provider: str, provider_type: ProviderType = "llm") -> dict[str, Any] | None:
    """Provider manifest를 로드한다."""
    try:
        if provider_type == "llm":
            from kait_os_main.core.llm_direct.providers.registry import ProviderRegistry

            registry = ProviderRegistry.get_instance()
            manifest = registry.get_metadata(provider)
            if manifest:
                return manifest

        disk_manifest = _load_manifest_from_disk(provider, provider_type)
        if disk_manifest:
            return disk_manifest

        type_dir = PROVIDER_TYPE_DIRS.get(provider_type, "llm_direct")
        providers_dir = app_paths.get_package_root() / "core" / type_dir / "providers"
        manifest_path = providers_dir / provider / "manifest.json"
        if not manifest_path.exists():
            logger.warning("Manifest not found for %s provider '%s' at %s", provider_type, provider, manifest_path)
            return None

        return json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.error("Failed to load manifest for %s provider '%s': %s", provider_type, provider, exc)
        return None


def _build_provider_summary(manifest: dict[str, Any], fallback_provider: str) -> dict[str, Any]:
    provider_name = str(manifest.get("provider", fallback_provider)).strip() or fallback_provider
    return {
        "provider": provider_name,
        "display_name": manifest.get("display_name", provider_name.capitalize()),
        "icon": manifest.get("icon", "cpu"),
        "color": manifest.get("color", "#888888"),
        "version": manifest.get("version", "1.0.0"),
        "description": manifest.get("description", ""),
    }


def list_providers_by_type(provider_type: ProviderType) -> list[dict[str, Any]]:
    """특정 provider 타입의 목록을 반환한다."""
    if provider_type == "llm":
        result: list[dict[str, Any]] = []
        seen: set[str] = set()

        for manifest_path in _iter_manifest_paths(provider_type):
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except Exception:
                continue

            provider_name = str(manifest.get("provider", "")).strip()
            if not provider_name or manifest.get("hidden") or provider_name in seen:
                continue

            seen.add(provider_name)
            result.append(_build_provider_summary(manifest, provider_name))

        return result

    type_dir = PROVIDER_TYPE_DIRS.get(provider_type, "llm_direct")
    providers_dir = app_paths.get_package_root() / "core" / type_dir / "providers"
    if not providers_dir.exists():
        return []

    result: list[dict[str, Any]] = []
    for provider_dir in providers_dir.iterdir():
        if not provider_dir.is_dir():
            continue

        provider_name = provider_dir.name
        if provider_name.startswith("_") or provider_name == "__pycache__":
            continue

        manifest = load_provider_manifest(provider_name, provider_type)
        if manifest:
            if manifest.get("hidden"):
                continue
            result.append(_build_provider_summary(manifest, provider_name))
            continue

        result.append(
            {
                "provider": provider_name,
                "display_name": provider_name.capitalize(),
                "icon": "cpu",
                "color": "#888888",
            }
        )

    return result

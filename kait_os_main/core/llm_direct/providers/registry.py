"""
LLM Provider Registry - RegistryBase 상속으로 표준화된 싱글톤 레지스트리

DSL 준비: Provider별 인스턴스 생성 로직을 manifest.json으로 관리
if-else 체인 제거, 확장 가능한 아키텍처

Pattern Unification: RegistryBase[T] 상속으로 다른 KAIT 레지스트리와 일관성 확보
- get_instance(): 표준 싱글톤 접근자
- reset_instance(): 테스트 지원
- manifest 기반 자동 발견
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, ClassVar

from kait_os_main.core.common.registry_base import RegistryBase

from ..base import BaseLLMProvider
from .manifest_resolution import (
    entry_applies_to_auth_mode,
    resolve_provider_manifest_for_auth_mode,
)
from .registry_parts import (
    CORE_CONFIG_OPTIONS,
    PROFILE_REQUIRED_KEYS,
    PROVIDER_ALIASES,
    append_missing_core_config_options,
    ensure_auth_methods,
    inject_auth_mode_option,
    reorder_core_config_options_with_overrides,
)

logger = logging.getLogger(__name__)


class ProviderRegistry(RegistryBase[type[BaseLLMProvider]]):
    """
    LLM Provider 레지스트리 - RegistryBase 상속

    manifest.json 기반 자동 발견으로 Provider 클래스를 등록합니다.
    이를 통해 DirectLLM._create_provider()의 if-else 체인을 제거합니다.

    Note: 이 레지스트리는 Provider 클래스를 저장합니다 (인스턴스가 아님).
          create_provider()로 인스턴스를 생성합니다.
    """

    # Singleton state (override for proper typing)
    _instance: ClassVar[ProviderRegistry | None] = None

    # Configuration
    _base_class: ClassVar[type] = BaseLLMProvider
    _manifest_required_keys: ClassVar[set[str]] = {"provider", "entry_point", "class_name"}
    _manifest_glob_pattern: ClassVar[str] = "**/manifest.json"

    # Custom: type_name key is "provider" in this registry
    _type_name_key: ClassVar[str] = "provider"

    def __init__(self) -> None:
        # Prevent re-initialization on subsequent singleton access
        if hasattr(self, "_alias_map"):
            return
        super().__init__()
        # Alias mapping for backward compatibility
        self._alias_map: dict[str, str] = dict(PROVIDER_ALIASES)
        self._failed_providers: dict[str, str] = {}
        self._profile_manifests: dict[str, dict[str, Any]] = {}
        self._profile_base_map: dict[str, str] = {}
        self._profile_aliases: dict[str, set[str]] = {}
        self._pending_profile_manifests: list[tuple[dict[str, Any], Path]] = []
        # Complete initialization (must be last)
        self._complete_init()

    @classmethod
    def initialized_instance(cls) -> ProviderRegistry | None:
        """Observe readiness without starting discovery or waiting on its import lock."""
        instance = cls._instance
        return instance if instance is not None and instance._initialized else None

    def _get_discovery_paths(self) -> list[Path]:
        """Return provider discovery paths."""
        return [Path(__file__).parent]

    def _resolve_manifest_candidates_for_paths(
        self, changed_paths: list[str | Path], *, manifest_index: dict[Path, list[str]],
    ) -> list[Path]:
        """Publish shared mixins before the auth transports inheriting them.

        Watch batches are unordered. Refreshing a package rebinds its helpers,
        not the MRO of a sibling already registered against the old package.
        Skip profiles and unrelated transports: an auth route alone is not an
        implementation dependency. In-flight instances keep their old classes.
        """
        candidates = super()._resolve_manifest_candidates_for_paths(changed_paths, manifest_index=manifest_index)
        owners = {name: path for path, names in manifest_index.items() for name in names}
        dependents: list[Path] = []
        with self._registry_lock:
            for path in candidates:
                for name in manifest_index.get(path, ()):
                    cls = self._registry.get(name)
                    overrides = self._manifests.get(name, {}).get("auth_mode_provider_overrides")
                    if cls is None or not isinstance(overrides, dict) or not path.exists():
                        continue
                    package = cls.__module__.rpartition(".")[0] + "."
                    for override in overrides.values():
                        if not isinstance(override, str):
                            continue
                        key = self._alias_map.get(override.lower(), override.lower())
                        transport = self._registry.get(key)
                        target = owners.get(key)
                        if (transport is not None and target and target != path and target.exists()
                                and any(base.__module__.startswith(package) for base in transport.__mro__[1:])):
                            dependents.append(target)
        return [path for path in candidates if path not in dependents] + list(dict.fromkeys(dependents))

    def _initialize(self) -> None:
        """Override to register providers."""
        if self._initialized:
            return

        with self._registry_lock:
            if self._initialized:
                return

            # Manifest-based discovery only
            self._discover_from_manifests()
            self._resolve_pending_profiles()
            self._initialized = True
            logger.info(
                "[ProviderRegistry] Initialized with %d providers + %d profiles: %s",
                len(self._registry),
                len(self._profile_manifests),
                self.list_types(),
            )

    def _is_profile_manifest(self, manifest_data: dict[str, Any]) -> bool:
        """base_provider를 가지는 manifest는 Provider Profile로 간주한다."""
        return isinstance(manifest_data, dict) and "base_provider" in manifest_data

    def _validate_profile_manifest_contract(self, manifest_data: dict[str, Any], manifest_path: Path) -> None:
        missing = PROFILE_REQUIRED_KEYS - manifest_data.keys()
        if missing:
            raise ValueError(f"Profile manifest missing required keys {missing} at {manifest_path}")

        for key in PROFILE_REQUIRED_KEYS:
            value = manifest_data.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Profile manifest key '{key}' must be a non-empty string at {manifest_path}")

    def _register_profile_manifest(self, manifest_data: dict[str, Any], manifest_path: Path) -> bool:
        """Register provider profile. Returns True when registered, False when deferred."""
        self._validate_profile_manifest_contract(manifest_data, manifest_path)

        profile_name = str(manifest_data["provider"]).strip().lower()
        base_provider = str(manifest_data["base_provider"]).strip().lower()
        base_name = self._alias_map.get(base_provider, base_provider)
        base_class = self._registry.get(base_name)

        if base_class is None:
            return False

        normalized_manifest = dict(manifest_data)
        normalized_manifest["provider"] = profile_name
        normalized_manifest["base_provider"] = base_name

        ensure_auth_methods(normalized_manifest)
        inject_auth_mode_option(normalized_manifest)
        append_missing_core_config_options(normalized_manifest, CORE_CONFIG_OPTIONS)
        normalized_manifest = self._attach_manifest_metadata(normalized_manifest, manifest_path)

        with self._registry_lock:
            self._drop_profile_aliases_locked(profile_name)
            self._profile_manifests[profile_name] = dict(normalized_manifest)
            self._profile_base_map[profile_name] = base_name
            self._manifests[profile_name] = dict(normalized_manifest)
            self._instances.pop(profile_name, None)
            self._failed_providers.pop(profile_name, None)

            aliases: set[str] = set()
            for alias in normalized_manifest.get("aliases", []):
                alias_name = str(alias).strip().lower()
                if not alias_name:
                    continue
                self._alias_map[alias_name] = profile_name
                aliases.add(alias_name)
            self._profile_aliases[profile_name] = aliases
            self._bump_registry_version(reason=f"register_profile:{profile_name}")

        logger.info(
            "[ProviderRegistry] Registered profile '%s' -> base '%s' from %s",
            profile_name,
            base_name,
            manifest_path,
        )
        return True

    def _drop_profile_aliases_locked(self, profile_name: str) -> None:
        aliases = self._profile_aliases.pop(profile_name, set())
        for alias_name in aliases:
            if self._alias_map.get(alias_name) == profile_name:
                self._alias_map.pop(alias_name, None)

    def _resolve_pending_profiles(self) -> None:
        if not self._pending_profile_manifests:
            return

        pending = list(self._pending_profile_manifests)
        self._pending_profile_manifests.clear()
        unresolved: list[tuple[dict[str, Any], Path]] = []

        for manifest_data, manifest_path in pending:
            try:
                if not self._register_profile_manifest(manifest_data, manifest_path):
                    unresolved.append((manifest_data, manifest_path))
            except Exception as exc:
                provider_name = str(manifest_data.get("provider", "unknown")).strip().lower()
                self._failed_providers[provider_name] = str(exc)
                logger.error(
                    "[ProviderRegistry] Failed to register profile manifest %s: %s",
                    manifest_path,
                    exc,
                    exc_info=True,
                )

        if unresolved:
            for manifest_data, manifest_path in unresolved:
                provider_name = str(manifest_data.get("provider", "unknown")).strip().lower()
                base_provider = str(manifest_data.get("base_provider", "unknown")).strip().lower()
                msg = f"Base provider '{base_provider}' not found"
                self._failed_providers[provider_name] = msg
                logger.error(
                    "[ProviderRegistry] Failed to register profile '%s' at %s: %s",
                    provider_name,
                    manifest_path,
                    msg,
                )

    def _register_from_manifest(self, manifest_path: Path) -> None:
        manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))

        if self._is_profile_manifest(manifest_data):
            profile_name = str(manifest_data.get("provider", "unknown")).strip().lower()
            try:
                if not self._register_profile_manifest(manifest_data, manifest_path):
                    self._pending_profile_manifests.append((manifest_data, manifest_path))
            except Exception as exc:
                self._failed_providers[profile_name] = str(exc)
                raise
            return

        try:
            super()._register_from_manifest(manifest_path)
        except Exception as exc:
            provider_name = str(manifest_data.get("provider", "unknown")).strip().lower()
            self._failed_providers[provider_name] = str(exc)
            raise

    # -------------------------------------------------------------------------
    # RegistryBase Overrides
    # -------------------------------------------------------------------------
    def register(
        self,
        name: str,
        type_class: type[BaseLLMProvider],
        *,
        manifest: dict[str, Any] | None = None,
        override: bool = True,
    ) -> None:
        """Register provider class and update alias map/manifest attachment."""
        if manifest:
            append_missing_core_config_options(manifest, CORE_CONFIG_OPTIONS)
            ensure_auth_methods(manifest)
            inject_auth_mode_option(manifest)

            # Attach manifest to class for provider-side lookup
            setattr(type_class, "_manifest", dict(manifest))
            for alias in manifest.get("aliases", []):
                self._alias_map[alias] = name

        super().register(name, type_class, manifest=manifest, override=override)

    def _reset_state_for_refresh(self) -> None:
        super()._reset_state_for_refresh()
        self._failed_providers.clear()
        self._profile_manifests.clear()
        self._profile_base_map.clear()
        self._profile_aliases.clear()
        self._pending_profile_manifests.clear()
        self._alias_map = dict(PROVIDER_ALIASES)

    def unregister(self, name: str) -> bool:
        primary_name = self._alias_map.get(name.lower(), name.lower())

        with self._registry_lock:
            if primary_name in self._profile_manifests:
                self._profile_manifests.pop(primary_name, None)
                self._profile_base_map.pop(primary_name, None)
                self._manifests.pop(primary_name, None)
                self._instances.pop(primary_name, None)
                self._failed_providers.pop(primary_name, None)
                self._drop_profile_aliases_locked(primary_name)
                self._bump_registry_version(reason=f"unregister_profile:{primary_name}")
                logger.info("[ProviderRegistry] Unregistered profile '%s'", primary_name)
                return True

            dependent_profiles = [
                profile_name for profile_name, base_name in self._profile_base_map.items() if base_name == primary_name
            ]

        removed = False
        for profile_name in dependent_profiles:
            if self.unregister(profile_name):
                removed = True

        if super().unregister(primary_name):
            self._failed_providers.pop(primary_name, None)
            return True

        return removed

    # -------------------------------------------------------------------------
    # Override RegistryBase methods for class-based storage
    # -------------------------------------------------------------------------
    def _create_instance(self, cls: type, manifest: dict[str, Any]) -> type:
        """Override: Store class, not instance. Instances are created via create_provider()."""
        return cls  # Return class, not instance

    def get(self, name: str, *, create_instance: bool = True) -> type[BaseLLMProvider] | None:
        """Override: Always return class (not instance). Use create_provider() for instances."""
        # Resolve alias first
        primary_name = self._alias_map.get(name.lower(), name.lower())
        with self._registry_lock:
            if primary_name in self._profile_base_map:
                base_name = self._profile_base_map[primary_name]
                return self._registry.get(base_name)
            return self._registry.get(primary_name)

    def get_manifest(self, name: str) -> dict[str, Any] | None:
        """Override: profile manifest도 조회 가능하도록 확장."""
        primary_name = self._alias_map.get(name.lower(), name.lower())
        with self._registry_lock:
            manifest = self._profile_manifests.get(primary_name)
            if manifest:
                return dict(manifest)

            base_manifest = self._manifests.get(primary_name)
            return dict(base_manifest) if base_manifest else None

    def list_types(self) -> list[str]:
        """Override: base provider + profile 이름을 모두 반환."""
        with self._registry_lock:
            names = list(self._registry.keys()) + list(self._profile_manifests.keys())
            return list(dict.fromkeys(names))

    def can_handle(self, name: str) -> bool:
        primary_name = self._alias_map.get(name.lower(), name.lower())
        with self._registry_lock:
            return primary_name in self._registry or primary_name in self._profile_manifests

    # -------------------------------------------------------------------------
    # Provider-specific API
    # -------------------------------------------------------------------------
    def get_provider_class(self, provider: str) -> type[BaseLLMProvider] | None:
        """
        Get provider class by name or alias.

        Args:
            provider: Provider name or alias

        Returns:
            BaseLLMProvider subclass or None
        """
        return self.get(provider)

    def _peek_registered_manifest(self, provider: str) -> dict[str, Any] | None:
        primary_name = self._alias_map.get(provider.lower(), provider.lower())
        with self._registry_lock:
            manifest = self._profile_manifests.get(primary_name)
            if manifest:
                return dict(manifest)

            base_manifest = self._manifests.get(primary_name)
            return dict(base_manifest) if base_manifest else None

    def _sync_manifest_if_stale(self, provider: str) -> None:
        manifest = self._peek_registered_manifest(provider)
        if not manifest:
            return

        manifest_path_value = manifest.get("_manifest_path")
        if not isinstance(manifest_path_value, str) or not manifest_path_value.strip():
            return

        manifest_path = Path(manifest_path_value).expanduser()
        try:
            normalized_path = manifest_path.resolve()
        except Exception:
            normalized_path = manifest_path.absolute()

        recorded_mtime = manifest.get("_manifest_mtime_ns")
        try:
            current_mtime = int(normalized_path.stat().st_mtime_ns)
        except FileNotFoundError:
            current_mtime = None
        except OSError:
            return

        try:
            recorded_mtime_ns = int(recorded_mtime) if recorded_mtime is not None else None
        except (TypeError, ValueError):
            recorded_mtime_ns = None

        if recorded_mtime_ns == current_mtime:
            return

        self.reload_changed_paths([normalized_path])

    @staticmethod
    def _entry_applies_to_auth_mode(entry: Any, auth_mode: str | None) -> bool:
        return entry_applies_to_auth_mode(entry, auth_mode)

    def _resolve_runtime_manifest_for_auth_mode(
        self,
        manifest: dict[str, Any],
        *,
        auth_mode: str | None,
        override_provider: str | None = None,
    ) -> dict[str, Any]:
        del override_provider  # The Direct-owned resolver reads the origin auth override map.
        return resolve_provider_manifest_for_auth_mode(
            manifest,
            auth_mode=auth_mode,
            load_manifest=self.get_manifest,
        ).manifest

    def create_provider(
        self, provider: str, model: str, api_key: str = None, config: dict[str, Any] = None
    ) -> BaseLLMProvider:
        """
        Create a provider instance.

        Args:
            provider: Provider name or alias
            model: Model name
            api_key: API key
            config: Additional configuration

        Returns:
            BaseLLMProvider instance

        Raises:
            ValueError: Unknown provider without base_url
        """
        config = dict(config or {})
        provider_lower = provider.lower()

        # Resolve alias
        primary_name = self._alias_map.get(provider_lower, provider_lower)
        self._sync_manifest_if_stale(primary_name)
        manifest = self.get_manifest(primary_name) or {}
        is_profile = primary_name in self._profile_base_map
        provider_class = self.get(primary_name)

        # Auth-mode specific provider override (e.g., OAuth vs API key transport)
        auth_mode = config.get("auth_mode") or config.get("auth_method") or manifest.get("auth_default")
        overrides = manifest.get("auth_mode_provider_overrides") or {}
        override_provider = overrides.get(auth_mode) if isinstance(overrides, dict) else None
        runtime_manifest = self._resolve_runtime_manifest_for_auth_mode(
            manifest,
            auth_mode=auth_mode,
            override_provider=str(override_provider).lower() if isinstance(override_provider, str) else None,
        )
        if override_provider:
            override_name = self._alias_map.get(str(override_provider).lower(), str(override_provider).lower())
            if override_name != primary_name:
                override_class = self.get(override_name)
                if override_class:
                    logger.info(
                        f"[Registry] Auth override: provider '{primary_name}' -> '{override_name}' (auth_mode={auth_mode})"
                    )
                    effective_override_config = dict(config)
                    effective_override_config.setdefault("__provider_name_override", primary_name)
                    effective_override_config.setdefault("__provider_manifest_override", runtime_manifest)
                    if is_profile:
                        effective_override_config.setdefault("__base_provider_name", self._profile_base_map.get(primary_name))

                    has_base_url = bool(
                        effective_override_config.get("base_url") or effective_override_config.get("api_base")
                    )
                    transport_manifest = self.get_manifest(override_name) or {}
                    transport_base_url = transport_manifest.get("default_base_url") or transport_manifest.get(
                        "api_endpoint"
                    )
                    if transport_base_url and not has_base_url:
                        effective_override_config["base_url"] = transport_base_url

                    return override_class(model, api_key, effective_override_config)
        if not provider_class and primary_name == "openai-siwc":
            raise ValueError("Sign in with ChatGPT provider is unavailable")
        custom_class = self.get("custom") if not provider_class else None

        # 🔍 DEBUG: Provider Resolution Trace
        logger.info(
            f"[Registry] Resolving '{provider}' -> '{primary_name}' | "
            f"Found Class: {provider_class is not None} | "
            f"Registered: {self.list_types()}"
        )

        if provider_class:
            effective_config = dict(config)

            should_inject_runtime_manifest = is_profile or runtime_manifest != manifest
            if should_inject_runtime_manifest:
                effective_config.setdefault("__provider_name_override", primary_name)
                effective_config.setdefault("__provider_manifest_override", runtime_manifest)
                if is_profile:
                    effective_config.setdefault("__base_provider_name", self._profile_base_map.get(primary_name))

                has_base_url = bool(effective_config.get("base_url") or effective_config.get("api_base"))
                default_base_url = manifest.get("default_base_url")
                if default_base_url and not has_base_url:
                    effective_config["base_url"] = default_base_url

            return provider_class(model, api_key, effective_config)

        # Fallback to CustomProvider if base_url is provided
        if custom_class and config.get("base_url"):
            logger.warning(f"[Registry] '{provider}' not found, falling back to CustomProvider because base_url is present.")
            return custom_class(model, api_key, config)

        # Check if provider failed to load
        if primary_name in self._failed_providers:
            error_msg = self._failed_providers[primary_name]
            raise ValueError(
                f"Provider '{provider}' (alias of '{primary_name}') failed to load: {error_msg}. "
                "Please check dependencies (e.g., pip install google-genai)."
            )

        available = self.list_types()
        raise ValueError(
            f"Unknown provider '{provider}'. "
            f"For custom providers (including OpenAI-compatible APIs), "
            f"please provide 'base_url' in config. "
            f"Available providers: {available}"
        )

    def get_metadata(self, provider: str) -> dict[str, Any] | None:
        """Get provider metadata (manifest content) with mandatory core options injected."""
        primary_name = self._alias_map.get(provider.lower(), provider.lower())
        self._sync_manifest_if_stale(primary_name)
        manifest = self.get_manifest(primary_name)
        is_profile = primary_name in self._profile_base_map
        
        if manifest:
            reorder_core_config_options_with_overrides(manifest, CORE_CONFIG_OPTIONS)
            ensure_auth_methods(manifest)
            inject_auth_mode_option(manifest)
            
            # 클래스 메타데이터도 동기화
            provider_class = self.get(primary_name)
            if provider_class and not is_profile:
                setattr(provider_class, "_manifest", manifest)
        
        return manifest

    @property
    def registered_providers(self) -> list[str]:
        """List of registered provider names."""
        return self.list_types()

    @property
    def all_aliases(self) -> dict[str, str]:
        """All alias mappings."""
        with self._registry_lock:
            return dict(self._alias_map)


# -------------------------------------------------------------------------
# Backward-compatible module-level accessor
# -------------------------------------------------------------------------
def get_provider_registry() -> ProviderRegistry:
    """Get the singleton ProviderRegistry instance (backward-compatible)."""
    return ProviderRegistry.get_instance()

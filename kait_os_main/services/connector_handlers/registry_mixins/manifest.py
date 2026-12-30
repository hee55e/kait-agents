from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from kait_os_main.connectors.compile_manifest import validate_compiled_manifest

logger = logging.getLogger(__name__)


class ConnectorManifestMixin:
    """Connector manifest discovery/loading responsibilities."""

    def _get_discovery_paths(self) -> list[Path]:
        return [self._manifest_path.parent]

    def _initialize(self) -> None:
        if self._initialized:
            return

        with self._registry_lock:
            if self._initialized:
                return

            self._load_core_manifest()
            self._initialized = True

            logger.info(
                "[ConnectorRegistry] Initialized with %d connectors",
                len(self._registry),
            )

    def _ensure_loaded(self) -> None:
        if not self._initialized:
            self._initialize()
        self.discover_plugins()

    def _load_manifest(self) -> dict[str, Any]:
        """현재 등록된 커넥터 설정 반환"""
        self._ensure_loaded()
        with self._registry_lock:
            return dict(self._registry)

    def _load_core_manifest(self) -> None:
        base_manifest = self._load_manifest_file(self._manifest_path)
        self._register_from_data(base_manifest, source_path=self._manifest_path, is_plugin=False)

    def _load_manifest_file(self, manifest_path: Path) -> dict[str, Any]:
        if not manifest_path.exists():
            raise FileNotFoundError(f"Connector manifest not found: {manifest_path}")

        with manifest_path.open("r", encoding="utf-8") as f:
            try:
                data = json.load(f)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Connector manifest is invalid JSON: {exc}") from exc

        if not isinstance(data, dict):
            raise ValueError(f"Connector manifest must be a JSON object: {manifest_path}")
        return validate_compiled_manifest(data, path=manifest_path)

    def _normalize_connector_defs(self, data: dict[str, Any]) -> dict[str, dict[str, Any]]:
        if "connector_id" in data:
            connector_id = str(data.get("connector_id"))
            config = {k: v for k, v in data.items() if k != "connector_id"}
            return {connector_id: config}
        return {str(key): value for key, value in data.items()}

    def _register_connector_config(
        self,
        connector_id: str,
        config: dict[str, Any],
        *,
        source_path: Path,
        is_plugin: bool,
    ) -> None:
        override_allowed = bool(config.get("override") or config.get("allow_override"))
        with self._registry_lock:
            if connector_id in self._registry and not override_allowed:
                logger.warning(
                    "[ConnectorRegistry] Duplicate connector '%s' skipped (source=%s)",
                    connector_id,
                    source_path,
                )
                return

            normalized = dict(config)
            if is_plugin:
                normalized.setdefault("_is_plugin", True)
                normalized.setdefault("_source_path", str(source_path))

            self.register(connector_id, normalized, manifest=normalized)
            self._connector_sources[connector_id] = source_path

    def _register_from_data(self, data: dict[str, Any], *, source_path: Path, is_plugin: bool) -> None:
        for connector_id, config in self._normalize_connector_defs(data).items():
            if isinstance(config, dict):
                self._register_connector_config(
                    connector_id,
                    config,
                    source_path=source_path,
                    is_plugin=is_plugin,
                )

    def _register_from_manifest(self, manifest_path: Path) -> None:
        try:
            data = self._load_manifest_file(manifest_path)
            is_plugin = bool(getattr(self, "_current_discovery_is_plugin", False))
            self._register_from_data(data, source_path=manifest_path, is_plugin=is_plugin)
        except Exception as exc:
            logger.error("[ConnectorRegistry] Failed to load connector manifest %s: %s", manifest_path, exc)

    def _discover_from_path(self, path: Path) -> None:
        """Discover connector manifests under a plugin path."""
        if not path.exists():
            return
        connectors_root = path / "connectors"
        if not connectors_root.exists():
            connectors_root = path
        if not connectors_root.exists():
            return

        self._current_discovery_is_plugin = True
        self._current_plugin_root = path.resolve()
        try:
            for json_file in connectors_root.glob("*.json"):
                self._register_from_manifest(json_file)
        finally:
            self._current_discovery_is_plugin = False
            self._current_plugin_root = None

    def reload_manifest(self) -> None:
        """connector registry 초기화 및 재로드 (개발용)"""
        with self._manifest_lock:
            self._registry.clear()
            self._connector_sources = {}
            self._initialized = False
        self._initialize()
        super().discover_plugins()

    def get_config(self, connector_id: str) -> dict[str, Any]:
        """connector_id로 설정 조회"""
        manifest = self._load_manifest()
        config = manifest.get(connector_id)
        if not config:
            raise ValueError(f"Connector '{connector_id}' not found in manifest")
        return config

    def get_config_safe(self, connector_id: str) -> dict[str, Any] | None:
        """connector_id로 설정 조회 (없으면 None)"""
        manifest = self._load_manifest()
        return manifest.get(connector_id)

    def list_available(self) -> list[dict[str, Any]]:
        """사용 가능한 모든 커넥터 목록"""
        manifest = self._load_manifest()
        return [
            self._serialize_connector(cid, cfg, is_ready=self._is_connector_ready(cfg, cid))
            for cid, cfg in manifest.items()
        ]

    def list_connector_ids(self) -> list[str]:
        """모든 커넥터 ID 목록"""
        manifest = self._load_manifest()
        return list(manifest.keys())

    def add_plugin_path(self, path: Path, *, discover: bool = True) -> bool:
        """Add plugin path for connector manifests."""
        if not isinstance(path, Path):
            path = Path(path)

        added = super().add_plugin_path(path, discover=False)
        if added and discover:
            self.discover_plugins()
        return added

    def discover_plugins(self) -> int:
        """Discover connector plugins and return number of newly added connectors."""
        if not self._initialized:
            self._initialize()
        return super().discover_plugins()

    def list_plugin_paths(self) -> list[str]:
        """List registered plugin paths."""
        return [str(path) for path in super().list_plugin_paths()]

    def is_manifest_connector(self, connector_id: str) -> bool:
        """manifest에 정의된 커넥터인지 확인"""
        manifest = self._load_manifest()
        return connector_id in manifest

    def is_user_defined(self, connector_id: str) -> bool:
        """사용자 정의 커넥터인지 확인"""
        return connector_id.startswith("user-mcp-")

from __future__ import annotations

from hashlib import sha256
import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kait_os_main.utils.json_utils import safe_json_dumps

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)


from kait_os_main.core.common.registry_base import RegistryBase

class FilterParamRegistry(RegistryBase[Callable[[dict[str, Any]], Any]]):
    """Resolves known parameter names from the execution context."""
    _base_class = Callable

    def __init__(self) -> None:
        super().__init__()
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        return []

    @staticmethod
    def _extract_config(ctx: dict[str, Any], path: str) -> Any:
        if not path:
            return None
        current: Any = ctx
        for part in path.split("."):
            if not isinstance(current, dict) and not hasattr(current, part):
                return None
            if isinstance(current, dict):
                current = current.get(part)
            else:
                current = getattr(current, part, None)
            if current is None:
                return None
        return current

    @staticmethod
    def _stable_fingerprint(value: Any) -> str:
        payload = safe_json_dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _processor_config_fingerprint(ctx: dict[str, Any]) -> str:
        processor = ctx.get("processor")
        config = getattr(processor, "config", None) if processor is not None else None
        return FilterParamRegistry._stable_fingerprint(config if isinstance(config, dict) else {})

    @staticmethod
    def _filter_render_fingerprint(ctx: dict[str, Any]) -> str:
        """Track the selected filter's release and settings, not unrelated processor state."""
        manifest = ctx["filter_manifest"]
        key = getattr(manifest, "processor_config_key", None)
        config = getattr(ctx.get("processor"), "config", None)
        overrides = config.get(key) if key and isinstance(config, dict) else None
        return FilterParamRegistry._stable_fingerprint((
            getattr(manifest, "version", None),
            getattr(manifest, "config", None),
            overrides if isinstance(overrides, dict) else {},
        ))

    @staticmethod
    def _ai_profile_version(ctx: dict[str, Any]) -> int:
        pipeline_state = ctx.get("pipeline_state") or {}
        explicit_int: int | None = None
        if isinstance(pipeline_state, dict):
            explicit_version = pipeline_state.get("ai_profile_version")
            if explicit_version is not None:
                try:
                    explicit_int = int(explicit_version)
                except (TypeError, ValueError):
                    explicit_int = None

        if explicit_int is not None and pipeline_state.get("ai_profile_version_source") == "db_revision":
            return explicit_int

        from kait_os_main.core.common.ai_profile_read_model_cache import (
            get_ai_profile_read_model_cache_version,
        )

        user_id = ctx.get("user_id")
        if user_id is None and isinstance(pipeline_state, dict):
            user_id = pipeline_state.get("user_id")
        read_model_version = get_ai_profile_read_model_cache_version(user_id)
        if explicit_int is None:
            return read_model_version
        return max(explicit_int, read_model_version)

    @staticmethod
    def _skill_manifest_snapshot_fingerprint(ctx: dict[str, Any]) -> str:
        pipeline_state = ctx.get("pipeline_state") or {}
        if isinstance(pipeline_state, dict) and pipeline_state.get("skill_manifest_snapshot_fingerprint"):
            return str(pipeline_state.get("skill_manifest_snapshot_fingerprint"))
        if isinstance(pipeline_state, dict) and "skill_manifest_snapshot" in pipeline_state:
            snapshot = pipeline_state.get("skill_manifest_snapshot")
            if isinstance(snapshot, dict):
                snapshot = {
                    name: {key: value for key, value in manifest.items() if key != "body"}
                    if isinstance(manifest, dict)
                    else manifest
                    for name, manifest in snapshot.items()
                }
            return FilterParamRegistry._stable_fingerprint(snapshot)

        from kait_os_main.core.skills.request_snapshot import (
            body_excluded_skill_manifest_snapshot_fingerprint,
            get_request_skill_manifests,
        )

        return body_excluded_skill_manifest_snapshot_fingerprint(get_request_skill_manifests())

    @staticmethod
    def _skill_manifest_conflicts_fingerprint(ctx: dict[str, Any]) -> str:
        pipeline_state = ctx.get("pipeline_state") or {}
        if isinstance(pipeline_state, dict) and "skill_manifest_conflicts" in pipeline_state:
            return FilterParamRegistry._stable_fingerprint(pipeline_state.get("skill_manifest_conflicts"))

        from kait_os_main.core.skills.request_snapshot import get_request_skill_manifest_conflicts

        return FilterParamRegistry._stable_fingerprint(get_request_skill_manifest_conflicts())

    # We use a static dict for initial values, but RegistryBase will manage them via self.register
    INITIAL_EXTRACTORS: dict[str, Callable[[dict[str, Any]], Any]] = {
        "processor": lambda ctx: ctx.get("processor"),
        "pipeline_state": lambda ctx: ctx.get("pipeline_state"),
        "user_id": lambda ctx: ctx.get("user_id"),
        "session_id": lambda ctx: ctx.get("session_id"),
        "perception_config": lambda ctx: ctx.get("perception_config"),
        "ai_instance_id": lambda ctx: ctx.get("ai_instance_id"),
        "db_session": lambda ctx: ctx.get("db_session"),
        "attachments": lambda ctx: (ctx.get("pipeline_state") or {}).get("attachments"),
        "attachments_current": lambda ctx: (ctx.get("pipeline_state") or {}).get("attachments"),
        "world_session_id": lambda ctx: (ctx.get("pipeline_state") or {}).get("world_session_id"),
        "processor_id": lambda ctx: getattr(ctx.get("processor"), "processor_id", None)
        if ctx.get("processor")
        else None,
        "current_step": lambda ctx: (ctx.get("pipeline_state") or {}).get("current_step", 0),
        "current_input": lambda ctx: (ctx.get("pipeline_state") or {}).get("current_input"),
        "original_user_input": lambda ctx: (ctx.get("pipeline_state") or {}).get("original_user_input"),
        "request_metadata": lambda ctx: (ctx.get("pipeline_state") or {}).get("request_metadata"),
        "user_message": lambda ctx: (ctx.get("pipeline_state") or {}).get("user_message"),
        "query": lambda ctx: (ctx.get("pipeline_state") or {}).get("query"),
        "input": lambda ctx: (ctx.get("pipeline_state") or {}).get("input"),
        "current_turn_user_message_id": lambda ctx: (ctx.get("pipeline_state") or {}).get(
            "current_turn_user_message_id"
        ),
        "discord_channel_id": lambda ctx: (ctx.get("pipeline_state") or {}).get("discord_channel_id"),
        "discord_messages": lambda ctx: (ctx.get("pipeline_state") or {}).get("discord_messages"),
        "discord_bot_id": lambda ctx: (ctx.get("pipeline_state") or {}).get("discord_bot_id"),
        "discord_bot_name": lambda ctx: (ctx.get("pipeline_state") or {}).get("discord_bot_name"),
        "perception_hash": lambda ctx: hash(str(getattr(ctx.get("processor"), "perception_config", ""))),
        "processor_config_fingerprint": _processor_config_fingerprint.__func__,
        "filter_render_fingerprint": _filter_render_fingerprint.__func__,
        "ai_profile_version": _ai_profile_version.__func__,
        "skill_manifest_snapshot_fingerprint": _skill_manifest_snapshot_fingerprint.__func__,
        "skill_manifest_conflicts_fingerprint": _skill_manifest_conflicts_fingerprint.__func__,
        "config": lambda ctx: FilterParamRegistry._extract_config(ctx, ctx.get("_config_source", "")),
        "filter_config": lambda ctx: FilterParamRegistry._extract_config(ctx, ctx.get("_config_source", "")),
        "ai_instance": lambda ctx: ctx.get("ai_instance"),
        "include_history": lambda ctx: ctx.get("include_history"),
    }

    def _initialize(self) -> None:
        """Register initial extractors."""
        super()._initialize()
        for name, extractor in self.INITIAL_EXTRACTORS.items():
            self.register(name, extractor)

    @classmethod
    def resolve_params(cls, param_names: list[str], context: dict[str, Any]) -> dict[str, Any]:
        instance = cls.get_instance()
        result: dict[str, Any] = {}
        for name in param_names:
            # RegistryBase.get(name, create_instance=False) returns the registered item
            extractor = instance.get(name, create_instance=False)
            if not extractor:
                continue
            try:
                result[name] = extractor(context)
            except Exception as exc:
                logger.warning("Failed to extract parameter '%s': %s", name, exc)
                result[name] = None
        return result

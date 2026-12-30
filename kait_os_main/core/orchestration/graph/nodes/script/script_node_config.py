"""Script node config validation and normalization helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from ..validation import format_validation_errors
from kait_os_main.core.common.env_flags import coerce_bool_value


@dataclass(frozen=True)
class ScriptExecutionSettings:
    """Normalized settings used by ScriptNode runtime."""

    code: str
    input_variables: dict[str, Any]
    timeout_seconds: float
    segment_persist: bool
    use_isolation: bool


def validate_script_node_config(config: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """
    Script 노드 config를 검증합니다.

    Returns:
        (validated_config, error_message)
        성공 시: (validated_config_dict, None)
        실패 시: (None, error_message)
    """
    from kait_os_main.schemas.node_configs import ScriptNodeConfig

    try:
        validated = ScriptNodeConfig(**config)
        return validated.model_dump(), None
    except ValidationError as exc:
        return None, f"Script 노드 설정 오류: {format_validation_errors(exc)}"
    except Exception as exc:  # pragma: no cover - defensive
        return None, f"Script 노드 검증 중 오류: {str(exc)}"


def build_script_execution_settings(
    validated_config: dict[str, Any],
    *,
    default_timeout: float,
    default_use_isolation: bool,
) -> ScriptExecutionSettings:
    """검증된 config를 실행용 설정으로 정규화합니다."""
    return ScriptExecutionSettings(
        code=validated_config["code"],
        input_variables=validated_config.get("input_variables", {}),
        timeout_seconds=_normalize_timeout(validated_config.get("timeout_seconds"), default_timeout),
        segment_persist=_resolve_segment_persist(validated_config),
        use_isolation=coerce_bool_value(validated_config.get("use_isolation"), default=default_use_isolation),
    )


def _normalize_timeout(raw_timeout: Any, default_timeout: float) -> float:
    try:
        timeout_seconds = float(raw_timeout)
    except (TypeError, ValueError):
        timeout_seconds = float(default_timeout)

    if timeout_seconds <= 0:
        return float(default_timeout)

    return timeout_seconds


def _resolve_segment_persist(validated_config: dict[str, Any]) -> bool:
    # canonical: content, deprecated alias: persist
    segment_persist = validated_config.get("content")
    if segment_persist is None:
        segment_persist = validated_config.get("persist", False)
    return bool(segment_persist)

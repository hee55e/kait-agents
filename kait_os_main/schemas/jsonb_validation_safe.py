"""Safe wrappers for JSONB validators with auto-parse and friendly errors."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from kait_os_main.schemas.jsonb_validation_errors import auto_parse_json, format_friendly_error
from kait_os_main.schemas.jsonb_validation_models_pipeline import CognitivePipelineSchema
from kait_os_main.schemas.jsonb_validation_models_processors import ProcessorConfigBase
from kait_os_main.schemas.jsonb_validation_validators import validate_cognitive_pipeline, validate_processor_config


def safe_validate_processor_config(
    config_data: Any, processor_type: str
) -> tuple[ProcessorConfigBase | None, dict[str, Any] | None]:
    """ProcessorUnit.config를 안전하게 검증합니다."""
    try:
        parsed = auto_parse_json(config_data)

        if not isinstance(parsed, dict):
            return None, {
                "success": False,
                "error_type": "type_error",
                "message": f"config는 객체(object)여야 합니다. (현재: {type(parsed).__name__})",
                "details": [],
            }

        validated = validate_processor_config(parsed, processor_type)
        return validated, None

    except ValidationError as exc:
        return None, format_friendly_error(exc, f"{processor_type} processor config")
    except Exception as exc:
        return None, {
            "success": False,
            "error_type": "unexpected_error",
            "message": f"예상치 못한 오류가 발생했습니다: {str(exc)}",
            "details": [],
        }


def safe_validate_cognitive_pipeline(
    pipeline_data: Any,
) -> tuple[CognitivePipelineSchema | None, dict[str, Any] | None]:
    """AIInstance.cognitive_pipeline를 안전하게 검증합니다."""
    try:
        parsed = auto_parse_json(pipeline_data)

        if not isinstance(parsed, dict):
            return None, {
                "success": False,
                "error_type": "type_error",
                "message": f"cognitive_pipeline은 객체(object)여야 합니다. (현재: {type(parsed).__name__})",
                "details": [],
            }

        validated = validate_cognitive_pipeline(parsed)
        return validated, None

    except ValidationError as exc:
        return None, format_friendly_error(exc, "cognitive pipeline")
    except Exception as exc:
        return None, {
            "success": False,
            "error_type": "unexpected_error",
            "message": f"예상치 못한 오류가 발생했습니다: {str(exc)}",
            "details": [],
        }


__all__ = ["safe_validate_processor_config", "safe_validate_cognitive_pipeline"]

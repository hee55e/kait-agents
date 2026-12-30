"""System One execution config; API validation belongs to L5."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .config_models import BaseProcessorConfig


class SystemOneLoopPolicy(BaseModel):
    """Tool-loop decision policy. Thresholds are loop policy, never provider validation."""

    model_config = ConfigDict(extra="forbid")

    max_steps: int = Field(default=20, ge=1, le=200)
    # Idle operations (x-kait-choice-actions ``idle``, e.g. waiting for the other
    # player) have their own budget and never count as steps or stalls.
    max_idle_steps: int = Field(default=60, ge=0, le=2000)
    confidence_floor: float = Field(default=0.8, ge=0, le=1)
    done_threshold: float = Field(default=0.8, ge=0, le=1)
    progress_threshold: float = Field(default=0.5, ge=0, le=1)
    stall_limit: int = Field(default=3, ge=1, le=50)


class SystemOneProcessorConfig(BaseProcessorConfig):
    model_config = ConfigDict(extra="forbid", use_enum_values=True, hide_input_in_errors=True)

    provider: Literal["typesafe"] = "typesafe"
    model: str = Field(default="jev-latest", min_length=1)
    connector_id: Literal["typesafe"] = "typesafe"
    # evaluate: one TypeSafe call with configured questions (single-shot).
    # tool_loop: questions are compiled per tick from the processor's bound tools.
    execution_strategy: Literal["evaluate", "tool_loop"] = "evaluate"
    questions: dict[str, dict[str, Any]] | None = None
    loop: SystemOneLoopPolicy | None = None
    state_source: Literal["input", "override"] = "input"
    state: str | dict[str, Any] | list[Any] | None = None
    timeout: int = Field(default=60, gt=0, le=60)
    max_retries: Literal[0] = 0
    error_handling: Literal["return_error", "stop"] = "return_error"

    @model_validator(mode="after")
    def validate_evaluation(self) -> "SystemOneProcessorConfig":
        from kait_os_main.core.system_one_direct.contracts import SystemOneRequest

        if self.state_source == "override" and self.state is None:
            raise ValueError("state_source='override' requires state")
        if self.state_source == "input" and self.state is not None:
            raise ValueError("state requires explicit state_source='override'")
        if self.execution_strategy == "tool_loop":
            if self.questions:
                raise ValueError("tool_loop compiles its questions from bound tools; remove questions")
            return self
        if self.loop is not None:
            raise ValueError("loop policy applies only to execution_strategy='tool_loop'")
        if not self.questions:
            raise ValueError("execution_strategy='evaluate' requires at least one question")
        # Validate question/state JSON using the provider contract, not a second
        # subtly different copy. Keep the keyed JSON map in persisted config so
        # exclude_none serialization cannot delete null Choice descriptions.
        SystemOneRequest(
            state=self.state if self.state_source == "override" else "",
            questions=self.questions,
            model=self.model,
        )
        return self

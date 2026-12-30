"""Canonical System One JSON contracts, shared by provider and processor admission.

Sources: docs.typesafe.ai/api, /primitives/advanced and official typesafe-sdk-python
_core/question_types.py + _core/response_types.py (2026-09-20). The advanced guide permits broader null entries; KAIT intentionally admits the
API-compatible subset: required non-null instructions and non-null Score levels.
This is an integration subset, NOT a claim of upstream rejection. Choice and Noul
rubric nulls are preserved, consistent with the official Python SDK.
No threshold, confidence derivation, coercion, or media decoding belongs here.
"""
from __future__ import annotations

import math
from typing import Annotated, Any, Literal, TypeAlias

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, JsonValue, StrictInt, ValidationError, model_validator

from .errors import SystemOneError


def _json_only(value: Any) -> Any:
    """Reject Python-only/coercible values and nonfinite JSON numbers, without echo."""
    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if type(value) is list:
        for item in value:
            _json_only(item)
        return value
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("JSON object keys must be strings")
            _json_only(item)
        return value
    raise ValueError("Expected finite JSON data")


JSONContent: TypeAlias = Annotated[str | dict[str, JsonValue] | list[JsonValue], BeforeValidator(_json_only)]
EntryType: TypeAlias = JSONContent | None


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, hide_input_in_errors=True)


class NoulCriteria(RequestModel):
    true: EntryType = None
    false: EntryType = None


class ChoiceQuestion(RequestModel):
    type: Literal["choice"]
    instructions: JSONContent
    criteria: dict[str, EntryType] = Field(min_length=1, max_length=255)


class ScoreQuestion(RequestModel):
    type: Literal["score"]
    instructions: JSONContent
    criteria: list[JSONContent] = Field(min_length=2, max_length=10)


class NoulQuestion(RequestModel):
    type: Literal["noul"]
    instructions: JSONContent
    criteria: NoulCriteria | None = None


SystemOneQuestion: TypeAlias = Annotated[ChoiceQuestion | ScoreQuestion | NoulQuestion, Field(discriminator="type")]


class SystemOneRequest(RequestModel):
    state: JSONContent
    questions: dict[str, SystemOneQuestion] = Field(min_length=1)
    model: str = Field(default="jev-latest", min_length=1)

    @model_validator(mode="after")
    def nonblank_model(self) -> SystemOneRequest:
        if not self.model.strip():
            raise ValueError("A model name or alias is required")
        return self

    def to_wire(self) -> dict[str, Any]:
        # exclude_unset retains explicit null and omits absent optional question fields.
        return {**self.model_dump(mode="json", exclude_unset=True), "model": self.model}


def _number(value: Any) -> Any:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("Expected a finite number (not a boolean)")
    return value


Probability: TypeAlias = Annotated[float, BeforeValidator(_number), Field(ge=0, le=1)]
FiniteNumber: TypeAlias = Annotated[float, BeforeValidator(_number)]


class ResponseModel(BaseModel):
    # Unknown provider metadata is preserved by transport's raw return, not invented
    # or discarded by reserializing these validation-only models.
    model_config = ConfigDict(extra="allow", strict=True, allow_inf_nan=False, hide_input_in_errors=True)

    @model_validator(mode="before")
    @classmethod
    def finite_json(cls, value: Any) -> Any:
        return _json_only(value)


class ChoiceAnswer(ResponseModel):
    type: Literal["choice"]
    choice: str
    confidence: Probability
    probabilities: dict[str, Probability] = Field(min_length=1)


class ScoreAnswer(ResponseModel):
    type: Literal["score"]
    score: FiniteNumber
    confidence: Probability
    legend: dict[str, EntryType] = Field(min_length=2, max_length=10)
    probabilities: dict[str, Probability] = Field(min_length=2, max_length=10)


class NoulAnswer(ResponseModel):
    type: Literal["noul"]
    noul: Probability


Answer: TypeAlias = Annotated[ChoiceAnswer | ScoreAnswer | NoulAnswer, Field(discriminator="type")]


class Usage(ResponseModel):
    input_tokens: Annotated[StrictInt, Field(ge=0)]
    output_tokens: Annotated[StrictInt, Field(ge=0)]


class SystemOneResponse(ResponseModel):
    model: str = Field(min_length=1)
    answers: dict[str, Answer] = Field(min_length=1)
    usage: Usage


# Numerical consistency only, never decision/confidence thresholds. Provider docs
# describe distributions as approximately normalized, and the official SDK checks
# neither sums nor scores. jev-1.13.0 reports every probability and score on a
# 0.01 grid (live 2026-09-22: a 255-option Choice summed to 0.99; a 10-level Score
# was 0.03 off its rounded-probability expectation), so each reported term may be
# off by half a step and the admissible error grows with the number of terms.
_REPORTED_STEP = 0.01
_HALF_STEP = _REPORTED_STEP / 2
_FLOAT_SLACK = 1e-9


def _distribution_tolerance(term_count: int) -> float:
    return _HALF_STEP * term_count + _FLOAT_SLACK


def _score_tolerance(level_count: int) -> float:
    # The rounded score itself plus each level's index-weighted probability rounding.
    return _HALF_STEP * (1 + level_count * (level_count - 1) / 2) + _FLOAT_SLACK


def validate_response(payload: object, request: SystemOneRequest) -> SystemOneResponse:
    """Validate identity and numerical contracts without rewriting provider output.

    Errors intentionally contain no payload, question ID, key, header, or raw body.
    """
    # Only static categories may cross the error boundary; never str(exc), loc,
    # question IDs, numeric values or provider content. Acceptance is unchanged.
    reason = "schema"
    try:
        response = SystemOneResponse.model_validate(payload)
        reason = "identity"
        if not response.model.strip() or response.answers.keys() != request.questions.keys():
            raise ValueError("identity mismatch")
        for question_id, question in request.questions.items():
            answer = response.answers[question_id]
            reason = "answer_type"
            if answer.type != question.type:
                raise ValueError("type mismatch")
            if isinstance(answer, NoulAnswer):
                continue
            probabilities = answer.probabilities
            reason = "distribution"
            if not math.isclose(math.fsum(probabilities.values()), 1.0, rel_tol=0, abs_tol=_distribution_tolerance(len(probabilities))):
                raise ValueError("distribution mismatch")
            if isinstance(answer, ChoiceAnswer) and isinstance(question, ChoiceQuestion):
                reason = "choice_identity"
                if probabilities.keys() != question.criteria.keys() or answer.choice not in probabilities:
                    raise ValueError("choice mismatch")
                reason = "choice_maximum"
                # Reported terms are 0.01-grid floats (live: 0.07000000000000001 beside 0.07),
                # so a chosen option may print one step below a near-tie. Reject only choices
                # clearly below the top option; the official SDK does not check this at all.
                if probabilities[answer.choice] < max(probabilities.values()) - _REPORTED_STEP - _FLOAT_SLACK:
                    raise ValueError("choice is not a highest probability option")
            elif isinstance(answer, ScoreAnswer) and isinstance(question, ScoreQuestion):
                legend = {str(index): criterion for index, criterion in enumerate(question.criteria)}
                reason = "score_legend"
                if probabilities.keys() != legend.keys() or answer.legend != legend:
                    raise ValueError("score legend mismatch")
                expected = math.fsum(index * probabilities[str(index)] for index in range(len(legend)))
                reason = "score_range"
                if not 0 <= answer.score <= len(legend) - 1:
                    raise ValueError("score out of range")
                reason = "score_consistency"
                if not math.isclose(answer.score, expected, rel_tol=0, abs_tol=_score_tolerance(len(legend))):
                    raise ValueError("score mismatch")
        return response
    except (ValidationError, ValueError, TypeError, OverflowError, RecursionError):
        raise SystemOneError("invalid_response", f"TypeSafe returned an invalid response ({reason}); no result was published.") from None

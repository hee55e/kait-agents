"""
CognitiveSegment Pydantic models.

This module contains only model definitions and type unions.
"""

from __future__ import annotations

import logging
from typing import Literal, TypeAlias, Union

from pydantic import BaseModel, Field, field_validator, model_validator

from kait_os_main.core.common.enums import SegmentType
from kait_os_main.core.common.timestamps import normalize_iso_timestamp, utc_now_iso

SegmentStructuredDict: TypeAlias = dict[str, object]
ToolArguments: TypeAlias = SegmentStructuredDict
SegmentPayload: TypeAlias = object
SegmentMetadata: TypeAlias = SegmentStructuredDict
VisualBlockData: TypeAlias = SegmentStructuredDict
PerceptionEntity: TypeAlias = SegmentStructuredDict
BranchResults: TypeAlias = dict[str, SegmentPayload]

logger = logging.getLogger(__name__)


class BaseSegment(BaseModel):
    """Common base model for cognitive segments."""

    type: str = Field(..., description="세그먼트 타입 (SegmentType Enum 값)")
    timestamp: str = Field(default_factory=utc_now_iso, description="ISO 형식 타임스탬프")
    step: int | None = Field(default=None, ge=0, description="파이프라인 스텝 번호")
    processor_name: str | None = Field(default=None, description="프로세서 이름")
    node_id: str | None = Field(default=None, description="노드 ID")

    model_config = {
        "extra": "allow",
        "validate_assignment": True,
    }

    @field_validator("type")
    @classmethod
    def validate_segment_type(cls, value: str) -> str:
        valid_types = {enum_item.value for enum_item in SegmentType}
        if value not in valid_types:
            logger.warning("Unknown segment type: %s. Known types: %s", value, valid_types)
        return value

    @field_validator("timestamp", mode="before")
    @classmethod
    def normalize_timestamp(cls, value: object) -> object:
        return normalize_iso_timestamp(value)


class ContentSegment(BaseSegment):
    """텍스트 콘텐츠 세그먼트."""

    type: Literal["content", "thinking"] = Field(default="content", description="콘텐츠 타입")
    text: str = Field(default="", description="텍스트 콘텐츠")
    isClosed: bool = Field(default=False, description="세그먼트 완료 여부")


class ThinkingSegment(ContentSegment):
    """LLM 추론 과정 세그먼트."""

    type: Literal["thinking"] = "thinking"


class ToolSegment(BaseSegment):
    """도구 호출 세그먼트."""

    type: Literal["tool_call", "native_tool_call", "native_tool_result"] = Field(
        default="tool_call",
        description="도구 세그먼트 타입",
    )
    tool_call_id: str | None = Field(default=None, description="도구 호출 ID")
    tool_name: str | None = Field(default=None, description="도구 이름")
    tool_args: ToolArguments | None = Field(default=None, description="도구 인자")
    result: SegmentPayload | None = Field(default=None, description="도구 실행 결과")
    isExecuting: bool = Field(default=False, description="현재 실행 중")
    isSuccess: bool | None = Field(default=None, description="성공 여부")
    completed: bool = Field(default=False, description="완료 여부")
    error: str | None = Field(default=None, description="에러 메시지")
    iteration: int | None = Field(default=None, ge=0, description="재귀 반복 번호")
    provider: str | None = Field(default=None, description="LLM 프로바이더")
    metadata: SegmentMetadata | None = Field(default=None, description="추가 메타데이터")


class NativeToolSegment(ToolSegment):
    """Provider 네이티브 도구 세그먼트."""

    type: Literal["native_tool_call", "native_tool_result"] = "native_tool_call"
    grounding_metadata: SegmentMetadata | None = Field(
        default=None,
        description="Grounding 메타데이터 (Google Search 등)",
    )


class VisualBlockSegment(BaseSegment):
    """UVIP 시각 블록 세그먼트."""

    type: Literal["visual_block"] = "visual_block"
    component: str = Field(..., description="컴포넌트 이름")
    component_version: str = Field(default="1.0", description="컴포넌트 버전")
    schema_version: str = Field(default="1.0", description="UVIP 스키마 버전")
    title: str | None = Field(default=None, description="UI 헤더")
    interactive: bool = Field(default=True, description="사용자 조작 가능")
    data: VisualBlockData | None = Field(default=None, description="인라인 데이터")
    data_ref: VisualBlockData | None = Field(default=None, description="외부 데이터 참조")

    @model_validator(mode="after")
    def validate_data_exclusivity(self) -> VisualBlockSegment:
        if self.data is not None and self.data_ref is not None:
            raise ValueError("VisualBlock cannot have both 'data' and 'data_ref'")
        if self.data is None and self.data_ref is None:
            raise ValueError("VisualBlock must have either 'data' or 'data_ref'")
        return self


class MediaGenerationSegment(BaseSegment):
    """미디어 생성 세그먼트 (이미지, 오디오, 비디오)."""

    type: Literal["image_generation", "audio_generation", "video_generation"] = Field(
        ...,
        description="미디어 생성 타입",
    )
    content: SegmentPayload | None = Field(default=None, description="미디어 콘텐츠")
    media_type: str | None = Field(default=None, description="MIME 타입")
    url: str | None = Field(default=None, description="미디어 URL")
    width: int | None = Field(default=None, ge=0, description="너비 (px)")
    height: int | None = Field(default=None, ge=0, description="높이 (px)")
    duration: float | None = Field(default=None, ge=0, description="길이 (초)")


class ImageGenerationSegment(MediaGenerationSegment):
    """이미지 생성 세그먼트."""

    type: Literal["image_generation"] = "image_generation"


class AudioGenerationSegment(MediaGenerationSegment):
    """오디오 생성 세그먼트."""

    type: Literal["audio_generation"] = "audio_generation"


class VideoGenerationSegment(MediaGenerationSegment):
    """비디오 생성 세그먼트."""

    type: Literal["video_generation"] = "video_generation"


class PerceptionLogSegment(BaseSegment):
    """인지 상태 로그 세그먼트."""

    type: Literal["perception_log"] = "perception_log"
    perception_data: SegmentMetadata | None = Field(default=None, description="인지 분석 데이터")
    intent: str | None = Field(default=None, description="분석된 의도")
    entities: list[PerceptionEntity] | None = Field(default=None, description="추출된 엔티티")


class HITLInputSegment(BaseSegment):
    """Human-in-the-Loop 입력/승인 세그먼트 (canonical: hitl_input)."""

    type: Literal["hitl_input"] = "hitl_input"
    request_id: str = Field(..., description="HITL 요청 ID")
    input_type: Literal["text", "choice", "approval"] = Field(default="text", description="입력 타입")
    prompt: str | None = Field(default=None, description="사용자 프롬프트")
    choices: list[str] | None = Field(default=None, description="선택지 목록")
    default_value: str | None = Field(default=None, description="기본값")
    timeout: int | None = Field(default=None, ge=0, description="타임아웃 (초)")


class ProcessorStartSegment(BaseSegment):
    """프로세서 실행 시작 알림 세그먼트."""

    type: Literal["processor_start"] = "processor_start"
    processor_id: str | None = Field(default=None, description="프로세서 ID")
    processor_type: str | None = Field(default=None, description="프로세서 타입")


class ErrorSegment(BaseSegment):
    """에러 세그먼트."""

    type: Literal["error"] = "error"
    error_code: str | None = Field(default=None, description="에러 코드")
    error_message: str = Field(..., description="에러 메시지")
    error_type: str | None = Field(default=None, description="에러 타입")
    traceback: str | None = Field(default=None, description="스택 트레이스")
    recoverable: bool = Field(default=False, description="복구 가능 여부")


class MergeResultSegment(BaseSegment):
    """병렬 브랜치 병합 결과 세그먼트."""

    type: Literal["merge_result"] = "merge_result"
    branch_results: BranchResults | None = Field(default=None, description="브랜치별 결과")
    merge_strategy: str | None = Field(default=None, description="병합 전략")
    merged_output: SegmentPayload | None = Field(default=None, description="병합된 출력")


CognitiveSegment = Union[
    ContentSegment,
    ThinkingSegment,
    ToolSegment,
    NativeToolSegment,
    VisualBlockSegment,
    ImageGenerationSegment,
    AudioGenerationSegment,
    VideoGenerationSegment,
    PerceptionLogSegment,
    HITLInputSegment,
    ProcessorStartSegment,
    ErrorSegment,
    MergeResultSegment,
    BaseSegment,
]

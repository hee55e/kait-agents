"""
ProcessorBuilder implementation for KAIT SDK.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from kait_os_main.kait_sdk.exceptions import ValidationError
from kait_os_main.kait_sdk.models import ProcessorUnitCreate

logger = logging.getLogger(__name__)


class ProcessorBuilder:
    """
    ProcessorUnit을 쉽게 생성하는 빌더

    Examples:
        >>> builder = ProcessorBuilder("llm")
        >>> builder.set_name("GPT-4 Summarizer")
        >>> builder.set_model("gpt-4")
        >>> builder.set_temperature(0.7)
        >>> builder.add_tool("web_search")
        >>> processor = builder.build()
    """

    def __init__(self, processor_type: str):
        """
        ProcessorBuilder 초기화

        Args:
            processor_type: 프로세서 타입 (llm, utcp, chain, custom 등)
        """
        self.processor_type = processor_type
        self.name: str | None = None
        self.description: str | None = None
        self.config: dict[str, Any] = {}
        self.perception_config: dict[str, Any] | None = None
        self.perception_pipeline: list[UUID] = []
        self.allowed_tools: list[str] = []
        self.exclude_from_final_context: bool = False

    def set_name(self, name: str) -> "ProcessorBuilder":
        """
        프로세서 이름 설정

        Args:
            name: 프로세서 이름

        Returns:
            self (체이닝 지원)
        """
        self.name = name
        return self

    def set_description(self, description: str) -> "ProcessorBuilder":
        """
        프로세서 설명 설정

        Args:
            description: 설명

        Returns:
            self (체이닝 지원)
        """
        self.description = description
        return self

    def set_config(self, key: str, value: Any) -> "ProcessorBuilder":
        """
        설정 값 설정

        Args:
            key: 설정 키
            value: 설정 값

        Returns:
            self (체이닝 지원)
        """
        self.config[key] = value
        return self

    def set_model(self, model: str) -> "ProcessorBuilder":
        """
        LLM 모델 설정 (llm 타입 전용)

        Args:
            model: 모델 이름 (예: gpt-4, claude-3-opus)

        Returns:
            self (체이닝 지원)
        """
        self.config["model"] = model
        return self

    def set_provider(self, provider: str) -> "ProcessorBuilder":
        """
        LLM 프로바이더 설정 (llm 타입 전용)

        Args:
            provider: 프로바이더 (openai, anthropic, google, custom)

        Returns:
            self (체이닝 지원)
        """
        self.config["provider"] = provider
        return self

    def set_temperature(self, temperature: float) -> "ProcessorBuilder":
        """
        Temperature 설정 (llm 타입 전용)

        Args:
            temperature: 온도 (0.0 ~ 2.0)

        Returns:
            self (체이닝 지원)
        """
        self.config["temperature"] = temperature
        return self

    def set_max_tokens(self, max_tokens: int) -> "ProcessorBuilder":
        """
        Max tokens 설정 (llm 타입 전용)

        Args:
            max_tokens: 최대 토큰 수

        Returns:
            self (체이닝 지원)
        """
        self.config["max_tokens"] = max_tokens
        return self

    def set_system_prompt(self, system_prompt: str) -> "ProcessorBuilder":
        """
        시스템 프롬프트 설정 (llm 타입 전용)

        Args:
            system_prompt: 시스템 프롬프트

        Returns:
            self (체이닝 지원)
        """
        self.config["system_prompt"] = system_prompt
        return self

    def add_tool(self, tool_name: str) -> "ProcessorBuilder":
        """
        허용된 도구 추가

        Args:
            tool_name: 도구 이름 (예: web_search, code_executor)

        Returns:
            self (체이닝 지원)
        """
        if tool_name not in self.allowed_tools:
            self.allowed_tools.append(tool_name)
        return self

    def add_tools(self, tool_names: list[str]) -> "ProcessorBuilder":
        """
        여러 도구 추가

        Args:
            tool_names: 도구 이름 리스트

        Returns:
            self (체이닝 지원)
        """
        for tool_name in tool_names:
            self.add_tool(tool_name)
        return self

    def set_perception_pipeline(
        self,
        filter_ids: list[UUID | str],
    ) -> "ProcessorBuilder":
        """
        컨텍스트 필터 파이프라인 설정

        Args:
            filter_ids: 필터 ID 리스트

        Returns:
            self (체이닝 지원)
        """
        self.perception_pipeline = [UUID(fid) if isinstance(fid, str) else fid for fid in filter_ids]
        return self

    def set_perception_config(self, config: dict[str, Any]) -> "ProcessorBuilder":
        """
        Perception 설정

        Args:
            config: 설정 딕셔너리

        Returns:
            self (체이닝 지원)
        """
        self.perception_config = config
        return self

    def exclude_from_final_context(self, exclude: bool = True) -> "ProcessorBuilder":
        """
        최종 컨텍스트 제외 여부 설정

        Args:
            exclude: True면 최종 응답 컨텍스트에서 제외

        Returns:
            self (체이닝 지원)
        """
        self.exclude_from_final_context = exclude
        return self

    def build(self) -> ProcessorUnitCreate:
        """
        ProcessorUnitCreate 객체 생성

        Returns:
            ProcessorUnitCreate 객체

        Raises:
            ValidationError: 필수 필드 누락
        """
        if not self.name:
            raise ValidationError("Processor name is required")

        processor = ProcessorUnitCreate(
            name=self.name,
            description=self.description,
            processor_type=self.processor_type,
            config=self.config,
            perception_config=self.perception_config,
            perception_pipeline=self.perception_pipeline,
            allowed_tools=self.allowed_tools,
            exclude_from_final_context=self.exclude_from_final_context,
        )

        logger.info(f"Built processor: {self.name} ({self.processor_type})")
        return processor

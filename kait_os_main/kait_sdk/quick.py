"""
KAIT SDK - Quick Create 모듈

"딸깍" 한 번에 프로세서와 AI를 생성하는 원클릭 API
"""

from typing import Any
from uuid import UUID

from kait_os_main.kait_sdk.builders_graph import GraphBuilder
from kait_os_main.kait_sdk.models import (
    AIInstance,
    AIInstanceCreate,
    ProcessorUnit,
    ProcessorUnitCreate,
)


class QuickCreateMixin:
    """원클릭 생성 믹스인 - KAITClient에 통합"""

    async def quick_create_llm_processor(
        self,
        name: str,
        provider: str,
        model: str,
        description: str = "",
        temperature: float | None = None,
        max_tokens: int | None = None,
        system_prompt: str | None = None,
        tools: list | None = None,
        enable_tool_recursion: bool | None = None,
        max_iterations: int | None = None,
        multimodal: bool | None = None,
        **extra_config,
    ) -> ProcessorUnit:
        """
        LLM 프로세서를 한 번에 생성 (Manifest 기반 자동 완성)

        Args:
            name: 프로세서 이름
            provider: 프로바이더 (anthropic, openai, google, custom)
            model: 모델명 (claude-3-opus-20240229, gpt-4o, gemini-1.5-pro)
            description: 설명
            temperature: 샘플링 온도 (0~2)
            max_tokens: 최대 토큰 수
            system_prompt: 시스템 프롬프트
            tools: UTCP 도구 패턴 리스트
            enable_tool_recursion: 도구 재귀 활성화
            max_iterations: 최대 반복 횟수
            multimodal: 멀티모달 입력 활성화
            **extra_config: 추가 설정

        Returns:
            생성된 ProcessorUnit

        Example:
            >>> processor = await client.quick_create_llm_processor(
            ...     "Claude Opus",
            ...     provider="anthropic",
            ...     model="claude-3-opus-20240229",
            ...     temperature=0.7,
            ...     system_prompt="You are a helpful AI assistant."
            ... )
        """
        # Manifest 자동 로드
        manifest = await self.processors.get_type_manifest("llm")

        # 사용자 입력 취합
        user_config = {
            "provider": provider,
            "model": model,
        }

        if temperature is not None:
            user_config["temperature"] = temperature
        if max_tokens is not None:
            user_config["max_tokens"] = max_tokens
        if system_prompt is not None:
            user_config["system_prompt"] = system_prompt
        if tools is not None:
            user_config["tools"] = tools
        if enable_tool_recursion is not None:
            user_config["enable_tool_recursion"] = enable_tool_recursion
        if max_iterations is not None:
            user_config["max_iterations"] = max_iterations
        if multimodal is not None:
            user_config["multimodal"] = multimodal

        user_config.update(extra_config)

        # Config 자동 구성 (기본값 적용)
        config = self._build_config_from_manifest(manifest, user_config)

        # 프로세서 생성
        return await self.processors.create(
            ProcessorUnitCreate(
                name=name,
                description=description,
                processor_type="llm",
                config=config,
            )
        )

    async def quick_create_ai(
        self, name: str, processor_type: str, description: str = "", profile_image_url: str = "", **processor_config
    ) -> AIInstance:
        """
        프로세서와 AI를 한 번에 생성 (단일 노드 그래프)

        Args:
            name: AI 이름
            processor_type: 프로세서 타입 (llm, utcp, chain, custom, etc.)
            description: AI 설명
            profile_image_url: 프로필 이미지 URL
            **processor_config: 프로세서 설정 (quick_create_llm_processor와 동일)

        Returns:
            생성된 AIInstance

        Example:
            >>> ai = await client.quick_create_ai(
            ...     "ChatGPT Clone",
            ...     processor_type="llm",
            ...     provider="openai",
            ...     model="gpt-4o",
            ...     temperature=0.8
            ... )
        """
        # 1. 프로세서 생성
        if processor_type == "llm":
            processor = await self.quick_create_llm_processor(f"{name} Processor", **processor_config)
        else:
            # 다른 타입도 범용 지원
            manifest = await self.processors.get_type_manifest(processor_type)
            config = self._build_config_from_manifest(manifest, processor_config)

            processor = await self.processors.create(
                ProcessorUnitCreate(
                    name=f"{name} Processor",
                    processor_type=processor_type,
                    config=config,
                )
            )

        # 2. 단일 노드 그래프 생성 (정본 GraphBuilder 경유 — 서버 CognitivePipelineSchema 계약)
        graph = self._single_node_graph(processor.processor_id)

        # 3. AI 인스턴스 생성
        return await self.ai_instances.create(
            AIInstanceCreate(
                name=name,
                description=description,
                profile_image_url=profile_image_url,
                cognitive_pipeline=graph,
            )
        )

    async def quick_create_ai_with_processor(
        self,
        ai_name: str,
        processor_id: UUID,
        description: str = "",
        profile_image_url: str = "",
    ) -> AIInstance:
        """
        기존 프로세서로 AI 생성 (단일 노드 그래프)

        Args:
            ai_name: AI 이름
            processor_id: 기존 프로세서 ID
            description: AI 설명
            profile_image_url: 프로필 이미지 URL

        Returns:
            생성된 AIInstance

        Example:
            >>> ai = await client.quick_create_ai_with_processor(
            ...     "My Bot",
            ...     processor_id=existing_processor.processor_id
            ... )
        """
        graph = self._single_node_graph(processor_id)

        return await self.ai_instances.create(
            AIInstanceCreate(
                name=ai_name,
                description=description,
                profile_image_url=profile_image_url,
                cognitive_pipeline=graph,
            )
        )

    @staticmethod
    def _single_node_graph(processor_id: Any) -> dict[str, Any]:
        """서버 `CognitivePipelineSchema`가 요구하는 정본 형태의 단일 노드 그래프.

        `nodes`는 노드 id를 키로 하는 dict, 진입점은 최상위 `entry_node_id`다.
        (과거 quick-create는 `nodes`를 리스트로 만들고 진입점을
        `metadata.entry_node`에 넣어 서버 검증에서 400을 받았다.)
        """
        builder = GraphBuilder()
        builder.add_processor_node("main", processor_id)
        builder.set_entry_point("main")
        return builder.build()

    def _build_config_from_manifest(self, manifest: dict[str, Any], user_config: dict[str, Any]) -> dict[str, Any]:
        """
        Manifest와 사용자 입력을 기반으로 완전한 Config 생성

        - 필수 필드 검증
        - 기본값 자동 적용
        - 타입 변환

        Args:
            manifest: 프로세서 타입의 Manifest
            user_config: 사용자가 제공한 설정

        Returns:
            완성된 Config

        Raises:
            ValueError: 필수 필드가 누락된 경우
        """
        schema = manifest.get("config_schema", {})
        properties = schema.get("properties", {})
        required = schema.get("required", [])

        config = {}

        # 모든 property 순회
        for key, prop_schema in properties.items():
            # 사용자가 제공한 값 우선
            if key in user_config:
                config[key] = user_config[key]
            # 기본값 사용
            elif "default" in prop_schema:
                config[key] = prop_schema["default"]
            # 필수인데 없으면 에러
            elif key in required:
                raise ValueError(f"필수 설정 '{key}'가 누락되었습니다. '{key}' 값을 제공하거나 Manifest를 확인하세요.")

        return config

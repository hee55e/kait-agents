"""
KAIT SDK - Presets 모듈

자주 사용되는 프로세서 설정을 프리셋으로 제공
"""

from typing import Any

from kait_os_main.kait_sdk.models import AIInstance, AIInstanceCreate, ProcessorUnit, ProcessorUnitCreate

# 프리셋 정의
# max_iterations는 기본값 0(무제한)을 사용하며, 필요시 개별 설정 가능
# 환경변수 EXECUTOR_MAX_ITERATIONS로 글로벌 설정 가능
PRESETS: dict[str, dict[str, Any]] = {
    # GPT-5.6 성능 순서: Sol > Terra > Luna
    "gpt-5.6-sol": {
        "processor_type": "llm",
        "description": "GPT-5.6 Sol - 최고 성능. 복잡한 전문·코딩·도구 중심 작업용",
        "config": {
            "provider": "openai",
            "model": "gpt-5.6-sol",
            "enable_tool_recursion": True,
            "multimodal": True,
        },
    },
    "gpt-5.6-terra": {
        "processor_type": "llm",
        "description": "GPT-5.6 Terra - 중간 성능. 품질과 효율의 균형이 필요한 범용 작업용",
        "config": {
            "provider": "openai",
            "model": "gpt-5.6-terra",
            "enable_tool_recursion": True,
            "multimodal": True,
        },
    },
    "gpt-5.6-luna": {
        "processor_type": "llm",
        "description": "GPT-5.6 Luna - 경량 모델. 빠른 응답과 고볼륨 작업용",
        "config": {
            "provider": "openai",
            "model": "gpt-5.6-luna",
            "enable_tool_recursion": True,
            "multimodal": True,
        },
    },
}


class PresetMixin:
    """프리셋 기반 생성 믹스인 - KAITClient에 통합"""

    @staticmethod
    def list_presets() -> dict[str, str]:
        """
        사용 가능한 프리셋 목록 조회

        Returns:
            {preset_name: description} 딕셔너리

        Example:
            >>> presets = client.list_presets()
            >>> for name, desc in presets.items():
            ...     print(f"{name}: {desc}")
        """
        return {name: info["description"] for name, info in PRESETS.items()}

    @staticmethod
    def get_preset_info(preset_name: str) -> dict[str, Any]:
        """
        프리셋의 상세 정보 조회

        Args:
            preset_name: 프리셋 이름

        Returns:
            프리셋 정보 (processor_type, config 등)

        Raises:
            ValueError: 프리셋을 찾을 수 없는 경우

        Example:
            >>> info = client.get_preset_info("gpt-5.6-sol")
            >>> print(info["config"]["model"])
        """
        if preset_name not in PRESETS:
            available = ", ".join(PRESETS.keys())
            raise ValueError(f"프리셋 '{preset_name}'을 찾을 수 없습니다. 사용 가능한 프리셋: {available}")
        return PRESETS[preset_name].copy()

    async def create_from_preset(
        self, preset_name: str, name: str, description: str = "", **overrides
    ) -> ProcessorUnit:
        """
        프리셋으로 프로세서 생성 (설정 오버라이드 가능)

        Args:
            preset_name: 프리셋 이름
            name: 프로세서 이름
            description: 프로세서 설명
            **overrides: 프리셋 설정 오버라이드

        Returns:
            생성된 ProcessorUnit

        Example:
            >>> # 프리셋 그대로 사용
            >>> processor = await client.create_from_preset(
            ...     "gpt-5.6-sol",
            ...     "My Assistant"
            ... )
            >>>
            >>> # 일부 설정 오버라이드
            >>> processor = await client.create_from_preset(
            ...     "gpt-5.6-terra",
            ...     "Custom Assistant",
            ...     temperature=0.9,
            ...     system_prompt="You are a creative writer."
            ... )
        """
        preset = self.get_preset_info(preset_name)

        # Config 복사 및 오버라이드 적용
        config = preset["config"].copy()
        config.update(overrides)

        # 설명이 없으면 프리셋 설명 사용
        if not description:
            description = preset["description"]

        return await self.processors.create(
            ProcessorUnitCreate(
                name=name,
                description=description,
                processor_type=preset["processor_type"],
                config=config,
            )
        )

    async def quick_ai_from_preset(
        self, preset_name: str, ai_name: str, description: str = "", profile_image_url: str = "", **overrides
    ) -> AIInstance:
        """
        프리셋으로 AI 생성 (프로세서 + AI 인스턴스)

        Args:
            preset_name: 프리셋 이름
            ai_name: AI 이름
            description: AI 설명
            profile_image_url: 프로필 이미지 URL
            **overrides: 프로세서 설정 오버라이드

        Returns:
            생성된 AIInstance

        Example:
            >>> # 딸깍! 가장 간단한 방법
            >>> ai = await client.quick_ai_from_preset(
            ...     "gpt-5.6-sol",
            ...     "My Assistant"
            ... )
            >>>
            >>> # 커스터마이징
            >>> ai = await client.quick_ai_from_preset(
            ...     "gpt-5.6-terra",
            ...     "Research Bot",
            ...     description="Advanced research assistant",
            ...     temperature=0.6
            ... )
        """
        # 1. 프로세서 생성
        processor = await self.create_from_preset(preset_name, f"{ai_name} Processor", **overrides)

        # 2. 단일 노드 그래프 생성
        graph = {
            "nodes": [
                {
                    "id": "main",
                    "processor_id": str(processor.processor_id),
                    "type": "processor",
                }
            ],
            "edges": [],
            "metadata": {"entry_node": "main"},
        }

        # 3. AI 생성 (설명이 없으면 프리셋 설명 사용)
        if not description:
            preset_info = self.get_preset_info(preset_name)
            description = preset_info["description"]

        return await self.ai_instances.create(
            AIInstanceCreate(
                name=ai_name,
                description=description,
                profile_image_url=profile_image_url,
                cognitive_pipeline=graph,
            )
        )

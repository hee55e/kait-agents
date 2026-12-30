"""
KAIT SDK - One-Click Usage Examples (딸깍!)

이 파일은 KAIT SDK의 "한 번 클릭" 기능을 보여줍니다.
프로세서와 AI를 최소한의 코드로 생성할 수 있습니다.
"""

import asyncio
import os
import sys
from pathlib import Path

# Add parent directory to path
parent_path = Path(__file__).parent.parent.parent
if str(parent_path) not in sys.path:
    sys.path.insert(0, str(parent_path))

from kait_sdk import KAITClient


def _client_auth_kwargs() -> dict[str, str]:
    """환경변수 기반 인증 정보 로드 (core API: JWT 기반)."""
    base_url = os.getenv("KAIT_BASE_URL", "http://localhost:8000")

    token = os.getenv("KAIT_TOKEN")
    if token:
        return {"base_url": base_url, "token": token}

    email = os.getenv("KAIT_EMAIL")
    password = os.getenv("KAIT_PASSWORD")
    if email and password:
        return {"base_url": base_url, "email": email, "password": password}

    api_key = os.getenv("KAIT_API_KEY")
    if api_key:
        raise RuntimeError(
            "KAIT_API_KEY is for OpenAI-compatible /v1 endpoints. "
            "This example uses core APIs, so set KAIT_TOKEN or KAIT_EMAIL/KAIT_PASSWORD."
        )

    raise RuntimeError(
        "Missing auth config. Set KAIT_TOKEN or both KAIT_EMAIL and KAIT_PASSWORD."
    )


async def example_1_simplest():
    """
    가장 간단한 방법: 프리셋으로 AI 생성 (딸깍!)

    한 줄로 완전한 AI 생성!
    """
    print("\n" + "=" * 60)
    print("Example 1: Simplest - Create AI from Preset")
    print("=" * 60)

    async with KAITClient(**_client_auth_kwargs()) as client:
        # 딸깍! 한 줄로 AI 생성
        ai = await client.quick_ai_from_preset(preset_name="gpt-5.6-sol", ai_name="My Assistant")

        print(f"✓ Created: {ai.name}")
        print(f"  ID: {ai.ai_instance_id}")
        print("  Ready to chat!")

        # Chat
        async for event in client.conversation.stream(ai.ai_instance_id, "Tell me a joke"):
            if event.event == "content_block":
                print(event.data, end="", flush=True)

        print("\n")

        # Cleanup
        await client.ai_instances.delete(ai.ai_instance_id)


async def example_2_with_customization():
    """
    프리셋 + 커스터마이징

    프리셋을 기반으로 일부 설정만 변경
    """
    print("\n" + "=" * 60)
    print("Example 2: Preset with Customization")
    print("=" * 60)

    async with KAITClient(**_client_auth_kwargs()) as client:
        # 프리셋 기반으로 생성하되 temperature와 max_tokens 변경
        ai = await client.quick_ai_from_preset(
            preset_name="gpt-5.6-terra",
            ai_name="Custom GPT-5.6 Terra",
            temperature=0.9,  # Override
            max_tokens=8000,  # Override
            system_prompt="You are a creative writer.",  # Add custom
        )

        print(f"✓ Created: {ai.name}")
        print("  Custom settings applied")

        # Cleanup
        await client.ai_instances.delete(ai.ai_instance_id)


async def example_3_quick_create():
    """
    Quick create: 프로세서 타입 지정하여 생성

    프리셋을 사용하지 않고 직접 설정
    """
    print("\n" + "=" * 60)
    print("Example 3: Quick Create with Direct Config")
    print("=" * 60)

    async with KAITClient(**_client_auth_kwargs()) as client:
        # 프로세서 타입과 설정을 직접 지정
        ai = await client.quick_create_ai(
            name="My Custom AI",
            processor_type="llm",
            description="Custom configured AI",
            provider="openai",
            model="gpt-5.6-terra",
            temperature=0.5,
            max_tokens=2048,
        )

        print(f"✓ Created: {ai.name}")
        print(f"  {ai.description}")

        # Cleanup
        await client.ai_instances.delete(ai.ai_instance_id)


async def example_4_processor_only():
    """
    프로세서만 생성

    AI 없이 프로세서만 필요한 경우
    """
    print("\n" + "=" * 60)
    print("Example 4: Create Processor Only")
    print("=" * 60)

    async with KAITClient(**_client_auth_kwargs()) as client:
        # LLM 프로세서만 생성
        processor = await client.quick_create_llm_processor(
            name="Standalone LLM", provider="openai", model="gpt-5.6-luna", temperature=0.7
        )

        print(f"✓ Created processor: {processor.name}")
        print(f"  ID: {processor.processor_id}")
        print(f"  Type: {processor.processor_type}")

        # Cleanup
        await client.processors.delete(processor.processor_id)


async def example_5_list_presets():
    """
    사용 가능한 프리셋 목록 확인
    """
    print("\n" + "=" * 60)
    print("Example 5: List Available Presets")
    print("=" * 60)

    async with KAITClient(**_client_auth_kwargs()) as client:
        # 프리셋 목록
        presets = client.list_presets()

        print(f"Available presets ({len(presets)}):\n")
        for name, description in presets.items():
            print(f"  • {name}")
            print(f"    {description}")

        # 특정 프리셋 상세 정보
        print("\n" + "-" * 60)
        print("Detailed info for 'gpt-5.6-sol':")
        info = client.get_preset_info("gpt-5.6-sol")
        print(f"  Provider: {info['config']['provider']}")
        print(f"  Model: {info['config']['model']}")
        print(f"  Tool recursion: {info['config']['enable_tool_recursion']}")
        print(f"  Multimodal: {info['config']['multimodal']}")


async def example_6_comparison():
    """
    비교: 기존 방식 vs One-Click
    """
    print("\n" + "=" * 60)
    print("Example 6: Traditional vs One-Click")
    print("=" * 60)

    async with KAITClient(**_client_auth_kwargs()) as client:
        print("\n[Traditional Way - 4 steps]")
        print("1. Get manifest")
        print("2. Create processor with config")
        print("3. Build graph")
        print("4. Create AI instance")
        print("   → ~20 lines of code")

        print("\n[One-Click Way - 1 step]")
        print("ai = await client.quick_ai_from_preset('gpt-5.6-sol', 'My AI')")
        print("   → 1 line of code ✨")

        # 실제로 One-Click으로 생성
        ai = await client.quick_ai_from_preset("gpt-5.6-sol", "One-Click Demo")
        print(f"\n✓ Created in one click: {ai.name}")

        # Cleanup
        await client.ai_instances.delete(ai.ai_instance_id)


async def main():
    """Run all examples"""
    print("\n")
    print("=" * 60)
    print("KAIT SDK - One-Click Examples (딸깍!)")
    print("=" * 60)

    examples = [
        example_1_simplest,
        example_2_with_customization,
        example_3_quick_create,
        example_4_processor_only,
        example_5_list_presets,
        example_6_comparison,
    ]

    for example in examples:
        try:
            await example()
        except Exception as e:
            print(f"\n✗ Example failed: {e}")

    print("\n" + "=" * 60)
    print("All examples completed!")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())

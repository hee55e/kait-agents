"""
KAIT SDK - Streaming Chat Example

This example demonstrates real-time streaming conversation.
"""

import asyncio

from kait_sdk import KAITClient, ProcessorBuilder, create_simple_graph

from kait_os_main.kait_sdk.models import AIInstanceCreate


async def main():
    # ===== 1. Setup =====
    print("=== Setting up KAIT SDK ===")
    client = KAITClient(base_url="http://localhost:8000")
    await client.login("user@example.com", "password123")

    # Create a simple AI
    processor = await client.create_processor(
        ProcessorBuilder("llm").set_name("Streaming Assistant").set_model("gpt-4").set_temperature(0.7).build()
    )

    ai_instance = await client.create_ai_instance(
        AIInstanceCreate(
            name="Streaming Bot",
            cognitive_pipeline=create_simple_graph(processor.processor_id),
        )
    )

    print(f"✅ Created AIInstance: {ai_instance.name}")

    # ===== 2. Streaming Conversation =====
    print("\n=== Starting Streaming Chat ===")
    print("User: Tell me a story about a robot learning to paint")
    print("AI: ", end="", flush=True)

    session_id = None

    async for event in client.chat_stream(
        ai_instance_id=ai_instance.ai_instance_id,
        message="Tell me a story about a robot learning to paint",
    ):
        # LLM 토큰 출력 (통합 멀티모달 프로토콜)
        if event.event == "llm_token":
            delta = event.data.get("delta", {})
            delta_type = delta.get("type")

            if delta_type == "text" or not delta_type:
                # 텍스트 토큰
                token = delta.get("text", "") or event.data.get("token", "")
                print(token, end="", flush=True)
            elif delta_type in ("image", "image_url"):
                # 이미지 생성
                print("\n🖼️  [Image generated]", end="", flush=True)
            elif delta_type == "audio":
                # 오디오 생성
                print("\n🎵 [Audio generated]", end="", flush=True)
            elif delta_type == "video":
                # 비디오 생성
                print("\n🎬 [Video generated]", end="", flush=True)

        # Thinking 이벤트 (o1 모델 등)
        elif event.event == "thinking":
            thinking_content = event.data.get("content", "")
            if thinking_content:
                print(f"\n💭 {thinking_content}", flush=True)

        # 도구 호출
        elif event.event == "tool_call":
            tool_name = event.data.get("tool_name", "unknown")
            # 터미널은 접기 불가능하므로 도구 이름만 표시
            print(f"\n🔧 {tool_name}", flush=True)

        # 도구 결과
        elif event.event == "tool_result":
            # 터미널은 접기 불가능하므로 result 표시하지 않음
            pass

        # 프로세서 완료
        elif event.event == "processor_complete":
            processor_name = event.data.get("processor_name", "unknown")
            print(f"\n[✅ Processor '{processor_name}' complete]", end="", flush=True)

        # 파이프라인 완료
        elif event.event == "pipeline_complete":
            session_id = event.data.get("session_id")
            print(f"\n\n✅ Pipeline complete (Session: {session_id})")

        # 에러
        elif event.event == "error":
            error_msg = event.data.get("message", "Unknown error")
            print(f"\n❌ Error: {error_msg}")

    # ===== 3. 대화 기록 조회 =====
    if session_id:
        print("\n=== Conversation History ===")
        history = await client.get_conversation_history(session_id)
        print(f"Retrieved {len(history)} messages")

    # ===== 4. Cleanup =====
    print("\n=== Cleanup ===")
    await client.delete_ai_instance(ai_instance.ai_instance_id)
    await client.delete_processor(processor.processor_id)
    await client.close()
    print("✅ Done")


if __name__ == "__main__":
    asyncio.run(main())

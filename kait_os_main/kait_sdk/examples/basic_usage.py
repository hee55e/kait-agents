"""
KAIT SDK - Basic Usage Example

This example demonstrates:
1. Creating a client and logging in
2. Creating a ProcessorUnit
3. Creating an AIInstance with a simple graph
4. Having a conversation
"""

import asyncio

from kait_sdk import KAITClient, ProcessorBuilder, create_simple_graph


async def main():
    # ===== 1. Client 생성 및 로그인 =====
    print("=== Step 1: Login ===")
    client = KAITClient(base_url="http://localhost:8000")

    # 로그인
    await client.login("user@example.com", "password123")
    print("✅ Logged in successfully")

    # 현재 사용자 정보 확인
    user = await client.get_current_user()
    print(f"Current user: {user.email}")

    # ===== 2. ProcessorUnit 생성 =====
    print("\n=== Step 2: Create ProcessorUnit ===")

    # ProcessorBuilder를 사용하여 LLM 프로세서 생성
    processor_data = (
        ProcessorBuilder("llm")
        .set_name("GPT-4 Assistant")
        .set_description("A helpful AI assistant powered by GPT-4")
        .set_model("gpt-4")
        .set_temperature(0.7)
        .set_max_tokens(1000)
        .add_tool("web_search")
        .build()
    )

    processor = await client.create_processor(processor_data)
    print(f"✅ Created ProcessorUnit: {processor.name}")
    print(f"   - Processor ID: {processor.processor_id}")
    print(f"   - Type: {processor.processor_type}")

    # ===== 3. AIInstance 생성 =====
    print("\n=== Step 3: Create AIInstance ===")

    # 단일 프로세서로 구성된 간단한 그래프 생성
    graph = create_simple_graph(processor.processor_id)

    from kait_os_main.kait_sdk.models import AIInstanceCreate

    ai_instance_data = AIInstanceCreate(
        name="Simple Chat Bot",
        description="A simple chatbot for testing",
        cognitive_pipeline=graph,
    )

    ai_instance = await client.create_ai_instance(ai_instance_data)
    print(f"✅ Created AIInstance: {ai_instance.name}")
    print(f"   - AI Instance ID: {ai_instance.ai_instance_id}")

    # ===== 4. 대화 (비스트리밍) =====
    print("\n=== Step 4: Chat (Non-streaming) ===")

    response = await client.chat(
        ai_instance_id=ai_instance.ai_instance_id,
        message="Hello! Can you introduce yourself?",
    )

    print("User: Hello! Can you introduce yourself?")
    print(f"AI: {response.ai_message}")
    print(f"Session ID: {response.session_id}")

    # ===== 5. 대화 기록 조회 =====
    print("\n=== Step 5: Get Conversation History ===")

    history = await client.get_conversation_history(response.session_id)
    print(f"✅ Retrieved {len(history)} messages")

    for msg in history:
        print(f"   - [{msg.role}]: {msg.content[:50]}...")

    # ===== 6. 정리 =====
    print("\n=== Step 6: Cleanup ===")

    # AIInstance 삭제
    await client.delete_ai_instance(ai_instance.ai_instance_id)
    print(f"✅ Deleted AIInstance: {ai_instance.name}")

    # ProcessorUnit 삭제
    await client.delete_processor(processor.processor_id)
    print(f"✅ Deleted ProcessorUnit: {processor.name}")

    # 클라이언트 종료
    await client.close()
    print("✅ Client closed")


if __name__ == "__main__":
    asyncio.run(main())

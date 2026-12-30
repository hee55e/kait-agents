"""
KAIT SDK - Synchronous Usage Example (for Workbench scripts)

This example demonstrates using SyncKAITClient for synchronous code.
"""

from kait_sdk import ProcessorBuilder, SyncKAITClient, create_simple_graph

from kait_os_main.kait_sdk.models import AIInstanceCreate


def main():
    # ===== 1. Sync Client =====
    print("=== Step 1: Create Sync Client ===")
    client = SyncKAITClient(base_url="http://localhost:8000")

    # 로그인
    client.login("user@example.com", "password123")
    print("✅ Logged in successfully")

    # 현재 사용자
    user = client.get_current_user()
    print(f"Current user: {user.email}")

    # ===== 2. Create Processor =====
    print("\n=== Step 2: Create ProcessorUnit ===")

    processor_data = (
        ProcessorBuilder("llm").set_name("Sync GPT-4 Assistant").set_model("gpt-4").set_temperature(0.7).build()
    )

    processor = client.create_processor(processor_data)
    print(f"✅ Created: {processor.name}")

    # ===== 3. Create AIInstance =====
    print("\n=== Step 3: Create AIInstance ===")

    ai_instance = client.create_ai_instance(
        AIInstanceCreate(
            name="Sync Chat Bot",
            cognitive_pipeline=create_simple_graph(processor.processor_id),
        )
    )
    print(f"✅ Created: {ai_instance.name}")

    # ===== 4. Synchronous Chat =====
    print("\n=== Step 4: Chat ===")

    response = client.chat(
        ai_instance_id=ai_instance.ai_instance_id,
        message="Hello! What can you help me with?",
    )

    print("User: Hello! What can you help me with?")
    print(f"AI: {response.ai_message}")

    # ===== 5. List Resources =====
    print("\n=== Step 5: List Resources ===")

    # List all processors
    processors = client.list_processors()
    print(f"Total processors: {len(processors)}")

    # List all AI instances
    instances = client.list_ai_instances()
    print(f"Total AI instances: {len(instances)}")

    # ===== 6. Cleanup =====
    print("\n=== Step 6: Cleanup ===")

    client.delete_ai_instance(ai_instance.ai_instance_id)
    client.delete_processor(processor.processor_id)
    client.close()

    print("✅ Done")


if __name__ == "__main__":
    main()

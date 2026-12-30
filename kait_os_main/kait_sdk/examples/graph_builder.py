"""
KAIT SDK - Graph Builder Example

This example demonstrates:
1. Creating multiple ProcessorUnits
2. Using GraphBuilder to create a complex graph
3. Different edge types (linear, conditional, parallel)
"""

import asyncio

from kait_sdk import GraphBuilder, KAITClient, ProcessorBuilder

from kait_os_main.kait_sdk.models import AIInstanceCreate


async def main():
    # ===== 1. Client 생성 및 로그인 =====
    print("=== Step 1: Login ===")
    client = KAITClient(base_url="http://localhost:8000")
    await client.login("user@example.com", "password123")
    print("✅ Logged in successfully")

    # ===== 2. 여러 ProcessorUnit 생성 =====
    print("\n=== Step 2: Create Multiple Processors ===")

    # 검색 프로세서
    search_processor = await client.create_processor(
        ProcessorBuilder("tool")
        .set_name("Web Search")
        .set_description("Search the web using UTCP tools")
        .set_config("tool_name", "web_search")
        .build()
    )
    print(f"✅ Created: {search_processor.name}")

    # 요약 프로세서
    summarize_processor = await client.create_processor(
        ProcessorBuilder("llm")
        .set_name("Summarizer")
        .set_description("Summarize search results")
        .set_model("gpt-4")
        .set_temperature(0.3)
        .build()
    )
    print(f"✅ Created: {summarize_processor.name}")

    # 분석 프로세서
    analyze_processor = await client.create_processor(
        ProcessorBuilder("llm")
        .set_name("Analyzer")
        .set_description("Analyze summarized content")
        .set_model("gpt-4")
        .set_temperature(0.5)
        .build()
    )
    print(f"✅ Created: {analyze_processor.name}")

    # ===== 3. GraphBuilder로 복잡한 그래프 구축 =====
    print("\n=== Step 3: Build Complex Graph ===")

    builder = GraphBuilder()

    # 노드 추가
    builder.add_node("search", search_processor.processor_id)
    builder.add_node("summarize", summarize_processor.processor_id)
    builder.add_node("analyze", analyze_processor.processor_id)

    # 선형 엣지: search -> summarize
    builder.add_linear_edge("search", "summarize")

    # 조건부 엣지: summarize -> analyze (조건부)
    builder.add_conditional_edge(
        source="summarize",
        conditions=[
            {
                "condition": {
                    "field": "output.word_count",
                    "operator": ">",
                    "value": 100,
                },
                "target": "analyze",
            }
        ],
        default="analyze",  # 기본적으로 analyze로 이동
    )

    # 진입점 설정
    builder.set_entry_point("search")

    # 그래프 빌드
    graph = builder.build()
    print(f"✅ Built graph with {len(graph['nodes'])} nodes and {len(graph['edges'])} edges")

    # ===== 4. AIInstance 생성 =====
    print("\n=== Step 4: Create AIInstance with Graph ===")

    ai_instance = await client.create_ai_instance(
        AIInstanceCreate(
            name="Search & Analyze Bot",
            description="A bot that searches, summarizes, and analyzes information",
            cognitive_pipeline=graph,
        )
    )
    print(f"✅ Created AIInstance: {ai_instance.name}")

    # ===== 5. 대화 테스트 =====
    print("\n=== Step 5: Test Conversation ===")

    response = await client.chat(
        ai_instance_id=ai_instance.ai_instance_id,
        message="Search for recent AI developments and summarize them",
    )

    print("User: Search for recent AI developments and summarize them")
    print(f"AI: {response.ai_message[:200]}...")

    # ===== 6. 정리 =====
    print("\n=== Step 6: Cleanup ===")

    await client.delete_ai_instance(ai_instance.ai_instance_id)
    await client.delete_processor(search_processor.processor_id)
    await client.delete_processor(summarize_processor.processor_id)
    await client.delete_processor(analyze_processor.processor_id)

    await client.close()
    print("✅ Cleanup complete")


if __name__ == "__main__":
    asyncio.run(main())

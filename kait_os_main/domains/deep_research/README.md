# Gemini Deep Research Domain

This domain implements an autonomous deep research agent inspired by Google's Gemini Deep Research architecture.

## Features

- **Iterative Research Loop**: Plans, Searches, Reads, and Updates findings until the topic is covered.
- **UTCP Integration**: Uses standard Tavily/SerpApi tools via Universal Tool Calling Protocol.
- **State Management**: Python-based processor manages the research plan and findings accumulation.
- **Gemini 3 Powered**: Designed to leverage the large context window of Gemini 3 Flash Preview.

## Workflow: `deep_research.loop`

1.  **Planner**: Decomposes user query into sub-questions.
2.  **Dispatcher**: Pops the next query from the queue.
3.  **Searcher**: Executes web search (Tavily).
4.  **Analyzer**: Summarizes findings and extracts insights.
5.  **Saver**: accumulated findings into the session context.
6.  **Reporter**: Synthesizes a final markdown report.

## Usage

```python
from kait_os_main.core.orchestration.graph.executor import GraphExecutor

# Execute the workflow
executor = GraphExecutor()
async for event in executor.execute_graph(
    pipeline_graph=load_workflow('deep_research.loop'),
    initial_input="Research the future of solid state batteries"
):
    print(event)
```

## Configuration

Set `TAVILY_API_KEY` and `GEMINI_API_KEY` in your `.env` file.

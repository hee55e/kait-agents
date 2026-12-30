import logging
from typing import Any

logger = logging.getLogger(__name__)


class ResearchSession:
    """Simple in-memory session storage for research state."""

    def __init__(self):
        self._sessions = {}

    def get(self, session_id: str) -> dict[str, Any]:
        if session_id not in self._sessions:
            self._sessions[session_id] = {"queries": [], "findings": [], "original_goal": "", "iteration": 0}
        return self._sessions[session_id]


session_store = ResearchSession()


def initialize_research(goal: str, sub_queries: list[str], session_id: str, **kwargs) -> dict[str, Any]:
    """Initialize a research session with a goal and initial queries."""
    state = session_store.get(session_id)
    state["original_goal"] = goal
    state["queries"] = sub_queries
    state["findings"] = []
    state["iteration"] = 0
    return {"status": "initialized", "query_count": len(sub_queries)}


def pop_next_query(session_id: str, **kwargs) -> dict[str, Any]:
    """Get the next query to process."""
    state = session_store.get(session_id)
    queries = state["queries"]

    if not queries:
        return {"status": "empty", "query": None}

    query = queries.pop(0)
    state["iteration"] += 1

    return {"status": "next", "query": query, "remaining": len(queries), "iteration": state["iteration"]}


def add_finding(session_id: str, query: str, content: str, new_queries: list[str] = None, **kwargs) -> dict[str, Any]:
    """Add a research finding and optionally add follow-up queries."""
    state = session_store.get(session_id)

    state["findings"].append({"query": query, "content": content})

    if new_queries:
        # Deduplicate and add
        for q in new_queries:
            if q not in state["queries"]:
                state["queries"].append(q)

    return {
        "status": "updated",
        "total_findings": len(state["findings"]),
        "total_queries_pending": len(state["queries"]),
    }


def get_research_context(session_id: str, **kwargs) -> dict[str, Any]:
    """Get all gathered findings to format the final report."""
    state = session_store.get(session_id)

    # Format context as a single string or structured list
    context_text = f"# Research Goal: {state['original_goal']}\n\n"
    for idx, item in enumerate(state["findings"]):
        context_text += f"## Finding {idx + 1} (Query: {item['query']})\n{item['content']}\n\n"

    return {"goal": state["original_goal"], "context_text": context_text, "finding_count": len(state["findings"])}

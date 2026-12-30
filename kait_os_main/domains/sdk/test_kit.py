import json
import logging
import os
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from kait_os_main.core.orchestration.graph.executor import GraphExecutor

# Import real services
from kait_os_main.services.execution_logs.request_scoped_service import RequestScopedExecutionLog

# Initialize logging
logger = logging.getLogger("DomainTestKit")


@dataclass
class TestResult:
    success: bool
    events: list[dict[str, Any]]
    final_output: Any | None
    error: Exception | None
    trace_id: str


class TraceableTestRunner:
    """
    A unified test runner for KAIT Domains that handles:
    1. Environment setup (loading .env)
    2. Infrastructure mocking (DB, Repos) where possible, utilizing real Processors.
    3. Full traceability (capturing all events, logs, and state changes).
    4. Diagnostic Reporting (debug_report.md).
    """

    def __init__(self, domain_name: str, verbose: bool = True):
        self.domain_name = domain_name
        self.verbose = verbose
        self.events = []
        self._setup_env()

    def _setup_env(self):
        try:
            from kait_os_main.config.bootstrap import load_env

            load_env()
            if not os.getenv("GOOGLE_API_KEY") and not os.getenv("GEMINI_API_KEY"):
                logger.warning("⚠️ No Gemini API Key found in env. LLM calls may fail.")
        except ImportError:
            pass

    def load_workflow(self, workflow_name: str) -> dict[str, Any]:
        """Load a workflow JSON from the domain directory."""
        path = f"kait_os_main/domains/{self.domain_name}/workflows/{workflow_name}.json"
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            raise FileNotFoundError(f"Workflow file not found: {path}")

    async def run_workflow(self, workflow_name: str, initial_input: Any) -> TestResult:
        """
        Execute the workflow with full tracing and generate a debug report.
        """
        trace_id = str(uuid4())
        session_id = str(uuid4())

        if self.verbose:
            print(f"🎬 Starting Workflow: {self.domain_name}.{workflow_name}")
            print(f"🆔 Trace ID: {trace_id}")

        workflow = self.load_workflow(workflow_name)

        # 1. Prepare Graph Structure
        from types import SimpleNamespace

        processor_map = {}
        graph_nodes = {}
        for node_id, node_def in workflow["graph"]["nodes"].items():
            # Convert to object to satisfy ProcessorRouter which expects dot access
            proc_dict = {
                "name": node_def["name"],
                "processor_id": node_id,
                "processor_type": node_def["type"],
                "config": node_def.get("config", {}),
                "type": node_def["type"],
                # Add default attrs expected by router
                "category": "trace_test",
                "description": "trace test mock",
                "allowed_tools": [],
            }
            processor_map[node_id] = SimpleNamespace(**proc_dict)
            graph_nodes[node_id] = {"type": "processor", "processor_id": node_id}

        pipeline_graph = {
            "nodes": graph_nodes,
            "edges": workflow["graph"]["edges"],
            "entry_node_id": workflow["graph"]["entry_node_id"],
        }

        # 2. Services & Mocks
        from kait_os_main.core.context.provider import set_context_builder_instance

        log_service = RequestScopedExecutionLog(session_id=session_id)
        context_builder = self._create_hybrid_context_builder()
        set_context_builder_instance(context_builder)

        class MockProcessorRunner:
            async def run(self, processor, input_data, context):
                # Handle SimpleNamespace or dict
                p_name = getattr(processor, "name", None) or processor.get("name")
                p_type = getattr(processor, "type", None) or processor.get("type")
                config = getattr(processor, "config", {}) or processor.get("config", {})

                # 1. Simulate Planner
                if p_name == "Research Planner":
                    return {"text": '{"queries": ["transformer vs ssm", "mamba architecture"]}'}

                # 2. Simulate Searcher
                elif p_name == "Web Search (Tavily)":
                    return {"results": [{"title": "Mamba", "content": "SSM is linear time..."}]}

                # 3. Simulate Analyzer/Reporter (LLM)
                elif p_type == "llm_node":
                    return {"text": f"Analysis of {str(input_data)[:20]}..."}

                # 4. Execute Scripts (Real Python Code)
                elif p_type == "script_node":
                    code = config.get("code")
                    if code:
                        # Simplified Script Execution for Test
                        try:
                            # We can't easily eval real scripts that depend on precise dynamic state inside a Simple Mock.
                            # BUT, for the Dispatcher logic to work (pop_next_query), we need Real State Manager.
                            if "state_manager" in code:
                                from kait_os_main.domains.deep_research.processors.state_manager import (
                                    add_finding,
                                    get_research_context,
                                    initialize_research,
                                    pop_next_query,
                                )

                                # Hacky dispatch based on code content
                                if "initialize_research" in code:
                                    return initialize_research(
                                        input_data, ["q1", "q2"], context.get("session_id", "test_sess")
                                    )
                                elif "pop_next_query" in code:
                                    return pop_next_query(context.get("session_id", "test_sess"))
                                elif "add_finding" in code:
                                    return add_finding(context.get("session_id", "test_sess"), "q1", "content")
                                elif "get_research_context" in code:
                                    return get_research_context(context.get("session_id", "test_sess"))
                        except Exception as e:
                            print(f"Script Error: {e}")
                            raise e
                    return {"status": "executed"}

                return {"text": "default mock output"}

            async def stream_processor_and_get_logs(self, **kwargs):
                # Fake streamer
                processor = kwargs.get("processor")
                result = await self.run(processor, kwargs.get("input_text"), kwargs.get("pipeline_state", {}))

                yield {"event": "_internal_result", "data": {"output": result, "metadata": {}}}

        processor_runner = MockProcessorRunner()

        executor = GraphExecutor(db=None)

        final_output = None
        error = None

        try:
            async for event in executor.execute_graph(
                pipeline_graph=pipeline_graph,
                processor_map=processor_map,
                initial_input=initial_input,
                context_builder=context_builder,
                processor_runner=processor_runner,
                execution_log_service=log_service,
                session_id=session_id,
                ai_instance_id=uuid4(),
            ):
                self._trace_event(event)

            # Stricter Success Check
            # Check if any node actually completed
            completed_nodes = [
                e["data"]["node_id"]
                for e in self.events
                if e.get("event") == "graph_node_update" and e["data"].get("status") == "completed"
            ]

            if not completed_nodes:
                raise RuntimeError("No nodes completed execution! Graph might be stuck at entry.")

            final_output = f"Executed Nodes: {completed_nodes}"

        except Exception as e:
            error = e
            if self.verbose:
                print(f"❌ Execution Exception: {e}")

        # 3. Generate Report
        self._generate_debug_report(trace_id, workflow_name, error)

        return TestResult(
            success=(error is None), events=self.events, final_output=final_output, error=error, trace_id=trace_id
        )

    def _trace_event(self, event: Any):
        event_dict = event.to_dict() if hasattr(event, "to_dict") else event
        self.events.append(event_dict)

        if not self.verbose:
            return

        evt_type = event_dict.get("event") or event_dict.get("event_type") or "unknown"
        if evt_type == "graph_node_update":
            data = event_dict.get("data", {})
            status = data.get("status")
            node = data.get("node_id")
            icon = "🟢" if status == "completed" else "🟡" if status == "running" else "🔴"
            print(f"{icon} [Node:{node}] {status}")
        elif evt_type == "error":
            print(f"🔴 ERROR: {event_dict.get('message')}")

    def _generate_debug_report(self, trace_id, workflow_name, error):
        """Generates a markdown report overwriting the previous one."""
        filename = "debug_report.md"

        status = "FAILED ❌" if error else "PASSED ✅"

        # Analyze Events
        node_status = {}
        error_logs = []
        for e in self.events:
            evt = e.get("event") or e.get("event_type")
            if evt == "graph_node_update":
                data = e.get("data", {})
                node_status[data.get("node_id")] = data.get("status")
            if evt == "error" or (evt == "graph_node_update" and e["data"].get("status") == "failed"):
                error_logs.append(e)

        with open(filename, "w", encoding="utf-8") as f:
            f.write(f"# Debug Report: {self.domain_name}.{workflow_name}\n\n")
            f.write(f"**Status:** {status}\n\n")
            f.write(f"**Trace ID:** `{trace_id}`\n")
            if error:
                f.write(f"**Root Exception:** `{str(error)}`\n\n")

            f.write("## 1. Node Execution Status\n")
            if not node_status:
                f.write("No nodes executed.\n")
            for node, stat in node_status.items():
                icon = "✅" if stat == "completed" else "⏳" if stat == "running" else "❌"
                f.write(f"- {icon} **{node}**: {stat}\n")

            f.write("\n## 2. Error Logs (Failures)\n")
            if error_logs:
                for err in error_logs:
                    f.write(f"```json\n{json.dumps(err, indent=2)}\n```\n")
            else:
                f.write("No explicit error events captured.\n")

            f.write("\n## 3. Recommended Actions\n")
            if error:
                f.write("- Mock might be missing methods (Check `InMemoryContextBuilder`)\n")
                f.write("- Graph edge logic (Conditional Branch) might be malformed\n")
            elif not node_status:
                f.write("- Entry node ID might be wrong in workflow JSON.\n")

        if self.verbose:
            print(f"📄 Generated {filename}")

    def _create_hybrid_context_builder(self):
        class InMemoryContextBuilder:
            def __init__(self):
                self.state = {}

            async def build(self, *args, **kwargs):
                return {}

            async def build_base_context(self, *args, **kwargs):
                return {}

            async def build_context(self, *args, **kwargs):
                class CtxResponse:
                    final_text_prompt = ""
                    history_messages = []
                    history_metadata = {}
                    user_prompt = kwargs.get("user_prompt")
                    system_prompt = ""

                return CtxResponse()

            def update_context_incrementally(self, *args, **kwargs):
                # Critical for ProcessorNode success
                # Return minimal dict to keep pipeline state happy
                return {"mock_updated": True}

        return InMemoryContextBuilder()

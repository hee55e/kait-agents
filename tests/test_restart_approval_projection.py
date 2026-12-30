from copy import deepcopy
from time import time
from uuid import uuid4

from kait_os_main.services.execution.hitl_runtime_state import (
    _build_registry_hitl_actionability_payload as project,
)


def test_reopened_approval_shows_the_delegation_without_changing_it():
    args = dict(action="delegate", target_ai_id=str(uuid4()),
                instruction="Prepare the web draft.", result_policy="wait")
    pending = dict(token=str(uuid4()), tool_name="ai_network", tool_args=args,
                   tool_call_id="call-1", reason="owner_policy.baseline",
                   risk_level="high", user_id=str(uuid4()), session_id=str(uuid4()),
                   execution_id=str(uuid4()), timeout_seconds=300,
                   interrupt_type="approval", created_at=time())
    snapshot = deepcopy(pending)
    assert project(pending)["skeleton_args"] == args
    assert pending == snapshot
    assert project(dict(pending, tool_args=None)).get("skeleton_args") is None
    assert project(dict(pending, token=None)) is None
    secret = str(uuid4())
    nested = dict(args, config={"password": secret})
    visible = project(dict(pending, tool_args=nested))["skeleton_args"]
    assert secret not in str(visible)
    assert visible["target_ai_id"] == args["target_ai_id"]

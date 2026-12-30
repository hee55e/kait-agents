from __future__ import annotations

import argparse
import json
from typing import Any
from uuid import uuid4

from kait_os_main.services.execution.identity_invariants import (
    ensure_execution_identity_metadata,
    execution_identity_projection_complete,
)


SCENARIOS: list[dict[str, Any]] = [
    {
        "name": "human_missing_all_identity",
        "input_data": {"user_message": "hello", "metadata": {}},
        "origin": "",
        "expected_source": "human_input",
        "expected_origin": "human_input",
    },
    {
        "name": "goal_continuation_missing_actor",
        "input_data": {"source": "goal_continuation", "metadata": {"goal_continue": {"cycle_index": 1}}},
        "origin": "goal_continuation",
        "expected_source": "goal_continuation",
        "expected_origin": "supervisor_injection",
    },
    {
        "name": "worker_fact_terminal_parent_missing_actor",
        "input_data": {"source": "worker_fact_terminal_parent_continuation", "metadata": {"worker_fact": {}}},
        "origin": "worker_fact_terminal_parent_continuation",
        "expected_source": "worker_fact_terminal_parent_continuation",
        "expected_origin": "worker_fact_terminal_parent_continuation",
        "expected_kind": "worker_fact",
    },
    {
        "name": "trigger_missing_projection",
        "input_data": {"source": "trigger", "metadata": {"trigger_id": "runtime-concurrency-health-watchdog"}},
        "origin": "trigger",
        "expected_source": "trigger",
        "expected_origin": "trigger_input",
    },
    {
        "name": "wrong_metadata_user_id_is_corrected_to_db_owner_projection",
        "input_data": {"source": "human_input", "metadata": {"user_id": "wrong-user"}},
        "origin": "human_input",
        "expected_source": "human_input",
        "expected_origin": "human_input",
        "expect_complete": True,
    },
    {
        "name": "wrong_owner_actor_account_id_is_corrected_to_db_owner_projection",
        "input_data": {
            "source": "human_input",
            "metadata": {"actor": {"account_id": "wrong-account", "origin": "human_input"}},
        },
        "origin": "human_input",
        "expected_source": "human_input",
        "expected_origin": "human_input",
        "expect_complete": True,
    },
]


def run_benchmark() -> dict[str, Any]:
    user_id = uuid4()
    ai_id = uuid4()
    results = []
    failures = []
    for scenario in SCENARIOS:
        normalized = ensure_execution_identity_metadata(
            scenario["input_data"],
            user_id=user_id,
            ai_instance_id=ai_id,
            origin=scenario["origin"],
        )
        metadata = normalized.get("metadata") if isinstance(normalized, dict) else {}
        actor = metadata.get("actor") if isinstance(metadata, dict) else {}
        complete = execution_identity_projection_complete(normalized, user_id=user_id)
        expected_complete = scenario.get("expect_complete", True)
        expected_kind = scenario.get("expected_kind")
        ok = (
            normalized.get("source") == scenario["expected_source"]
            and metadata.get("source") == scenario["expected_source"]
            and actor.get("origin") == scenario["expected_origin"]
            and (expected_kind is None or actor.get("kind") == expected_kind)
            and complete is expected_complete
        )
        row = {
            "name": scenario["name"],
            "ok": ok,
            "source": normalized.get("source"),
            "metadata_source": metadata.get("source"),
            "actor_origin": actor.get("origin"),
            "actor_kind": actor.get("kind"),
            "complete": complete,
            "expected_complete": expected_complete,
        }
        results.append(row)
        if not ok:
            failures.append(row)
    return {"ok": not failures, "scenario_count": len(SCENARIOS), "failure_count": len(failures), "results": results}


def main() -> None:
    parser = argparse.ArgumentParser(description="Synthetic benchmark for execution identity invariant edge cases.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = run_benchmark()
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    if not result["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

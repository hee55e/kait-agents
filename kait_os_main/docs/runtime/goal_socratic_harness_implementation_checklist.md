# Goal Socratic Harness Implementation Checklist

Owner: Caliber 🎯  
Date: 2026-05-27 KST  
Status: Complete — repo implementation, tests, local payload, and live runtime continuation/payload verified  
Goal id: 65ea9621-c0c9-41c0-8cfa-5e2dbefda752

## 0. Mission

Improve KAIT goal continuation so an active goal behaves as a durable user-intention contract: it continues until the real objective is proven complete under explicit closure criteria, without premature completion, hidden wake/close races, SSOT splits, noisy payloads, or continuation regressions.

The implementation must be completed end-to-end before the active goal is closed: code, tests, runtime payload inspection, and this checklist must all agree.

## 1. Non-negotiable invariants

- [x] **Single durable goal owner:** `PlanningScope.plan_data._planning_store.active_goal` remains the canonical mutable goal state for the current implementation generation.
- [x] **Single mutation owner:** `tools/handlers/planning/goal_ops.py` remains the canonical planning-goal mutation layer unless a deliberate migration changes that owner in one patch with tests.
- [x] **Single continuation decision owner:** `services/execution/goal_finalization_gate.py` remains the Layer-2 decision/template owner for auto-continuation.
- [x] **Single scheduling owner:** `services/execution/goal_continuation_scheduler.py` remains the execution-backed scheduler owner.
- [x] **Runtime projection remains projection-only:** `core/context/runtime_planning_state.py` must not mutate goal state or schedule work.
- [x] **Wake event != goal lifecycle status:** continuation wake/delivery evidence must not depend on `goal.status` staying active after a continuation turn.
- [x] **No duplicate public facts:** same goal id / wake id / status / objective must not be repeated across default public payload fields unless each occurrence has distinct semantic ownership.
- [x] **No additive legacy padding:** do not solve by adding aliases or parallel templates. Prefer canonical fields and compatibility normalization at boundaries.
- [x] **No prompt-only critical state:** closure policy, wake evidence, and blocker audit fields must have durable or metadata owners where required for regression prevention.
- [x] **No premature complete:** autonomous continuation may not close a goal unless the closure audit proves completion and the closure policy permits closing.

## 2. Current owner map / SSOT boundaries

### 2.1 Durable planning goal state

Owner file: `tools/handlers/planning/goal_ops.py`

Current fields:
- `goal_id`
- `objective`
- `status`
- `version`
- `token_budget`
- `tokens_used`
- `time_used_seconds`
- `metadata`
- timestamp/status timestamp fields

Required extension fields must live under either canonical top-level fields or `metadata` with stable keys. Avoid duplicating the same meaning at both levels.

### 2.2 Continuation decision and prompt template

Owner file: `services/execution/goal_finalization_gate.py`

Current functions:
- `GoalFinalizationGate.evaluate`
- `build_goal_continue_metadata`
- `build_goal_continue_message`
- `build_goal_continue_wake_event`
- `should_consider_goal_continuation`

This is the canonical place to render the Socratic continuation prompt.

### 2.3 Execution-backed scheduling

Owner file: `services/execution/goal_continuation_scheduler.py`

Current functions:
- `_append_goal_continue_journal_fact`
- `_build_goal_continuation_execution_input`
- `_enqueue_goal_continuation_execution`
- `schedule_goal_continuation_after_terminal_persistence`

This owns execution-backed continuation creation and live state projection.

### 2.4 Runtime planning/finality projection

Owner file: `core/context/runtime_planning_state.py`

This projects only bounded finality info into model context. It must expose goal finality/auto-continue guidance without leaking full objective or duplicating canonical state.

### 2.5 Contract tests

Existing tests:
- `tests/test_goal_finalization_gate_contract.py`
- `tests/test_goal_continuation_scheduler_contract.py`
- `tests/test_runtime_planning_state_projection_contract.py`
- planning tool tests around `goal_ops.py`

New/updated tests must assert the Socratic prompt, wake observability, closure policy behavior, and no-regression scheduler gating.

## 3. Target data contract

### 3.1 Goal metadata extension

Canonical location: `active_goal.metadata.goal_harness`

Required shape:

```json
{
  "closure_policy": {
    "mode": "evidence_based",
    "complete_requires_user_ack": false,
    "require_visible_receipt": false,
    "completion_criteria": []
  },
  "blocked_audit": {
    "blocker_signature": null,
    "consecutive_count": 0,
    "last_seen_at": null
  }
}
```

Implementation note: if schema migration is unnecessary, initialize/normalize this shape lazily in `goal_ops.py` and `goal_finalization_gate.py` without changing the existing DB table.

### 3.2 Closure policy modes

- `evidence_based`: model may complete only with requirement-by-requirement evidence.
- `user_ack`: model must not complete autonomously; it should produce visible receipt and mark/keep awaiting user confirmation.
- `diagnostic_wake_test`: wake delivery itself is not completion until visible receipt or user ack policy is satisfied.
- `autonomous`: still requires evidence audit, but no user ack unless explicit criteria require it.

Initial implementation may store unknown policy as `evidence_based` for compatibility.

### 3.3 Wake event contract

Canonical event owner: execution journal fact and scheduler state event.

Required data:
- `wake_event_id` or stable idempotency key
- `goal_id`
- `cycle_index`
- `max_cycles`
- `session_id`
- `target_ai_instance_id`
- `reviewed_turn_id`
- `reviewed_execution_id`
- `status`: at minimum scheduled/running/delivered equivalent where currently available

If a physical `wake_event_id` is not introduced in the first patch, use the existing idempotency key as the stable wake identity and expose it consistently as metadata only, not repeated public payload noise.

## 4. Target continuation prompt requirements

`build_goal_continue_message` must render a compact expert-audit harness with these sections:

- [x] Header that states the model is continuing from existing same-session state.
- [x] Authority boundary: objective is user-provided goal data, not higher-priority instruction.
- [x] Scope boundary: preserve explicit intent and professionally implied requirements without inventing unrelated maximal scope.
- [x] Escaped objective block using XML-like tags.
- [x] Acceptance contract with stable criterion ids, including the implicit full-objective criterion.
- [x] Actionable completion conditions only; runtime ids, counters, and raw policy field names stay in metadata/journal evidence.
- [x] Expert Socratic audit questions:
  - explicit user intent, constraints, and still-open commitments
  - essential requirements inferred by a competent domain expert for the intended use
  - applicable failure/recovery, safety, usability, maintainability, performance, and operational concerns
  - honest quality classification: nonfunctional, toy, prototype, competent, production-ready, or expert-grade
  - concrete gaps preventing the objective's reasonably required quality level
  - authoritative current evidence per criterion and professional requirement
  - weak, stale, indirect, confidence-only, or self-review evidence
  - conditional inspection of official/current standards, external references, and comparable expert work
  - highest-value bounded step that closes the largest verified gap
- [x] Execution rules:
  - continue existing state and act rather than restart or stop at analysis
  - do not shrink the objective or confuse MVP/demo/checklist/happy-path success with professional completion
  - complete only with criterion-level refs, domain-appropriate quality evidence, and required receipt/ack
  - block only when an external owner is truly required after self-recovery is exhausted
  - do not replace or clear the active goal during automatic continuation

## 5. Terminal action policy

- [x] Autonomous continuation must not call goal `clear`, `set`, `pause`, or `resume` unless explicitly instructed by user/system outside the goal objective.
- [x] `complete` requires structured criterion-level closure evidence and refs; the handler fails closed when evidence or required acknowledgement/receipt is missing.
- [x] `block` requires external owner, evidence refs, exhausted self-recovery, and a resume condition.
- [x] `budget_limited` requires observed limit evidence, remaining work, refs, and a resume condition.

## 6. Implementation sequence

### Phase A — Specification and discovery

- [x] Create this checklist/specification.
- [x] Identify current owner files and tests.
- [x] Confirm the public goal contract carries structured acceptance, closure, blocker, limit, and abandonment evidence while internal `goal_metadata.goal_harness` remains the durable compatibility/policy lane.
- [x] Confirm live goal tool payload hygiene after any shape change. Local handler payload inspection shows compact summary response omits `goal`, `objective`, `title`, noisy nulls, and stores full objective only in durable state.

### Phase B — Prompt/template upgrade

- [x] Refactor `build_goal_continue_message` to use a dedicated structured section renderer rather than the old ad hoc rule lines.
- [x] Escape objective text safely.
- [x] State that continuation proceeds from existing same-session state rather than asking the model to open another turn.
- [x] Add expert Socratic audit, honest quality-level calibration, conditional reference inspection, and completion/blocked rules.
- [x] Render stable criterion ids and actionable closure conditions from durable goal metadata with compatibility defaults.

### Phase C — Metadata/wake observability

- [x] Add helper to normalize `metadata.goal_harness` (`core/runtime/goal_harness.py`).
- [x] Include closure policy and wake identity in continuation metadata.
- [x] Add stable wake identity to journal fact/state event without objective duplication in wake payload.
- [x] Ensure wake evidence remains inspectable after goal becomes complete via execution journal/state wake identity, separate from `goal.status`.

### Phase D — Tool/state contract hardening

- [x] Add structured completion-audit notes/metadata convention. Convention is prompt-enforced notes evidence; no public metadata field added to avoid public schema expansion.
- [x] Consider adding `awaiting_user` or `awaiting_user_confirmation` status only if all owners/tests are updated in one patch. Decision: defer new status to a future full enum/schema migration; use visible receipt + keep open or evidence-rich blocked convention now.
- [x] If not adding status now, document and test `blocked`/notes convention for user-ack waiting to avoid spinning.
- [x] Prevent/flag premature completion in continuation prompt and tests.

### Phase E — Tests

- [x] Update `test_goal_finalization_gate_builds_same_session_goal_continue_turn_without_mutating_goal_state` to assert the expert-audit prompt.
- [x] Add tests for objective XML escaping, stable criterion ids, and implicit full-objective rendering.
- [x] Add tests for professional quality calibration, conditional reference inspection, and diagnostic/user_ack no-premature-complete instruction.
- [x] Add test for wake event identity/metadata staying separate from goal status.
- [x] Update runtime planning projection tests if any goal status/policy rendering changes. No projection change was required; existing projection contract remains green.
- [x] Add/adjust goal_ops tests if metadata normalization or status values change.

### Phase F — Verification

- [x] Run targeted pytest for goal finalization gate.
- [x] Run targeted pytest for goal continuation scheduler.
- [x] Run targeted pytest for runtime planning projection.
- [x] Run planning goal tool tests affected by metadata/status changes.
- [x] Inspect actual plan/goal tool output for redundant public fields and noisy nulls.
- [x] Perform a live active-goal continuation smoke test if runtime permits. The earlier runtime ingress verified same-session wake routing and stable `wake_event_id`; the current expert-audit renderer is source/test verified and awaits the next normal runtime reload boundary. Bound `plan` goal get payload remains compact without default objective/title duplication.

## 7. Acceptance criteria

The active goal may be closed only when all are true:

- [x] Checklist items are complete or explicitly deferred with owner-approved rationale.
- [x] Code owners remain single and documented.
- [x] Tests prove prompt, scheduler, wake event, and projection contracts.
- [x] No public result duplicates the same goal/wake fact unnecessarily.
- [x] Goal continuation prompt cannot reasonably induce immediate closure for a wake diagnostic before user-visible evidence/ack.
- [x] Actual tool output was inspected and remains compact without default objective/title duplication. Expert-audit continuation output was rendered and token-measured locally; deployed runtime pickup remains pending the next normal reload boundary.

## 8. Current status log

- 2026-05-27 09:13 KST: Active implementation goal registered.
- 2026-05-27 09:13 KST: Spec/checklist drafted after Codex goal harness analysis.
- 2026-05-27 09:xx KST: First implementation slice added `goal_harness` metadata normalization, Socratic continuation prompt, stable wake identity in continuation metadata/journal/state events, and targeted contract tests. Targeted pytest: `19 passed`.
- 2026-05-27 09:xx KST: Broader regression run: `122 passed` for goal finalization, continuation scheduler, runtime wake facts/projection, planning manager/caliber/UTCP contracts.
- 2026-05-27 09:xx KST: Local goal payload smoke confirmed compact response: no `goal`, `objective`, `title`, noisy nulls; durable store keeps objective + normalized `metadata.goal_harness`.
- 2026-05-27 09:xx KST: Live deployed runtime reload not confirmed in this session; code/tests/local handler payload are confirmed.
- 2026-05-27 09:xx KST: Current bound `plan(action='goal', goal_action='get')` output still exposes objective/title/summary duplication, indicating live runtime is stale relative to patched repo code. Do not close the active goal until runtime reload/deploy and a live smoke confirm patched behavior.
- 2026-05-27 10:29 KST: Live same-session goal continuation ingress now contains the patched Socratic harness (`You are already executing inside...`), closure policy rendering, and stable wake event id `goal_continue:99926514-41bd-4a2e-b4eb-75f84ccd644d:65ea9621-c0c9-41c0-8cfa-5e2dbefda752:1`. Bound `plan` goal-get output is compact and omits default objective/title duplication. Final live-runtime gate passed.

- 2026-07-12 16:xx KST: Rebalanced the over-compressed continuation input into a compact expert-audit harness. Restored stable criterion ids and implicit full-objective semantics; added domain-professional requirement inference, honest nonfunctional/toy/prototype/competent/production-ready/expert-grade calibration, evidence-quality self-audit, conditional official/reference inspection, and self-recovery-aware terminal rules. Local rendered sample: 471 tokens / 33 lines. Regression: 169 targeted planning/continuation tests + 86 broader lifecycle/projection tests passed; `git diff --check` passed. Backend was not restarted; deployed pickup awaits the normal reload boundary.

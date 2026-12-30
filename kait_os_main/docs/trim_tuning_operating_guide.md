# Trim Tuning Operating Guide

## 1) Layer model (SSOT boundary)
- `Core Invariants Layer`: never trim latest user message, never trim active `session_compaction_summary` boundary message.
- `Objective Signals Layer`: collect role, tool-call presence, text size, failed-tool signal.
- `Subjective Tuning Layer`: score and rank by policy (`trim_profile`, ontology slots).
- `Decision Trace Layer`: persist applied reason codes into message metadata.

## 2) `trim_profile`
Set in `processor_config.token_settings.trim_profile`.

Supported values:
- `conservative`: preserve context anchors more strongly; slower/milder trimming.
- `balanced` (default): baseline behavior.
- `aggressive`: trims noisy/failed history faster under pressure.

Example:
```python
processor_config = {
    "token_settings": {
        "trim_profile": "aggressive"
    }
}
```

## 3) Decision trace metadata
When a segment is compacted, metadata is recorded.

- `budget_segment_trim`: trim step state (`kind`, `level_index`, `max_chars`, `profile`, `reason_codes`)
- `budget_trim_trace`: last-applied trace for audit/debug

## 4) `reason_codes` interpretation
- `profile:<name>`: active tuning profile (`conservative|balanced|aggressive`)
- `noise:failed_tool_result`: failed tool-result noise was prioritized for trimming
- `signal:<value>`: concrete failure signal detected (`permission_denied`, `status:failed`, ...)
- `anchor:user_history`: user-history anchor bias applied (preserve tendency)
- `anchor:assistant_tool_call`: assistant tool-call anchor bias applied
- `state:already_snapshotted`: already covered by an existing compaction boundary (`session_compaction_snapshot_id`); under pressure this older covered span is a better trim target than newer post-boundary context
- `pressure:high`: budget pressure was high (overflow severity)
- `slot:embedding_keep_bias`: embedding relevance kept this candidate longer
- `slot:llm_keep_bias`: llm criticality kept this candidate longer

## 5) Ops checklist
- If context feels over-trimmed: switch to `conservative`.
- If failed tool logs dominate: switch to `aggressive`.
- Verify decisions through `budget_trim_trace.reason_codes` first, then tune profile/weights.

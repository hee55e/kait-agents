# Corpus Hygiene Warning Spec

Status: active draft
Owner surface: `corpus` durable memory tool
Owner files:
- `utcp/categories/ai_os_runtime/ai_builder/corpus_manager/core/corpus.json`
- `tools/handlers/ai_builder/corpus_manager/action_mixin.py`
- `tools/handlers/ai_builder/corpus_manager/helper_mixin.py` if shared helpers are needed
- `tests/test_corpus_*` owner tests to be discovered before implementation

## Problem

Corpus write/patch can create fragmented or near-duplicate durable memories. Over time, this weakens recall because several entries may describe the same owner decision, failure lesson, or active contract. A separate heavy validate action is not the first step; the model benefits most when the tool warns at the point of mutation.

## Goal

Add non-fatal hygiene warnings to Corpus mutation results when a write or patch appears to create duplicate, stale, or owner-split memory. The warning should nudge the caller to patch/merge/update the durable owner entry, not automatically block or delete anything.

## Non-goals

- No automatic delete, move, or merge.
- No required new public input fields.
- No expensive whole-corpus semantic scan in the write path.
- No mutation failure solely because hygiene checks fail.
- No replacement for search/read discipline or verified-current source checks.

## Recall-time stale-truth reconciliation

Mutation hygiene warnings remain non-fatal and never auto-delete content. The caller has a stronger responsibility after deliberate recall: when verified authoritative current evidence conflicts with a Corpus entry that presents the old claim as current, the mismatch must be reconciled in the same task rather than merely ignored.

- Patch the canonical durable owner when a reusable invariant, decision, or lesson remains but its current claim needs correction.
- Delete the entry when it has no remaining durable historical or lesson value.
- Do not mutate while authority or currentity is unresolved; verify first.
- A clearly dated historical record is not stale merely because the system later changed.

## Contract

Mutation responses may include an optional top-level `hygiene` object.

Suggested shape:

```json
{
  "hygiene": {
    "status": "checked",
    "warnings": [
      {
        "type": "possible_duplicate",
        "severity": "info",
        "message": "Similar corpus entry exists; patching the existing owner may be better than creating a new fragment.",
        "candidates": [
          {
            "path": "/memory/implementation/example.md",
            "reason": "similar path stem and H1"
          }
        ]
      }
    ]
  }
}
```

If checking cannot run, return either no `hygiene` field or a compact non-fatal skipped status. The primary write/patch success remains owned by the mutation result.

## First-pass detection rules

Keep the first version deterministic and cheap.

Candidate scope:
- Same processor/user corpus scope already available to the write/patch action.
- Prefer same `kind` and same folder/path prefix.
- Cap candidates to a small number before scoring.

Signals:
- Similar normalized path stem, especially dated implementation memories with the same non-date stem.
- Similar first heading/H1.
- Similar title/name tokens.
- Same folder and strong token overlap between path/name/H1.
- Content projection mismatch warning may be added only if cheap and obvious.

Output limits:
- Max warnings: 3.
- Max candidates per warning: 3.
- Candidate rows should include path and compact reason, not full content.

## Patch/write guidance

For write create:
- If a likely duplicate owner entry exists, warn `possible_duplicate` or `patch_preferred`.

For write update:
- Usually do not warn for duplicate path because update is already owner-preserving.
- May warn only if the new title/content appears to duplicate a different sibling entry.

For patch:
- Prefer owner-preserving patch; hygiene can still warn if the patch suggests conflicting active/current claims.

## Acceptance criteria

- Corpus manifest declares optional `hygiene` output without adding public input fields.
- Write/create result can include hygiene warnings when a cheap duplicate signal is present.
- Hygiene warning failures are non-fatal.
- Warning candidates are capped and compact.
- Existing corpus write/update behavior and structured error contract remain intact.
- Targeted tests cover duplicate warning and non-warning owner update path.

## Risks

- False positives: acceptable if severity is info and the mutation is not blocked.
- Latency: avoid semantic scan and full content comparison in the first pass.
- Stale amplification: warning text should say patch/update owner candidate, not trust stale docs.

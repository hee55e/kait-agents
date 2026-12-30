# FORM: restarting between two delegations

This is a manual integration test, not a bundled team. Use a disposable local installation with a fresh database, a single in-process engine and Studio. Keep the database and local model fixture alive across the engine restart. Do not use an installation serving real work.

## Set up a deterministic handoff

Create Atlas and three workers named Design, Web and Events. Require approval for each `ai_network` delegation. Send `FORM opening | Hall B | 18:00` to Atlas once. A local model stub supplies the following responses; the real engine handles sessions, approvals, delegation and result collection.

- Each worker returns `DELIVERED_<ROLE>_18` and a fixed draft. Use uppercase role names.
- Atlas checks **tool results**, not the chat transcript, for those markers. It requests the first missing role in Design → Web → Events order. Use `action=delegate`, the worker’s actual `target_ai_id`, `result_policy=wait` and `instruction=Prepare <role> copy for FORM opening at Hall B, 18:00. Return the draft.` Use lowercase for `<role>`.
- Once all three markers are present, Atlas returns `FORM COMPLETE 18:00`.

## Interrupt and compare

1. Inspect the Design request and approve it. When the stub first sees the returned Design marker, hold the response that would request Web. Record the completed Design execution and the running Atlas lease deadline. Force-stop **only the disposable engine** before the response is sent. Discard that response; the next request must derive its next step from tool results again.
2. Start a new engine on the same database immediately. Verify the replacement is healthy **before** the recorded deadline. If not, this is a late restart, not a fast-restart pass. Leave the engine running past the deadline. Do not edit the lease or resubmit the brief.
3. Reconnect to Studio, sign in again if required, and open the original Atlas conversation. Review Web, then Events. Verify the tool and all four arguments inside each approval dialog before approving. Stop if details are absent or different.
4. Compare against a separate run in which the replacement starts only after expiry. On baseline `6285934`, the fast start missed the running predecessor. A late start recovered it, but the reopened Web review lacked the arguments needed for informed approval.

## Pass criteria

The interrupted Atlas has one linked successor in the same session. There is one user brief, not a second submission; the internal restart message is separate. The first post-restart model request still contains the Design tool result. The original Design execution is preserved. Each worker completes once, with one distinct approved call, ticket and matching result. Studio displays `FORM COMPLETE 18:00`.

This checks one interruption point with scripted model responses. It does not establish autonomous model performance, recovery during an external write, or exactly-once effects on other systems.

## Observed on the patched local build (2026-12-30 UTC)

The replacement was healthy 23.19 seconds before lease expiry. One follow-up scan claimed one predecessor and queued one continuation. After signing back in, the browser opened the original conversation and checked each approval dialog against the expected tool and arguments. The journal recorded three approval waits, three approvals and three matching results, with no repeated worker. The Studio completion text and the single original brief were verified separately.

The local rescan is bounded (default: 180 seconds, four rounds). A lease beyond that window may need a later restart. This test did not cover distributed workers or managed restarts.

With the backend test dependencies installed, run from the repository root:

```sh
python -m pytest -q tests/test_expired_lease_tail_rescan_contract.py tests/test_restart_approval_projection.py
```

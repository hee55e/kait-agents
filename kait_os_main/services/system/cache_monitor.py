"""Dashboard read model. A descriptor of evidence, never a cache hit or expiry oracle."""
from __future__ import annotations

import asyncio
from collections import Counter, OrderedDict, defaultdict
from datetime import UTC, datetime, timedelta
from heapq import nlargest
from uuid import UUID

from sqlalchemy import func, select

from kait_os_main.core.common.observability.cache_events import CALL, CHANGE, WIRE, label, uuid_text
from kait_os_main.core.common.token_billing import build_token_billing_payload
from kait_os_main.core.common.token_billing_parts.contracts.constants import ADDITIVE_CACHE_PROVIDERS
from kait_os_main.core.execution.semantic_durable_ledger import JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.conversation_result import ConversationResult
from kait_os_main.db_models.delegation_session_lineage import DelegationSessionLineage
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionState
from kait_os_main.db_models.token_ledger import TokenLedgerEntry
from kait_os_main.services.execution.terminal_transition_barrier import TERMINAL_PROJECTION_SOURCE
from kait_os_main.services.system.cache_monitor_index import read_observations

_MAX_EXECUTIONS = 800
_MAX_PAGE = 80
_LAGS = (60, 300, 900, 1800, 3600)


def _ratio(num, den):
    return round(100 * num / den, 2) if den else None


def _measured(row):
    total, cached = row.get("reported_input"), row.get("reported_read")
    return bool(row.get("terminal") == "completed" and total and cached is not None and 0 <= cached <= total)


def aggregate(rows):
    inputs = reads = cover = known = drops = eligible = retained = prior = 0
    for row in rows:
        if row.get("terminal") != "completed":
            continue
        total, cached = row.get("reported_input"), row.get("reported_read")
        if not total:
            continue
        known += total
        if not _measured(row):
            continue
        inputs += total
        reads += cached
        cover += 1
        if row.get("read_comparable") and row.get("previous_reported_read"):
            old = row["previous_reported_read"]
            retained += min(old, cached)
            prior += old
            eligible += 1
            drops += int(row.get("large_read_drop") is True)
    return {"calls": len(rows), "measured": cover, "known_input": known, "input": inputs, "cached": reads,
            "unpaired_input": known - inputs, "fresh": inputs - reads, "share": _ratio(reads, inputs), "drops": drops, "comparable": eligible,
            "retained": _ratio(retained, prior), "before_read": prior, "preserved_read": retained}


def _reason(row):
    change = row.get("wire_change")
    if row.get("terminal") != "completed":
        return "incomplete"
    if row.get("transition") in ("compaction_change", "boundary_removed", "retry"):
        return row["transition"]
    if row.get("overlap"):
        return "overlap"
    if row.get("legacy") and change in ("item_kind", "user") and row.get("equal_input_items", -2) == row.get("previous_input_items", 0) - 1:
        return "tail_change"
    if change == "tools":
        return "tools_" + row.get("tool_delta", "unknown")
    if change in ("repeat", "append", "runtime_tail") and row.get("large_read_drop"):
        return "read_drop_unknown"
    return change or "unobserved"


def _pair_branches(calls, jobs):
    """Compare overlapping calls only inside a proven graph group or delegated cohort."""
    groups = defaultdict(list)
    for row in calls:
        job = jobs[row["execution_id"]]
        if row.get("graph_group") and row.get("branch"):
            groups[("graph", row["execution_id"], row["graph_group"])].append((row["branch"], row))
        if job.get("parent") and job.get("cohort"):
            groups[("delegated", job["parent"], job["cohort"])].append((row["execution_id"], row))
    # A full graph may have thousands of siblings. Bound both the active set
    # and the response, and disclose when the count is only a lower bound.
    count = 0
    limited = False

    def overlapping():
        nonlocal count, limited
        for group, entries in groups.items():
            active = OrderedDict()
            ordinals = {}
            for branch, row in sorted(entries, key=lambda item: item[1]["start_ms"]):
                if not row.get("duration_ms"):
                    continue
                ordinals.setdefault(branch, len(ordinals) + 1)
                for other in list(active):
                    if active[other]["end"] <= row["start_ms"]:
                        del active[other]
                if branch in active:
                    limited = True
                    del active[branch]
                for other, peer in active.items():
                    count += 1
                    yield row["start_ms"], count, group[0], ordinals[other], ordinals[branch], peer, row
                if len(active) >= 16:
                    active.popitem(last=False)
                    limited = True
                active[branch] = row

    pairs = []
    for at, _, kind, left, right, peer, row in nlargest(40, overlapping(), key=lambda p: p[:2]):
        match = same_request_key = None
        same = (peer.get("account_scope") and row.get("account_scope") == peer["account_scope"]
                and row.get("model") not in (None, "unknown") and peer.get("model") == row["model"])
        if same and row.get("prefix") and peer.get("prefix"):
            sample = dict(peer["prefix"])
            match = max((i for i, digest in row["prefix"] if sample.get(i) == digest), default=0)
        if same and row.get("route_scope") and peer.get("route_scope"):
            same_request_key = row["route_scope"] == peer["route_scope"]
        pairs.append({"kind": kind, "left": peer["execution_id"], "right": row["execution_id"],
                      "left_branch": left, "right_branch": right, "at": at, "shared_items": match,
                      "same_request_key": same_request_key, "left_read": peer.get("reported_read"), "right_read": row.get("reported_read")})
    return pairs, count, limited


def _quota(calls, jobs):
    """Observations are at stream open. The last call is NOT charged to its opening sample."""
    groups = defaultdict(list)
    for row in calls:
        if not row.get("account_scope") or not row.get("observed_ms"):
            continue
        for window in row.get("windows", ()):
            key = (row["account_scope"], window["slot"], window["minutes"], window.get("reset"))
            groups[key].append((row["observed_ms"], window["used"], row["execution_id"]))
    intervals = []
    for (_, slot, minutes, reset), samples in groups.items():
        samples.sort(key=lambda point: point[0])
        # A falling counter starts a fresh comparison. Conflicting values at
        # the same instant have no defensible order; never manufacture a delta.
        conflict = any(a[0] == b[0] and a[1] != b[1] for a, b in zip(samples, samples[1:], strict=False))
        cut = max((i for i in range(1, len(samples)) if samples[i][1] < samples[i-1][1]), default=0)
        if not conflict:
            samples = samples[cut:]
        start, first, _ = samples[0]
        end, last, _ = samples[-1]
        valid = bool(not conflict and reset and start < end < reset * 1000
                     and reset * 1000 - start <= minutes * 60000 + 60000)
        delta = round(last - first, 6) if valid else None
        affected = {job for when, _, job in samples if start <= when < end}
        finished = [jobs[job] for job in affected if jobs[job]["status"] == "completed"
                    and start < (jobs[job].get("finished") or 0) <= end]
        saved = [job for job in finished if job.get("saved_messages")]
        intervals.append({"slot": slot, "minutes": minutes, "reset": reset, "first": first, "last": last,
                          "start": start, "end": end, "points": len(samples), "delta": delta,
                          "conflict": conflict, "corrected": bool(cut and not conflict),
                          "executions": len(affected), "completed": len(finished) if valid else None,
                          "completed_per_point": round(len(finished) / delta, 3) if delta else None,
                          "saved_runs": len(saved) if valid else None,
                          "files": sum(job["files"] for job in saved) if valid else None,
                          "saved_per_point": round(len(saved) / delta, 3) if delta else None})
    return sorted(intervals, key=lambda v: v["end"], reverse=True)


def _public_call(row):
    keys = ("execution_id", "iteration", "attempt", "start_ms", "duration_ms", "idle_ms", "terminal", "provider", "model",
            "reported_input", "reported_read", "reported_write", "reported_output", "previous_reported_read",
            "previous_reported_input", "equal_input_items", "previous_input_items", "input_items", "wire_change",
            "transition", "rebind", "activated", "tool_count", "before_count", "tool_delta", "tool_added", "tool_removed",
            "new_tool_results", "recursive_step", "read_comparable", "large_read_drop", "reason", "changes", "legacy",
            "input_change", "controls_changed", "instructions_changed", "mode", "transport_attempt")
    return {k: row[k] for k in keys if k in row}


def analyze(events, jobs, *, selected=None, focus="all", offset=0):
    # Filter before correlation, including overlays and account calculations.
    allowed = [e for e in events if e.get("execution_id") in jobs]
    transports = {(e["execution_id"], e["receipt"]) for e in allowed if e["phase"] == WIRE and e.get("receipt")}
    rows, changes, pending = [], [], defaultdict(list)
    seen = set()
    for e in sorted(allowed, key=lambda item: item["start_ms"]):
        eid = e["execution_id"]
        if e["phase"] == CHANGE:
            changes.append(e)
            if e.get("own_target") is True and e.get("target") and e.get("change"):
                if not e.get("graph_group") or e.get("branch"):
                    pending[(eid, e["target"], e.get("graph_group"), e.get("branch"))].append(e)
            continue
        if e["phase"] == CALL and (eid, e.get("receipt")) in transports:
            continue
        if e.get("receipt"):
            identity = (eid, e["receipt"], e["phase"], e.get("transport_attempt"), e["start_ms"])
            if identity in seen:
                continue
            seen.add(identity)
        row = dict(e)
        row["reason"] = _reason(row)
        key = (eid, row.get("processor_id"), row.get("graph_group"), row.get("branch"))
        prior = pending.pop(key, [])
        counts = Counter()
        for change in prior:
            if change.get("recursion") and change["recursion"] != row.get("recursion"):
                pending[key].append(change)
            elif change["start_ms"] < row["start_ms"]:
                counts[change["change"]] += change.get("count", 1)
        row["changes"] = dict(counts)
        rows.append(row)
    # Branch and quota scopes must never be silently narrowed by a UI filter.
    pairs, pair_count, pair_limit = _pair_branches(rows, jobs)
    windows = _quota(rows, jobs)
    by_job = defaultdict(list)
    for row in rows:
        by_job[row["execution_id"]].append(row)
    jobs_view = [{"id": k, "session": jobs[k]["session"], "status": jobs[k]["status"],
                  "started": jobs[k]["started"], "finished": jobs[k].get("finished"),
                  "saved_messages": jobs[k].get("saved_messages", 0), "files": jobs[k].get("files", 0),
                  "model": group[-1]["model"], **aggregate(group)} for k, group in by_job.items()]
    jobs_view.sort(key=lambda job: job["started"] or 0, reverse=True)
    if selected:
        rows = by_job.get(str(selected), [])
        changes = [e for e in changes if e["execution_id"] == str(selected)]
    buckets = {
        "all": rows, "first": [r for r in rows if r.get("iteration") == 0 and r.get("attempt", 1) == 1],
        "recursive": [r for r in rows if (r.get("iteration") or 0) > 0 and r.get("attempt", 1) == 1],
        "after_tool": [r for r in rows if r.get("new_tool_results")],
        "binding": [r for r in rows if r.get("changes") or r.get("rebind") or r.get("tool_delta") not in (None, "same")],
        "drop": [r for r in rows if r.get("large_read_drop")],
        "unknown": [r for r in rows if not _measured(r)],
    }
    active = buckets[focus]
    ages = defaultdict(list)
    for row in rows:
        if row.get("idle_ms") is not None and row.get("read_comparable") and row.get("wire_change") in ("repeat", "append", "runtime_tail"):
            ages[sum(row["idle_ms"] >= n * 1000 for n in _LAGS)].append(row)
    after = [r for r in rows if r["changes"]]
    return {
        "groups": {name: aggregate(items) for name, items in buckets.items()},
        "observed": {"wire": sum(r["phase"] == WIRE for r in rows),
                     "handler": sum(r["phase"] == CALL for r in rows),
                     "baseline": sum(bool(r.get("read_comparable")) for r in rows),
                     "new_user": sum(r.get("transition") == "new_user" for r in rows)},
        "reasons": dict(Counter(r["reason"] for r in buckets["drop"])),
        "binding": {"committed": sum(c.get("count", 1) for c in changes),
                    "other": sum(c.get("count", 1) for c in changes if c.get("own_target") is not True),
                    "unlinked": sum(c.get("count", 1) for c in changes if c.get("own_target") is True)
                                - sum(sum(r["changes"].values()) for r in after),
                    "followed": len(after), "wire_changed": sum(r.get("tool_delta") not in (None, "same") for r in after),
                    "wire_same": sum(r.get("tool_delta") == "same" for r in after),
                    "by_action": {name: aggregate([r for r in after if name in r["changes"]]) for name in ("fold", "bind", "unbind")}},
        "ages": [aggregate(ages[i]) for i in range(len(_LAGS) + 1)],
        "parallel": pairs, "parallel_count": pair_count, "parallel_limited": pair_limit,
        "windows": windows[:24], "window_count": len(windows),
        "jobs": jobs_view, "outcomes": dict(Counter(j["status"] for j in jobs_view)),
        "timeline": [_public_call(r) for r in list(reversed(active))[offset:offset+_MAX_PAGE]],
        "page_size": _MAX_PAGE, "matched": len(active), "focused": aggregate(active),
    }


def _ms(dt):
    if dt is None:
        return None
    return int((dt if dt.tzinfo else dt.replace(tzinfo=UTC)).timestamp() * 1000)


async def _products(db, user, jobs):
    """Verify a terminal message still exists. Never load its body, metadata or file names."""
    ids = [UUID(k) for k, job in jobs.items() if job["status"] == "completed"]
    if not ids:
        return
    journal = ExecutionEventJournal
    data = journal.payload["data"]
    terms = select(journal.execution_id, journal.session_id, journal.ai_instance_id, data["message_id"].as_string()).where(
        journal.user_id == user, journal.execution_id.in_(ids),
        journal.event_type == JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED,
        journal.source == TERMINAL_PROJECTION_SOURCE, data["status"].as_string() == "completed",
    )
    expected = defaultdict(set)
    for eid, sid, ai, raw in (await db.execute(terms)).all():
        mid = uuid_text(raw)
        job = jobs[str(eid)]
        if mid and job["session"] == str(sid) and job["ai"] == str(ai):
            expected[UUID(mid)].add(str(eid))
    msg, result = ChatMessage, ConversationResult
    message_ids = list(expected)
    for i in range(0, len(message_ids), 800):
        attached = (select(msg.message_id, msg.session_id, msg.ai_instance_id, func.count(result.result_id))
                    .outerjoin(result, (result.message_id == msg.message_id) & (result.kind == "automatic")
                               & result.staged_until.is_(None) & result.execution_id.is_(None))
                    .where(msg.user_id == user, msg.message_id.in_(message_ids[i:i+800]), msg.tool_call_id.is_(None),
                           msg.sender_type.in_(["ai", "assistant"]))
                    .group_by(msg.message_id, msg.session_id, msg.ai_instance_id))
        for mid, sid, ai, files in (await db.execute(attached)).all():
            owners = expected[mid]
            if len(owners) != 1:
                continue
            job = jobs[next(iter(owners))]
            if (job["session"], job["ai"]) == (str(sid), str(ai)):
                job["saved_messages"] += 1
                job["files"] += files


async def _jobs(db, user, ids):
    if not ids:
        return {}
    state = ExecutionState
    lineage = DelegationSessionLineage
    delegation = state.input_data["metadata"]["delegation"]
    stmt = (select(state.execution_id, state.session_id, state.status, state.started_at, state.created_at,
                   state.completed_at, state.ai_instance_id, lineage.parent_session_id, delegation["parent_execution_id"].as_string(),
                   delegation["parent_tool_call_id"].as_string())
            .join(ChatSession, (ChatSession.session_id == state.session_id) & (ChatSession.user_id == user))
            .outerjoin(lineage, (lineage.session_id == state.session_id) & (lineage.user_id == user))
            .where(state.user_id == user, state.execution_id.in_([UUID(k) for k in ids])))
    jobs = {}
    for eid, sid, status, started, created, finished, ai, parent_session, parent, cohort in (await db.execute(stmt)).all():
        jobs[str(eid)] = {"session": str(sid), "status": status, "started": _ms(started or created),
                          "finished": _ms(finished), "parent": uuid_text(parent), "cohort": cohort,
                          "parent_session": str(parent_session or ""), "ai": str(ai), "saved_messages": 0, "files": 0}
    for job in jobs.values():
        parent = jobs.get(job["parent"])
        if not parent or parent["session"] != job["parent_session"]:
            job["parent"] = None
    await _products(db, user, jobs)
    return jobs


async def _ledger(db, user, cutoff, until):
    tl = TokenLedgerEntry
    query = (select(tl.usage_model, func.count(), func.sum(tl.input_tokens), func.sum(tl.cached_tokens),
                    func.sum(tl.cache_creation_tokens), func.count(tl.cache_creation_tokens))
             .where(tl.user_id == user, tl.created_at >= cutoff, tl.created_at <= until).group_by(tl.usage_model))
    groups = []
    for model, entries, inputs, cached, writes, known_writes in (await db.execute(query)).all():
        resolved = build_token_billing_payload(usage={"input_tokens": 1}, model_name=model) if model else None
        provider = (resolved or {}).get("provider")
        total = int(inputs)
        if provider in ADDITIVE_CACHE_PROVIDERS:
            total = total + int(cached) + int(writes or 0) if entries == known_writes else None
        if not provider or not total or not 0 <= cached <= total:
            total = None
        groups.append({"model": label(model), "entries": entries, "input": total, "cached": int(cached),
                       "share": _ratio(int(cached), total)})
    total = sum(r["input"] or 0 for r in groups)
    cached = sum(r["cached"] for r in groups if r["input"])
    return {"entries": sum(r["entries"] for r in groups), "input": total, "cached": cached,
            "share": _ratio(cached, total), "unresolved": sum(r["entries"] for r in groups if not r["input"]),
            "model_count": len(groups), "models": sorted(groups, key=lambda r: r["input"] or 0, reverse=True)[:40]}


async def collect(db, user_id, *, hours=24, selected=None, focus="all", offset=0, until_ms=None):
    # Pin the upper event boundary when paging. State/attachments still reflect current ownership.
    end = _ms(datetime.now(UTC))
    if until_ms is not None:
        end = min(end, until_ms)
    now = datetime.fromtimestamp(end / 1000, UTC)
    cutoff = now - timedelta(hours=hours)
    events, health = await asyncio.to_thread(read_observations)
    start = _ms(cutoff)
    events = [r for r in events if start <= r["end"] <= end]
    ids = list(dict.fromkeys(e["execution_id"] for e in sorted(events, key=lambda r: r["end"], reverse=True)))
    # Apply the execution cap *after* checking the current principal. Other
    # users in a busy index must not crowd this user's jobs out of the join.
    if len(ids) > _MAX_EXECUTIONS:
        owned = set()
        for i in range(0, len(ids), _MAX_EXECUTIONS):
            batch = [UUID(k) for k in ids[i:i+_MAX_EXECUTIONS]]
            query = (select(ExecutionState.execution_id).join(ChatSession, ChatSession.session_id == ExecutionState.session_id)
                     .where(ExecutionState.user_id == user_id, ChatSession.user_id == user_id,
                            ExecutionState.execution_id.in_(batch)))
            owned.update(str(k) for k in (await db.scalars(query)).all())
            if len(owned) > _MAX_EXECUTIONS:
                break
        ids = [k for k in ids if k in owned]
    jobs = await _jobs(db, user_id, ids[:_MAX_EXECUTIONS])
    ledger = await _ledger(db, user_id, cutoff, now)
    snapshot = await asyncio.to_thread(analyze, events, jobs, selected=selected, focus=focus, offset=offset)
    return {**snapshot, "ledger": ledger, "as_of": end, "hours": hours,
            "coverage": {**health, "partial": health["partial"] or len(ids) > _MAX_EXECUTIONS,
                         "from_ms": min((r["end"] for r in events if r["execution_id"] in jobs), default=None)}}

"""Builder-owned version selection. Never put a selected result into the live filter caches."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from uuid import UUID, uuid5

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, async_sessionmaker

from kait_os_main.core.context.materialized_projection.integration.builder_adapter import task_route_deadline_current
from kait_os_main.core.context.prompt_variables import REFERENCE_SPANS
from kait_os_main.core.sessions.personal import prompt_pins as store
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.schemas.context import ContextPart


@dataclass
class LiveEvidence:
    sources: tuple[str, ...]
    produced: dict[str, tuple] = field(default_factory=dict)
    scope: dict[str, list[str]] = field(default_factory=dict)
    admission: dict[str, list[str]] = field(default_factory=dict)


# asyncio.gather copies the context, not the request-local collector. No provenance
# lists or raw candidates are attached to cache keys, pipeline state or token traces.
_evidence: ContextVar[LiveEvidence | None] = ContextVar("session_pin_evidence", default=None)


@contextmanager
def observe(state):
    evidence = LiveEvidence(state.filters) if state else None
    token = _evidence.set(evidence)
    try:
        yield evidence
    finally:
        _evidence.reset(token)


def needs_live_evidence(filter_name):
    evidence = _evidence.get()
    return evidence is not None and f"{filter_name}_filter" in evidence.sources


def record_output(filter_name, manifest, result):
    evidence = _evidence.get()
    source = f"{filter_name}_filter"
    if evidence is None or source not in evidence.sources:
        return
    if (
        getattr(manifest, "session_pinnable", None) is not True
        or manifest.filter_type != filter_name
        or manifest.output_type != "system_prompt_parts"
        or getattr(manifest, "is_plugin", False)
        or getattr(manifest, "_is_plugin", False)
        or getattr(manifest, "filter_variant", None) != "base"
    ):
        return
    if all(
        isinstance(p, ContextPart)
        and p.type == "system_prompt"
        and isinstance(p.content, str)
        and p.metadata.get("source_filter") == source
        and p.metadata.get("status") != "error"
        for p in result
    ):
        evidence.produced[source] = tuple(result)


def record_corpus_scope(buckets):
    evidence = _evidence.get()
    if evidence is None or "corpus_filter" not in evidence.sources:
        return
    # Stable admission, not the body revision and not the projection lane.
    # Every related body is also a content-admitted row of this self processor.
    # An admission loss wins: a row that leaves both buckets drops every entry
    # below and the subset gate suspends replay.
    #
    # A lane move (content <-> index) is a projection choice on a still-admitted
    # row, so it must stay replayable — a pinned snapshot already freezes the
    # older projection by design. Both lane forms are emitted for every admitted
    # row, which keeps that lane-independent meaning while remaining comparable
    # with snapshots captured when the lane was part of the fingerprint.
    evidence.scope["corpus_filter"] = sorted(
        store.fingerprint(
            [str(item.imprint_id), lane, (getattr(item, "imprint_metadata", None) or {}).get("asset_contract")]
        )
        for rows in (buckets.active_imprints, buckets.inactive_imprints)
        for item in rows
        for lane in ("content", "index")
    )


def record_user_scope(*, display_field, has_bio):
    evidence = _evidence.get()
    if evidence is not None and "user_profile_filter" in evidence.sources:
        evidence.scope["user_profile_filter"] = ([display_field] if display_field else []) + (
            ["bio"] if has_bio else []
        )


def record_skill_scope(skills, *, mode="catalog"):
    evidence = _evidence.get()
    if evidence is not None and "skill_context_filter" in evidence.sources:
        # Mode is part of the replay gate: a pinned catalog must never be replayed
        # into search mode (or the reverse), because the two projections disclose
        # different things and neither can stand in for the other.
        entries = [f"mode:{mode}"]
        admission = [f"mode:{mode}"]
        if mode == "catalog":
            entries.extend(_skill_trust_projection(skill) for skill in skills)
            admission.extend(_skill_admission_projection(skill) for skill in skills)
        evidence.scope["skill_context_filter"] = sorted(entries)
        evidence.admission["skill_context_filter"] = sorted(admission)


# Volatile filesystem identity. A touch, checkout or restore must not read as a
# trust change, so these never participate in the replay gate.
_VOLATILE_IDENTITY_KEYS = frozenset({"mtime_ns", "inode", "device", "size", "ctime_ns"})


# Trust and identity fields that gate admission. Content revision (description,
# body, version) is deliberately absent: an edit keeps the Skill admitted, so the
# pinned catalog stays replayable instead of dropping its snapshot.
_ADMISSION_METADATA_KEYS = (
    "owner_verified",
    "version_approved",
    "skill_id",
    "user_id",
    "skills_root",
    "file_path",
)
# Top-level manifest fields checked by admission.reviewable / owner_bound. A
# Skill that gains hooks, a shell or the opt-out stops being admitted, so the
# pinned catalog must not replay it.
_ADMISSION_FIELDS = ("disable_model_invocation", "hooks", "shell", "context")


def _skill_admission_projection(skill):
    """Membership plus trust identity, excluding the content revision.

    ``_skill_trust_projection`` folds the admitted revision into the scope, so a
    single Skill edit changes the scope and suspends replay: the snapshot is
    dropped and the live catalog enters the system head, cutting the cached
    history prefix at that byte. An edit is drift, not a withdrawal. This gate
    keeps the membership and trust set, so drift replays the pinned text (state
    "changed") while a withdrawn or de-trusted entry still suspends replay.
    """
    metadata = getattr(skill, "metadata", None) or {}
    trust = {key: metadata[key] for key in _ADMISSION_METADATA_KEYS if key in metadata}
    gates = {key: getattr(skill, key, None) for key in _ADMISSION_FIELDS}
    return store.fingerprint(
        [
            skill.name,
            str(skill.source_kind),
            skill.source_ref,
            skill.priority,
            str(getattr(skill, "authorship", None)),
            trust,
            gates,
        ]
    )


def _skill_trust_projection(skill):
    """Stable per-Skill trust identity for the replay gate.

    Include the exact admitted revision (including DB trigger fields), not
    just the body hash. Keep other trust metadata, but exclude incidental DB
    usage/touch counters and filesystem stats. A withdrawn entry disappears
    from the live scope, suspending replay even if the name is unchanged.
    """
    from kait_os_main.core.skills.admission import revision_of
    from kait_os_main.core.skills.contracts import SkillManifest

    metadata = getattr(skill, "metadata", None) or {}
    if isinstance(skill, SkillManifest):
        revision = revision_of(skill)
        if revision:
            metadata = {key: value for key, value in metadata.items() if key not in {'usage_count', 'updated_at'}}
            metadata['admitted_revision'] = revision
    artifact = metadata.get("artifact_identity")
    if isinstance(artifact, dict):
        metadata = {
            **metadata,
            "artifact_identity": {
                key: value for key, value in artifact.items() if key not in _VOLATILE_IDENTITY_KEYS
            },
        }
    return store.fingerprint(
        [
            skill.name,
            str(skill.source_kind),
            skill.source_ref,
            skill.priority,
            getattr(skill, "version", None),
            str(getattr(skill, "authorship", None)),
            metadata,
        ]
    )


def verified_boundary(row, state):
    from kait_os_main.core.common.history_compaction import extract_session_compaction_snapshot_id
    from kait_os_main.core.common.session_compaction_provenance import (
        has_canonical_persisted_compaction_summary_identity,
    )
    from kait_os_main.core.common.session_compaction_summary_prompt import is_compaction_summary_payload

    if row is None or row.session_id != state.session_id or row.user_id != state.user_id or row.ai_instance_id != state.ai_instance_id:
        return None
    meta = row.message_metadata
    snapshot = extract_session_compaction_snapshot_id(meta)
    if not has_canonical_persisted_compaction_summary_identity(
        session_id=state.session_id, message_id=row.message_id, snapshot_id=snapshot,
    ):
        return None
    cutoff = meta.get("session_compaction_cutoff_order")
    if (row.sender_type == "user" and type(cutoff) is int and 0 <= cutoff < row.message_order
            and is_compaction_summary_payload(metadata=meta, content=row.content)):
        return [row.message_order, snapshot]
    return None


def independent_session(db):
    # Borrowing an AsyncConnection would see the caller's uncommitted summary
    # or couple an otherwise successful capture to a later outer rollback.
    bind = db.bind
    if bind is None:
        raise store.PinConflictError("pin_boundary_reader_unavailable")
    engine = bind.engine if isinstance(bind, AsyncConnection) else bind
    return async_sessionmaker(engine, expire_on_commit=False)()


def active_history_boundary(history):
    from kait_os_main.core.common.history_compaction import (
        extract_session_compaction_snapshot_id,
        find_latest_completed_session_compaction_summary,
    )

    _, entry = find_latest_completed_session_compaction_summary(history)
    if not entry or entry.get("role") != "user":
        return None, None
    meta = entry.get("message_metadata") or entry.get("metadata")
    return extract_session_compaction_snapshot_id(meta), entry


async def next_boundary(db, state, pid, history):
    # Start with the actually projected boundary, not the latest DB row. No
    # query for a disabled history filter, an ordinary turn or a consumed cut.
    snapshot, entry = active_history_boundary(history)
    previous = (state.boundaries or {}).get(pid)
    if not snapshot or (previous and snapshot == previous[1]):
        return None
    expected = uuid5(state.session_id, f"kait.session_compaction_summary:{snapshot}")
    if str(entry.get("message_id")) != str(expected):
        return None
    async with independent_session(db) as reader:
        row = await reader.get(ChatMessage, expected)
        boundary = verified_boundary(row, state)
        if not boundary or (previous and boundary[0] <= previous[0]):
            return None
        meta = entry.get("message_metadata") or entry.get("metadata") or {}
        if (entry.get("message_order") != boundary[0] or entry.get("content") != row.content
                or meta.get("session_compaction_cutoff_order") != row.message_metadata["session_compaction_cutoff_order"]):
            return None
        return boundary


@dataclass(frozen=True)
class PinDelivery:
    session_id: UUID
    user_id: UUID
    ai_instance_id: UUID
    pid: str
    order: int = 0
    snapshot: str = ""


@dataclass(frozen=True)
class JoinedBoundary:
    """Private builder input: verified durable row already present in the active prompt."""
    delivery: PinDelivery
    carrier: ContextPart


def boundary_for_rebuild(state, pid, joined):
    # Unpin wins; the current projection still needs a live render. A later
    # capture by a concurrent execution must never be rolled back or borrowed.
    if state is None:
        return None
    current = joined.delivery
    if (state.session_id, state.user_id, state.ai_instance_id, pid) != (
        current.session_id, current.user_id, current.ai_instance_id, current.pid,
    ):
        raise store.PinConflictError("pin_scope_changed_during_refresh")
    previous = (state.boundaries or {}).get(pid)
    target = [current.order, current.snapshot]
    if previous == target:
        return None
    if previous and previous[0] >= current.order:
        raise store.PinConflictError("pin_boundary_changed_during_refresh")
    return target


def mark_delivery(response, state, pid, boundary, parts):
    # Runtime-only evidence: never in response.model_dump(), config or history.
    order, snapshot = boundary or (state.boundaries or {}).get(pid) or (0, "")
    response._pin_delivery = PinDelivery(state.session_id, state.user_id, state.ai_instance_id, pid, order, snapshot)
    response._pin_carrier = next(part for part in parts if part.type == "user_prompt")


async def preflight(db, processor, state, session_id, user_id, ai_id):
    # Skip token previews, prewarms, world and graph-only callers. Only actual
    # personal execution builds may consume a pending command.
    if not isinstance(db, AsyncSession) or state.get("world_session_id") or not state.get("execution_id"):
        return None
    if not all((session_id, ai_id, user_id, getattr(processor, "processor_id", None))):
        return None
    if str(getattr(processor, "user_id", None)) != str(user_id):
        return None
    for key, expected in (("session_id", session_id), ("user_id", user_id), ("ai_instance_id", ai_id)):
        if state.get(key) is not None and str(state[key]) != str(expected):
            return None
    current = await store.load(db, UUID(str(session_id)), UUID(str(user_id)), UUID(str(ai_id)))
    if not current or not current.filters:
        return None
    return current


def _candidate(source, parts, evidence):
    """Snapshot the ordered live output of one source, including every emitted part.

    A source may publish more than one system part (the Skill catalog carries a
    separate ``search_tool`` directive when ``skill_search`` is bound). All of
    them sit in the leading system message, so a live change to any one of them
    invalidates the whole history prefix. Snapshot them as one unit.
    """
    if not parts:
        return {"empty": True, "scope": []}
    scope = evidence.scope.get(source)
    if source in {"corpus_filter", "skill_context_filter", "user_profile_filter"} and scope is None:
        return None
    if source == "surface_catalog_filter":
        scope = sorted(parts[0].metadata["surfaces"])
    keep = (
        REFERENCE_SPANS,
        "task_route_valid_until",
        "directive_version",
        "disabled_directives",
        "surfaces",
        "surface_count",
        "skill_count",
        "conflict_count",
        "body_loaded",
        "projection_mode",
        "stable_projection_version",
    )
    entries = []
    for part in parts:
        meta = part.metadata
        text = part.content
        # An opt-in org chart is operational routing, not frozen identity.
        if source == "ai_profile_filter":
            text = text.partition("\n  <ai_intelligence_org_chart ")[0].removesuffix("\n</identity_profile>")
        entries.append({"text": text, "meta": {k: meta[k] for k in keep if k in meta}})
    return {
        "empty": False,
        "text": entries[0]["text"],
        "parts": entries,
        "scope": scope or [],
        "meta": entries[0]["meta"],
        **(({"admission": admission}) if (admission := evidence.admission.get(source)) else {}),
    }


def _snapshot_texts(snapshot):
    entries = snapshot.get("parts")
    if not entries:
        return (snapshot.get("text"),)
    return tuple(entry.get("text") for entry in entries)


def _can_replay(source, old, new):
    if old["empty"]:
        return True
    if new["empty"]:
        return False
    # A source that records an admission gate is judged on membership and trust,
    # so an edited body replays the pinned text instead of suspending. Snapshots
    # captured before that gate existed keep the scope comparison.
    if old.get("admission"):
        if not set(old["admission"]).issubset(new.get("admission") or []):
            return False
    elif not set(old["scope"]).issubset(new["scope"]):
        return False
    if not task_route_deadline_current(old["meta"]):
        return False
    return True


def _render(source, snapshot, live):
    entries = snapshot.get("parts") or [{"text": snapshot["text"], "meta": snapshot["meta"]}]
    rendered = []
    for index, entry in enumerate(entries):
        text = entry["text"]
        if source == "ai_profile_filter" and index == 0:
            _, marker, chart = live[0].content.partition("\n  <ai_intelligence_org_chart ")
            text += marker + chart if marker else "\n</identity_profile>"
        rendered.append(
            ContextPart(type="system_prompt", content=text, metadata={"source_filter": source, **entry["meta"]})
        )
    return rendered


def project(state, pid, parts, evidence, succeeded, corpus_late, *, renew=False):
    """Use only validated outputs in their existing slots. No resurrection on filter removal."""
    prior = (state.processors or {}).get(pid, {})
    slots = {}
    selected = list(parts)
    for source in state.filters:
        before = prior.get(source, {})
        # Default selection follows the existing lane. Only an explicit selection
        # can lock a Late corpus; a dormant filter is never implicitly activated.
        if state.policy == "system" and source == "corpus_filter" and corpus_late:
            if before.get("state") == "suspended":
                slots[source] = {"state": "suspended", "lane": "late"}
            continue
        live = [p for p in parts if p.type == "system_prompt" and p.metadata.get("source_filter") == source]
        produced = evidence.produced.get(source)
        if (
            source.removesuffix("_filter") not in succeeded
            or produced is None
            or len(produced) != len(live)
            or any(a is not b for a, b in zip(produced, live, strict=True))
        ):
            if before or state.policy != "system":
                slots[source] = {
                    "state": "suspended" if "snapshot" in before or before.get("state") == "suspended" else "unavailable"
                }
            continue
        lane = "late" if source == "corpus_filter" and corpus_late else "system"
        new = _candidate(source, live, evidence)
        saved = before.get("snapshot", new)
        if new is None or before.get("state") == "suspended" or not _can_replay(source, saved, new):
            slots[source] = {"state": "suspended", "lane": lane}
            continue
        # A generation change can replace an authorized snapshot, never restore a revoked one.
        if renew:
            saved = new
        different = (saved["empty"], _snapshot_texts(saved)) != (new["empty"], _snapshot_texts(new))
        slots[source] = {
            "state": "changed" if different else "pinned",
            "lane": lane,
            "captured_at": (not renew and before.get("captured_at")) or datetime.now(UTC).isoformat(),
            "empty": saved["empty"],
            "snapshot": saved,
        }
        if live:
            if saved["empty"]:
                selected = [item for item in selected if not any(item is p for p in live)]
            elif not renew and "snapshot" in before:
                rendered = _render(source, saved, live)
                positions = [i for i, item in enumerate(selected) if any(item is p for p in live)]
                if len(rendered) == len(positions):
                    for position, replacement in zip(positions, rendered, strict=True):
                        selected[position] = replacement
    # Keep configured order: changing the precedence of instructions is not a cache optimization.
    return selected, slots


def finalize(parts, slots):
    """Seal only the effective, post-budget, post-binding, post-lane projection.

    Keep the formatter template so fresh permission-checked binding values never
    enter storage. Do not persist a full body clipped by the active size policy.
    """
    for source, slot in slots.items():
        if not slot.get("snapshot") or slot["empty"]:
            continue
        expected = len(slot["snapshot"].get("parts") or [None])
        actual = [
            part
            for part in parts
            if part.type in {"system_prompt", "late_context"} and part.metadata.get("source_filter") == source
        ]
        if len(actual) != expected or any(part.metadata.get("truncated") for part in actual):
            slots[source] = {"state": "suspended"}
            continue
        slot["lane"] = "late" if actual[0].type == "late_context" else "system"
        slot["render_hash"] = store.fingerprint(
            [actual[0].type, actual[0].content]
            if len(actual) == 1
            else [[part.type, part.content] for part in actual]
        )


def status_part(slots):
    rows = [
        f"{name}: {slot['state']} ({slot.get('lane', 'live')}{', empty' if slot.get('empty') else ''})"
        for name, slot in slots.items()
    ]
    text = (
        "<session_prompt_pins>\n"
        + "\n".join(rows)
        + "\nchanged = pinned older output; suspended/unavailable = live. Writes and retrieval remain live.\n</session_prompt_pins>"
    )
    return ContextPart(type="late_context", content=text, metadata={"source_filter": "session_prompt_pins"})


async def publish(db, initial, pid, slots, *, boundary=None):
    """Publish only assembled captures. Never commit the builder caller's transaction."""
    baseline = (initial.boundaries or {}).get(pid)
    target = boundary or baseline
    unchanged = slots == (initial.processors or {}).get(pid) and target == baseline
    if unchanged and await store.still_current(db, initial):
        return
    async with independent_session(db) as child:
        row = await store.load(child, initial.session_id, initial.user_id, initial.ai_instance_id, lock=not unchanged)
        if not row or row.generation != initial.generation:
            raise store.PinConflictError("pin_policy_changed_during_build")
        previous = (row.processors or {}).get(pid)
        observed = (row.boundaries or {}).get(pid)
        if observed != baseline and observed != target:
            raise store.PinConflictError("pin_boundary_changed_during_build")
        if previous == slots and observed == target:
            return
        if previous != (initial.processors or {}).get(pid) or observed != baseline:
            # Two simultaneous first builds may only share an identical capture.
            if observed == target and previous and previous.keys() == slots.keys() and all(
                {k: v for k, v in previous.get(key, {}).items() if k != "captured_at"}
                == {k: v for k, v in slot.items() if k != "captured_at"}
                for key, slot in slots.items()
            ):
                return
            raise store.PinConflictError("pin_capture_changed_during_build")
        state = replace(
            row,
            processors={**(row.processors or {}), pid: slots},
            boundaries={**(row.boundaries or {}), pid: target} if target else row.boundaries,
            revision=row.revision + 1,
            updated_at=datetime.now(UTC).isoformat(),
        )
        await store.save(child, state)
        await child.commit()

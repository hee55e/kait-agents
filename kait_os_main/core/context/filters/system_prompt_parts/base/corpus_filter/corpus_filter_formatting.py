from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from kait_os_main.core.common.token_usage import estimate_content_tokens
from kait_os_main.core.context.prompt_variables import prompt_reference_spans
from kait_os_main.core.corpus.asset_contract import project_task_route

from kait_os_main.core.corpus.context_projection import is_context_content_projection

from kait_os_main.core.corpus.utils.vfs_paths import (
    infer_kind_from_imprint_type as kind_from_imprint_type,
    resolve_vfs_path_from_imprint,
    resolve_vfs_path_from_search_result,
)

# 관계 타입별 컨텍스트 레이블 및 우선순위
RELATION_LABELS = {
    "requires": ("[Required Knowledge 🟠]", 1),
    "contradicts": ("[Caution: Contradicting Info 🔴]", 2),
    "references": ("[Referenced Knowledge]", 3),
    "supports": ("[Supporting Context]", 4),
    "related_to": ("[Related Context]", 5),
    "part_of": ("[Structural Context]", 6),
}


class TaskRouteContextBudget:
    """Request-local self-route projection; core and graph share one hard cap.

    Complete receipts are omitted rather than truncating scope/evidence into a
    misleading default. User Corpus must not opt in to this self-only surface.
    """

    def __init__(self, *, now: datetime | None = None, reference_only: bool = False, deadline_only: bool = False):
        self.now = now or datetime.now(UTC)
        self.reference_only = reference_only
        self.deadline_only = deadline_only
        self.entries: list[str] = []
        self.seen: set[str] = set()
        self.valid_until: str | None = None

    def consume(self, imprint: Any) -> bool:
        receipt = project_task_route(getattr(imprint, "imprint_metadata", None), now=self.now)
        if receipt is None:
            return False
        if not receipt.get("admitted"):
            return True
        deadline = receipt.get("next_review_at")
        if deadline and (self.valid_until is None or datetime.fromisoformat(deadline) < datetime.fromisoformat(self.valid_until)):
            self.valid_until = deadline
        if self.deadline_only:
            return False
        path = resolve_vfs_path_from_imprint(imprint)
        if path in self.seen or len(self.entries) >= 4:
            return True
        route = receipt["route"]
        observation = route.get("observation")
        evidence = "selected-not-verified"
        if observation:
            evidence = "observed-" + observation["outcome"] + ":" + observation["scope"]
        # JSON keeps delimiters inside fields from masquerading as new receipts.
        details = {
            "default": route["default_route"], "scope": route["applies_when"],
            "switch": route["switch_when"], "review": route["review_when"],
            "assumptions": route["assumptions"], "exclusions": route["exclusions"],
            "evidence": evidence, "verification": receipt["verification"],
            "sources": receipt["source_references"],
            "observations": receipt["verification_references"],
        }
        entry = "- read=" + json.dumps(path, ensure_ascii=False) + " " + json.dumps(details, ensure_ascii=False, separators=(",", ":"))
        proposed = self._render(self.entries + [entry])
        if len(proposed) <= 2048 and estimate_content_tokens(proposed) <= 512:
            self.entries.append(entry)
            self.seen.add(path)
        return True

    def _render(self, entries: list[str]) -> str:
        if not entries:
            return ""
        label = "[Task Route References: reference-only, not active defaults]" if self.reference_only else "[Self Task Route Defaults]"
        return label + "\nRoute choice is not tool/spend authorization; read for full evidence/history.\n" + "\n".join(entries)

    def render(self) -> str:
        return self._render(self.entries)


def format_corpus_scope_note(
    *,
    content_count: int,
    index_count: int,
    none_count: int,
    scope_sentence: str | None = None,
    persistence_sentence: str | None = None,
    index_read_guidance: str | None = None,
) -> str:
    """Render concise corpus ownership, projection inventory, and metacognitive guidance."""
    note = (
        (scope_sentence or "This corpus belongs to the current self/processor and is not shared state.")
        + " "
        "Corpus is durable memory outside the current context: search/read recalls stored entries, "
        "write/patch leaves future-readable traces, and projection is cognitive placement. "
        "Use search like internal web search: query by meaning even when the entry is not in context. "
        "Projection: content=always-on compact operating spine, index=path/title recall hook, "
        "none=search-only archive. Choose by future reasoning need, not by user visibility requests. "
        f"Projection inventory: content={content_count}, index={index_count}, none={none_count}. "
        "Metacognition: distinguish transient session context from durable corpus traces; "
        "corpus presence alone is not proof of prior personal interaction with the current user. "
        "Interpret continuity from explicit evidence: role/domain entries inform operating context; "
        "user/relationship/history entries may indicate interpersonal continuity. "
        "Do not invent familiarity or past events; search/read corpus when continuity details matter. "
        + (
            persistence_sentence
            or "When an important conclusion should persist beyond this session, consider whether it belongs in this processor's own corpus."
        )
    )
    if index_count > 0:
        note += (
            " Index entries below are Corpus recall hooks; their bodies are not loaded here. "
            + (
                index_read_guidance
                or "Open one with corpus(action=\"read\", path=\"...\"), not file_ops/read_file."
            )
        )
    else:
        note += " No index-only entries are currently projected."
    if none_count > 0:
        note += (
            " Hidden none entries are not listed here; deliberate corpus search can find them without default-context leakage."
        )
    else:
        note += " No hidden none entries are currently present."
    note += " corpus(action=\"search\") is query-first recall; corpus(action=\"list\") is inventory/management."
    return f"[Corpus Scope]\n{note}"


def format_semantic_results(results: list[dict[str, Any]], *, logger, task_routes: TaskRouteContextBudget | None = None) -> str:
    """유사도 검색 결과를 포맷팅합니다."""
    if not results:
        return ""

    lines = ["[Retrieved Knowledge (Semantic Search)]"]
    for result in results:
        if task_routes is not None and "_current_route_row" in result:
            if task_routes.consume(result["_current_route_row"]):
                continue
        name = result.get("name", "Unknown")
        similarity = result.get("similarity", 0)
        vfs_path = resolve_vfs_path_from_search_result(result)

        block_text = result.get("block_text")
        snippet = result.get("snippet")
        full_content = result.get("content")

        if block_text:
            content = block_text
            source = "block_text(청크)"
        elif snippet:
            content = snippet
            source = "snippet"
        elif full_content:
            content = full_content
            source = "content(전체문서-FALLBACK!)"
        else:
            content = ""
            source = "없음"

        logger.debug(
            "CorpusFilter: '%s' 내용 소스: %s, block_text=%s, content=%s",
            name,
            source,
            len(block_text) if block_text else 0,
            len(full_content) if full_content else 0,
        )

        if similarity >= 0.8:
            prefix = "★"
        elif similarity >= 0.6:
            prefix = "●"
        else:
            prefix = "○"

        header_path = result.get("header_path", [])
        if header_path and isinstance(header_path, list):
            section_str = " > ".join(header_path)
            lines.append(f"\n{prefix} {vfs_path} (section: {section_str})")
        else:
            lines.append(f"\n{prefix} {vfs_path}")

        if content:
            lines.append(f"{content}")

    ordinary = "\n".join(lines) if len(lines) > 1 else ""
    routes = task_routes.render() if task_routes is not None else ""
    return "\n\n".join(part for part in (ordinary, routes) if part)


def format_core_knowledge(active_imprints: list[Any], *, task_routes: TaskRouteContextBudget | None = None, reference_spans: list[tuple[int, int]] | None = None) -> str:
    """활성화된 핵심 지식을 포맷팅합니다."""
    if not active_imprints:
        return ""

    groups: dict[str, list[tuple[str, list[tuple[int, int]]]]] = {
        "[Activated Knowledge Modules]": [],
        "[Relevant Memories from Corpus]": [],
        "[Other Active Knowledge]": [],
    }
    module_parts, memory_parts, other_parts = groups.values()

    for imprint in active_imprints:
        if task_routes is not None and task_routes.consume(imprint):
            continue
        content = str(getattr(imprint, "content", "") or "")
        if not content.strip():
            # Folder/index nodes can retain content projection for compatibility,
            # but an empty body is not useful model context.
            continue
        vfs_path = resolve_vfs_path_from_imprint(imprint)
        prefix = f"- {vfs_path}: "
        meta = getattr(imprint, "imprint_metadata", None)
        spans = (prompt_reference_spans(content, offset=len(prefix))
                 if reference_spans is not None
                 and not (isinstance(meta, dict) and meta.get("prompt_variables_enabled") is False) else [])
        group = module_parts if imprint.imprint_type == "module" else memory_parts if imprint.imprint_type == "memory" else other_parts
        group.append((prefix + content, spans))

    sections: list[str] = []
    offset = 0
    for header, rows in groups.items():
        if not rows:
            continue
        if sections:
            offset += 2
        offset += len(header) + 1
        for text, spans in rows:
            if reference_spans is not None and spans:
                reference_spans.extend((offset + start, offset + end) for start, end in spans)
            offset += len(text) + 1
        offset -= 1
        sections.append(header + "\n" + "\n".join(text for text, _ in rows))
    return "\n\n".join(sections)


def _corpus_recall_route(path: str) -> str:
    """Return a directory prefix that can reconstruct the exact leaf path."""
    parts = [part for part in str(path or "").split("/") if part]
    if len(parts) <= 1:
        return "/"
    # Deep Corpus trees benefit from a stable three-segment grouping. Shallower
    # files must use their parent directory; treating the full file path as the
    # prefix would duplicate the basename during reconstruction.
    depth = 3 if len(parts) > 3 else len(parts) - 1
    return "/" + "/".join(parts[:depth])


def build_corpus_recall_routes(
    inactive_imprints: list[Any],
    *,
    entry_limit: int = 500,
) -> list[dict[str, Any]]:
    """Group a bounded exact path index while removing repeated prefixes/names."""
    path_rows = sorted(
        (
            resolve_vfs_path_from_imprint(imprint),
            kind_from_imprint_type(getattr(imprint, "imprint_type", None)),
        )
        for imprint in inactive_imprints
    )[: max(1, entry_limit)]

    grouped: dict[str, dict[str, Any]] = {}
    for path, kind in path_rows:
        route = _corpus_recall_route(path)
        relative_path = path[len(route) :].lstrip("/") or path.rsplit("/", 1)[-1]
        row = grouped.setdefault(route, {"route": route, "entries": [], "kinds": set()})
        row["entries"].append(relative_path)
        row["kinds"].add(kind)

    rows = list(grouped.values())
    rows.sort(key=lambda row: str(row["route"]))
    return rows


def format_corpus_recall_router(inactive_imprints: list[Any], limit: int = 500) -> str:
    """Render a prefix-compressed exact path index for deliberate Corpus recall."""
    if not inactive_imprints:
        return ""

    entry_limit = max(1, limit)
    rows = build_corpus_recall_routes(inactive_imprints, entry_limit=entry_limit)
    selected_count = sum(len(row["entries"]) for row in rows)
    omitted = max(0, len(inactive_imprints) - selected_count)

    lines = [
        "[Corpus Recall Router]",
        "Bodies are not loaded. Each indented leaf is relative to its route prefix; combine them to reconstruct the exact read path. Search by meaning first.",
        f"Inventory: {len(inactive_imprints)} index entries across {len(rows)} route groups.",
    ]
    for row in rows:
        kinds = ",".join(sorted(str(kind) for kind in row["kinds"] if kind)) or "other"
        lines.append(f"{row['route']}/ | count={len(row['entries'])} | kinds={kinds}")
        lines.extend(f"  - {relative_path}" for relative_path in row["entries"])
    if omitted > 0:
        lines.append(f"... ({omitted} more index entries omitted; use corpus list/search)")
    return "\n".join(lines)


def format_related_knowledge(active_imprints: list[Any], subgraph: dict[str, Any], *, task_routes: TaskRouteContextBudget | None = None) -> str:
    """그래프에서 연결된 지식을 관계 유형별로 포맷팅합니다."""
    if not subgraph.get("edges"):
        return ""

    active_ids = {i.imprint_id for i in active_imprints}
    node_map = {n.imprint_id: n for n in subgraph.get("nodes", [])}
    edge_map: dict[str, list[Any]] = {}

    for edge in subgraph.get("edges", []):
        rel_type = edge.relation_type
        source_id = edge.source_id
        target_id = edge.target_id

        connected_node = None
        if source_id in active_ids and target_id not in active_ids:
            connected_node = node_map.get(target_id)
        elif target_id in active_ids and source_id not in active_ids:
            connected_node = node_map.get(source_id)

        if connected_node:
            if str(getattr(connected_node, "node_type", "") or "").strip().lower() == "tag":
                continue
            if not is_context_content_projection(
                getattr(connected_node, "context_projection", None),
                is_on=getattr(connected_node, "is_on", False),
            ):
                continue
            edge_map.setdefault(rel_type, [])
            if connected_node not in edge_map[rel_type]:
                edge_map[rel_type].append(connected_node)

    if not edge_map:
        return ""

    sorted_relations = sorted(edge_map.items(), key=lambda item: RELATION_LABELS.get(item[0], ("", 99))[1])

    sections: list[str] = []
    for rel_type, nodes in sorted_relations:
        if not nodes:
            continue

        label, _ = RELATION_LABELS.get(rel_type, (f"[{rel_type}]", 99))
        lines = [label]
        for node in nodes:
            if task_routes is not None and task_routes.consume(node):
                continue
            vfs_path = resolve_vfs_path_from_imprint(node)
            content = node.content or ""
            lines.append(f"- {vfs_path}: {content}")

        if len(lines) > 1:
            sections.append("\n".join(lines))

    return "\n\n".join(sections)

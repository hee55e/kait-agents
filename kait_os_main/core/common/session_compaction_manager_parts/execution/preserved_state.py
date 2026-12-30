"""Preserved-state rendering for compaction summaries: files, tools, plan cursor, and summary payload finalization."""

# quality-gate: allow-any because=pure relocation from core/common/session_compaction_manager.py (2026-09-03); the compaction payload boundary is untyped upstream

from __future__ import annotations

import logging
import re
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.session_compaction_summary import (
    enforce_compaction_summary_budget,
    extract_runtime_continuation_critical_state_from_candidate_items,
    resolve_compaction_summary_model_name,
    validate_and_project_continuation_critical_state,
)
from kait_os_main.core.context.runtime_planning_state import (
    load_runtime_planning_state_for_session,
    normalize_runtime_planning_state_for_compaction,
    render_runtime_planning_state_compact_cursor,
)
from kait_os_main.utils.text_truncation import truncate_text_middle

logger = logging.getLogger(__name__)


class PreservedStateMixin:
    @staticmethod
    def _truncate_preserved_text(value: Any, *, limit: int = 240) -> str:
        normalized = " ".join(str(value or "").split()).strip()
        if len(normalized) <= limit:
            return normalized
        return " ".join(truncate_text_middle(normalized, max_chars=limit).split())

    @classmethod
    def _collect_preserved_files(cls, candidate_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        preserved: list[dict[str, Any]] = []
        seen: set[str] = set()

        def _append_file(payload: dict[str, Any]) -> None:
            identity = "|".join(
                str(payload.get(key) or "")
                for key in ("kind", "name", "path", "url")
            ).strip()
            if not identity or identity in seen:
                return
            seen.add(identity)
            preserved.append(payload)

        for item in candidate_items:
            metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
            raw_attachments = metadata.get("attachments")
            if isinstance(raw_attachments, list):
                for attachment in raw_attachments:
                    if not isinstance(attachment, dict):
                        continue
                    payload = {
                        "kind": "attachment",
                        "name": str(attachment.get("filename") or "").strip() or None,
                        "path": str(attachment.get("path") or "").strip() or None,
                        "url": str(attachment.get("url") or "").strip() or None,
                        "mime": str(attachment.get("mime") or "").strip() or None,
                    }
                    _append_file({key: value for key, value in payload.items() if value})

            content = item.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict):
                    continue
                part_type = str(part.get("type") or "").strip().lower()
                if part_type not in {"file", "image", "image_url", "audio", "video"}:
                    continue
                payload: dict[str, Any] = {"kind": part_type}
                for key in ("name", "filename", "path", "mime_type", "mime"):
                    value = str(part.get(key) or "").strip()
                    if not value:
                        continue
                    mapped_key = "mime" if key in {"mime", "mime_type"} else ("name" if key == "filename" else key)
                    payload[mapped_key] = value
                nested_url = part.get("image_url") if isinstance(part.get("image_url"), dict) else {}
                for key in ("url", "path"):
                    value = str(part.get(key) or nested_url.get(key) or "").strip()
                    if value:
                        payload[key] = value
                _append_file(payload)

        return preserved[:12]

    @classmethod
    def _collect_preserved_tools(cls, candidate_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        preserved: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in candidate_items:
            order = item.get("actual_order")
            tool_calls = item.get("tool_calls")
            if isinstance(tool_calls, list):
                for tool_call in tool_calls:
                    if not isinstance(tool_call, dict):
                        continue
                    call_id = str(
                        tool_call.get("id")
                        or tool_call.get("tool_call_id")
                        or tool_call.get("tool_use_id")
                        or ""
                    ).strip()
                    tool_name = str(
                        tool_call.get("name")
                        or (tool_call.get("function") or {}).get("name")
                        or ""
                    ).strip()
                    identity = f"call:{call_id or tool_name}"
                    if not identity or identity in seen:
                        continue
                    seen.add(identity)
                    preserved.append(
                        {
                            "kind": "tool_call",
                            "id": call_id or None,
                            "name": tool_name or None,
                            "order": order if isinstance(order, int) else None,
                        }
                    )

            tool_call_id = str(item.get("tool_call_id") or "").strip()
            result_text = cls._truncate_preserved_text(extract_text(item.get("content")))
            if tool_call_id and result_text:
                identity = f"result:{tool_call_id}:{result_text}"
                if identity in seen:
                    continue
                seen.add(identity)
                preserved.append(
                    {
                        "kind": "tool_result",
                        "id": tool_call_id,
                        "order": order if isinstance(order, int) else None,
                        "summary": result_text,
                    }
                )
        return preserved[:16]

    @staticmethod
    def _extract_summary_sections(summary_text: str) -> dict[str, list[str]]:
        sections: dict[str, list[str]] = {}
        current_title: str | None = None
        for raw_line in str(summary_text or "").splitlines():
            stripped = raw_line.strip()
            if stripped.startswith("##"):
                current_title = stripped.lstrip("#").strip()
                sections.setdefault(current_title, [])
                continue
            if not current_title or not stripped:
                continue
            sections.setdefault(current_title, []).append(stripped)
        return sections

    @classmethod
    def _collect_plan_state(cls, summary_text: str) -> dict[str, list[str]] | None:
        sections = cls._extract_summary_sections(summary_text)
        payload: dict[str, list[str]] = {}
        # Active plan cursor is runtime-owned structured state. Never promote a
        # model-authored cursor (including a fenced example) into preserved state.
        for source_title, target_key in (
            ("Completed work", "completed"),
            ("In progress", "in_progress"),
            ("Blocked / unresolved", "blocked"),
        ):
            lines = [cls._truncate_preserved_text(line, limit=180) for line in sections.get(source_title, []) if line]
            if lines:
                payload[target_key] = lines[:8]
        return payload or None

    @staticmethod
    def _normalize_runtime_planning_state(value: Any) -> dict[str, Any] | None:
        return normalize_runtime_planning_state_for_compaction(value)

    @classmethod
    async def _load_runtime_planning_state(
        cls,
        *,
        db_session: AsyncSession | None,
        user_id: UUID | None,
        session_id: UUID | None,
        runtime_planning_state: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        direct_state = cls._normalize_runtime_planning_state(runtime_planning_state)
        if direct_state:
            return direct_state
        if db_session is None or user_id is None or session_id is None:
            return None
        try:
            return await load_runtime_planning_state_for_session(
                db=db_session,
                user_id=user_id,
                session_id=session_id,
            )
        except Exception as exc:
            logger.debug("[SessionCompaction] runtime planning-state cursor skipped: %s", exc)
            return None

    @classmethod
    def _render_active_plan_cursor_lines(cls, runtime_planning_state: dict[str, Any] | None) -> list[str]:
        return render_runtime_planning_state_compact_cursor(
            cls._normalize_runtime_planning_state(runtime_planning_state)
        )

    @staticmethod
    def _remove_active_plan_cursor_sections(summary_text: str) -> str:
        lines = str(summary_text or "").splitlines()
        retained: list[str] = []
        in_fence = False
        fence_marker: tuple[str, int] | None = None
        skipping_section = False

        for line in lines:
            stripped = line.strip()
            fence_match = re.match(r"^(`{3,}|~{3,})", stripped)
            if fence_match:
                delimiter = fence_match.group(1)
                marker = delimiter[0]
                if not in_fence:
                    in_fence = True
                    fence_marker = (marker, len(delimiter))
                elif fence_marker is not None and marker == fence_marker[0] and len(delimiter) >= fence_marker[1]:
                    in_fence = False
                    fence_marker = None

            is_heading = not in_fence and bool(re.match(r"^##(?:\s|$)", stripped))
            if is_heading and stripped == "## Active plan cursor":
                skipping_section = True
                continue
            if skipping_section:
                if is_heading:
                    skipping_section = False
                else:
                    continue
            retained.append(line)

        return re.sub(r"\n{3,}", "\n\n", "\n".join(retained)).strip()

    @classmethod
    def _inject_active_plan_cursor_section(
        cls,
        summary_text: str,
        runtime_planning_state: dict[str, Any] | None,
    ) -> str:
        normalized_summary = str(summary_text or "").strip()
        if not normalized_summary:
            return normalized_summary
        cursor_lines = cls._render_active_plan_cursor_lines(runtime_planning_state)
        summary_without_model_cursor = cls._remove_active_plan_cursor_sections(normalized_summary)
        if not cursor_lines:
            return summary_without_model_cursor
        insertion = "## Active plan cursor\n" + "\n".join(cursor_lines)
        normalized_summary = summary_without_model_cursor
        if "## Current boundary" in normalized_summary:
            lines = normalized_summary.splitlines()
            rebuilt: list[str] = []
            inserted = False
            idx = 0
            while idx < len(lines):
                rebuilt.append(lines[idx])
                if not inserted and lines[idx].strip() == "## Current boundary":
                    idx += 1
                    while idx < len(lines) and not lines[idx].strip().startswith("##"):
                        rebuilt.append(lines[idx])
                        idx += 1
                    while rebuilt and not rebuilt[-1].strip():
                        rebuilt.pop()
                    rebuilt.extend(["", insertion, ""])
                    inserted = True
                    continue
                idx += 1
            return "\n".join(rebuilt).strip()
        return f"{insertion}\n\n{normalized_summary}".strip()

    @classmethod
    def _build_post_compaction_payload(
        cls,
        *,
        candidate_items: list[dict[str, Any]],
        summary_text: str,
        runtime_planning_state: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        payload: dict[str, Any] = {}
        files = cls._collect_preserved_files(candidate_items)
        if files:
            payload["files"] = files
        tools = cls._collect_preserved_tools(candidate_items)
        if tools:
            payload["tools"] = tools
        plan_state = cls._collect_plan_state(summary_text)
        cursor_lines = cls._render_active_plan_cursor_lines(runtime_planning_state)
        if cursor_lines:
            plan_state = dict(plan_state or {})
            plan_state["cursor"] = [cls._truncate_preserved_text(line, limit=180) for line in cursor_lines[:18]]
        if plan_state:
            payload["plan_state"] = plan_state
        return payload or None

    @staticmethod
    def _render_summary_sections(sections: dict[str, list[str]]) -> str:
        rendered: list[str] = []
        for title, lines in sections.items():
            cleaned_lines = [str(line).strip() for line in lines if str(line or "").strip()]
            if not title or not cleaned_lines:
                continue
            rendered.append(f"## {title}")
            rendered.extend(cleaned_lines)
            rendered.append("")
        return "\n".join(rendered).strip()

    @classmethod
    def _build_preserved_state_context_lines(cls, preserved_state: dict[str, Any] | None) -> list[str]:
        if not isinstance(preserved_state, dict) or not preserved_state:
            return []

        lines: list[str] = []

        files = preserved_state.get("files") if isinstance(preserved_state.get("files"), list) else []
        file_labels: list[str] = []
        for item in files:
            if not isinstance(item, dict):
                continue
            label = cls._truncate_preserved_text(
                item.get("name") or item.get("path") or item.get("url"),
                limit=80,
            )
            if label:
                file_labels.append(label)
        if file_labels:
            unique_files = list(dict.fromkeys(file_labels))[:4]
            lines.append(f"- Preserved files: {', '.join(unique_files)}")

        tools = preserved_state.get("tools") if isinstance(preserved_state.get("tools"), list) else []
        tool_names: list[str] = []
        tool_result_summaries: list[str] = []
        for item in tools:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "").strip().lower()
            if kind == "tool_call":
                tool_name = cls._truncate_preserved_text(item.get("name"), limit=60)
                if tool_name:
                    tool_names.append(tool_name)
            elif kind == "tool_result":
                summary = cls._truncate_preserved_text(item.get("summary"), limit=100)
                if summary:
                    tool_result_summaries.append(summary)
        if tool_names:
            unique_tools = list(dict.fromkeys(tool_names))[:6]
            lines.append(f"- Preserved tools: {', '.join(unique_tools)}")
        if tool_result_summaries:
            unique_results = list(dict.fromkeys(tool_result_summaries))[:3]
            lines.append(f"- Preserved tool results: {' | '.join(unique_results)}")

        plan_state = preserved_state.get("plan_state") if isinstance(preserved_state.get("plan_state"), dict) else {}
        cursor_items = plan_state.get("cursor") if isinstance(plan_state.get("cursor"), list) else []
        normalized_cursor = [cls._truncate_preserved_text(item, limit=120) for item in cursor_items if item]
        normalized_cursor = [item for item in normalized_cursor if item]
        if normalized_cursor:
            lines.append(f"- Active plan cursor: {'; '.join(normalized_cursor[:3])}")
        else:
            plan_parts: list[str] = []
            for key, label in (("completed", "completed"), ("in_progress", "in progress"), ("blocked", "blocked")):
                raw_items = plan_state.get(key)
                if not isinstance(raw_items, list):
                    continue
                normalized_items = [cls._truncate_preserved_text(item, limit=80) for item in raw_items if item]
                normalized_items = [item for item in normalized_items if item]
                if normalized_items:
                    plan_parts.append(f"{label}: {', '.join(normalized_items[:2])}")
            if plan_parts:
                lines.append(f"- Preserved plan state: {'; '.join(plan_parts)}")

        return lines

    @classmethod
    def _enrich_sparse_summary_with_preserved_state(
        cls,
        summary_text: str,
        preserved_state: dict[str, Any] | None,
    ) -> str:
        normalized_summary = str(summary_text or "").strip()
        if not normalized_summary:
            return normalized_summary
        if "(no textual content)" not in normalized_summary:
            return normalized_summary

        extra_lines = cls._build_preserved_state_context_lines(preserved_state)
        if not extra_lines:
            return normalized_summary

        sections = cls._extract_summary_sections(normalized_summary)
        if not sections:
            return normalized_summary

        existing_context_lines = sections.get("Context snapshot", [])
        existing_normalized = {str(line).strip() for line in existing_context_lines}
        enriched_context_lines = list(existing_context_lines)
        for line in extra_lines:
            normalized_line = str(line).strip()
            if not normalized_line or normalized_line in existing_normalized:
                continue
            existing_normalized.add(normalized_line)
            enriched_context_lines.append(normalized_line)
        sections["Context snapshot"] = enriched_context_lines
        return cls._render_summary_sections(sections) or normalized_summary

    @classmethod
    def _finalize_summary_payload(
        cls,
        *,
        summary_text: str,
        candidate_items: list[dict[str, Any]],
        processor_config: dict[str, Any] | None,
        preferred_llm: Any | None,
        runtime_planning_state: dict[str, Any] | None = None,
        summary_model_name: str | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        required_continuation_state = (
            extract_runtime_continuation_critical_state_from_candidate_items(
                candidate_items
            )
        )
        summary_with_plan_cursor = cls._inject_active_plan_cursor_section(
            summary_text,
            runtime_planning_state,
        )
        preserved_state = cls._build_post_compaction_payload(
            candidate_items=candidate_items,
            summary_text=summary_with_plan_cursor,
            runtime_planning_state=runtime_planning_state,
        )
        finalized_summary = cls._enrich_sparse_summary_with_preserved_state(
            summary_with_plan_cursor,
            preserved_state,
        )
        finalized_summary = enforce_compaction_summary_budget(
            finalized_summary,
            processor_config=processor_config,
            # Budget accounting must follow the model that actually produced the
            # summary. ``preferred_llm`` is the main model, so an opt-in bound
            # summary model would otherwise be counted at the wrong tokenizer.
            model_name=summary_model_name
            or resolve_compaction_summary_model_name(
                processor_config=processor_config,
                llm=preferred_llm,
            ),
        )
        finalized_summary = validate_and_project_continuation_critical_state(
            finalized_summary,
            required_state=required_continuation_state,
            validation_stage="manager_post_budget",
        )
        preserved_state = cls._build_post_compaction_payload(
            candidate_items=candidate_items,
            summary_text=finalized_summary,
            runtime_planning_state=runtime_planning_state,
        )
        return finalized_summary, preserved_state

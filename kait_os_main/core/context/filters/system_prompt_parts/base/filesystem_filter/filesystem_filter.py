from __future__ import annotations

import time
from typing import Any
from uuid import UUID

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.runtime.service_ports import load_filesystem_config
from kait_os_main.schemas.context import ContextPart

from .core.path_helpers import (
    build_active_directories,
    build_path_hints,
    normalize_allowed_paths,
)
from .execution import (
    build_work_coordination_context,
    collect_fs_health_probe,
    collect_filesystem_tool_summary,
    collect_git_context,
    collect_query_search_context_sync,
    collect_recent_files,
    collect_viewport_summary,
    collect_viewport_file_activity,
    is_git_related_query,
    is_search_intent_query,
    merge_recent_files_with_activity,
)
from .preflight.config_resolver import has_budget, resolve_config
from .runtime.context_xml_renderer import render_context_xml

from kait_os_main.core.context.filters.base import BaseContextFilter

_HEALTH_STATES = ("ok", "fail", "skip")
_DEFAULT_HEALTH_PROBES = {
    "list": "skip",
    "read": "skip",
    "search": "skip",
    "glob": "skip",
}
_POLICY_PRIORITY = {"allow": 0, "require_approval": 1, "deny": 2}


class FileSystemFilter(BaseContextFilter):
    """
    IDE 지향 FileSystem 컨텍스트 필터.

    제공 정보:
    - 허용 경로/읽기전용/위험 동작 정책
    - 프로세서에 바인딩된 파일시스템 도구와 정책 상태
    - 현재 뷰포트(파일/브라우저/터미널) 상태 요약
    - 최근 수정 파일 스냅샷
    - 사용자 질의 기반 path 힌트/검색 anchor
    """
    filter_type = "filesystem"

    def __init__(self, db_connection):
        super().__init__(db_connection)
        self._last_compact_state_by_session: dict[str, dict[str, Any]] = {}
        self._guideline_emitted_sessions: dict[str, None] = {}

    async def apply(
        self,
        processor,
        pipeline_state: dict[str, Any],
        user_id: UUID | None = None,
        config: dict[str, Any] | None = None,
    ) -> list[ContextPart]:
        started_at = time.perf_counter()
        state = pipeline_state or {}
        cfg = resolve_config(processor, config)
        if not cfg["enabled"]:
            return []

        fs_config = await load_filesystem_config(self._build_filesystem_config_context(state=state, user_id=user_id))
        allowed_paths = normalize_allowed_paths(fs_config.allowed_paths)

        viewport_summary = await collect_viewport_summary(
            user_id=user_id,
            pipeline_state=state,
            max_sessions=cfg["max_viewports"],
            timeout_seconds=cfg["viewport_timeout_seconds"],
        )
        tool_summary = collect_filesystem_tool_summary(
            processor,
            fs_config,
            resolve_tool_manuals=cfg["resolve_tool_manuals"],
            max_manual_resolutions=cfg["max_tool_manual_resolutions"],
            cache_ttl_seconds=cfg["cache_ttl_seconds"],
        )
        viewport_activity = collect_viewport_file_activity(
            viewport_summary=viewport_summary,
            max_files=cfg["max_viewport_activity_files"],
        )

        recent_files = await self._maybe_collect_recent_files(
            started_at=started_at,
            cfg=cfg,
            allowed_paths=allowed_paths,
        )
        if cfg["include_recent_files"]:
            recent_files = merge_recent_files_with_activity(
                recent_files=recent_files,
                viewport_activity=viewport_activity,
                recent_files_limit=cfg["recent_files_limit"],
                prioritize_activity=cfg["recent_files_prioritize_viewport"],
            )
        work_coordination = self._build_work_coordination(
            cfg=cfg,
            viewport_activity=viewport_activity,
            recent_files=recent_files,
        )

        user_query = self._extract_user_query(state)
        path_hints = build_path_hints(
            user_query=user_query,
            allowed_paths=allowed_paths,
            viewport_summary=viewport_summary,
        )
        active_directories = build_active_directories(
            allowed_paths=allowed_paths,
            viewport_summary=viewport_summary,
            path_hints=path_hints,
        )
        git_context = self._build_git_context(
            started_at=started_at,
            cfg=cfg,
            active_directories=active_directories,
            user_query=user_query,
        )
        query_search_context = self._build_query_search_context(
            started_at=started_at,
            cfg=cfg,
            user_query=user_query,
            allowed_paths=allowed_paths,
            active_directories=active_directories,
            git_context=git_context,
        )
        session_key = self._resolve_session_key(state=state, user_id=user_id)
        health_probe = await self._maybe_collect_health_probe(
            started_at=started_at,
            cfg=cfg,
            user_id=user_id,
            allowed_paths=allowed_paths,
            active_directories=active_directories,
            unrestricted=bool(getattr(fs_config, "unrestricted", False)),
        )
        compact_state = self._build_compact_state(
            fs_config=fs_config,
            allowed_paths=allowed_paths,
            git_context=git_context,
            health_probe=health_probe,
            hide_empty_fields=cfg["hide_empty_fields"],
        )
        changed_fields = self._build_changed_fields(
            session_key=session_key,
            current_state=compact_state,
            emit_delta=cfg["emit_delta"],
        )
        compact_payload = self._build_compact_payload(
            fs_state=compact_state,
            changed_fields=changed_fields,
            emit_delta=cfg["emit_delta"],
            hide_empty_fields=cfg["hide_empty_fields"],
        )
        include_guidelines = self._should_include_guidelines(cfg=cfg, session_key=session_key)

        content = render_context_xml(
            fs_config=fs_config,
            allowed_paths=allowed_paths,
            active_directories=active_directories,
            git_context=git_context,
            query_search_context=query_search_context,
            viewport_summary=viewport_summary,
            tool_summary=tool_summary,
            recent_files=recent_files,
            work_coordination=work_coordination,
            path_hints=path_hints,
            include_guidelines=include_guidelines,
            output_level=cfg["output_level"],
            hide_empty_fields=cfg["hide_empty_fields"],
            compact_payload=compact_payload,
        )
        if not content:
            return []

        return [
            ContextPart(
                type="system_prompt",
                content=content,
                metadata={
                    "source_filter": "filesystem_filter",
                    "output_level": cfg["output_level"],
                    "allowed_path_count": len(allowed_paths),
                    "bound_filesystem_tool_count": tool_summary["count"],
                    "viewport_session_count": viewport_summary["count"],
                    "read_only": bool(fs_config.read_only),
                    "unrestricted": bool(getattr(fs_config, "unrestricted", False)),
                    "primary_active_directory": active_directories.get("primary"),
                    "git_repo_root": git_context.get("repo_root"),
                    "git_branch": git_context.get("branch"),
                    "git_dirty": git_context.get("dirty"),
                    "dynamic_search_match_count": len(query_search_context.get("matches", [])),
                    "coordination_claim_count": int(work_coordination.get("claim_count") or 0),
                    "coordination_conflict_count": int(work_coordination.get("conflict_count") or 0),
                    "recent_files_count": len(recent_files),
                    "policy_runtime_consistency": bool(compact_state.get("policy_runtime_consistency", True)),
                    "health_glob": str((compact_state.get("health") or {}).get("glob") or "skip"),
                    "changed_fields": changed_fields,
                    "guidelines_included": include_guidelines,
                    "filter_elapsed_ms": int((time.perf_counter() - started_at) * 1000),
                },
            )
        ]

    def _build_filesystem_config_context(
        self,
        *,
        state: dict[str, Any],
        user_id: UUID | None,
    ) -> dict[str, Any]:
        """Build a bounded config-provider context from request/runtime snapshots.

        FileSystemFilter runs on the context-build hot path.  If request
        preparation already carried filesystem policy or user-env cache data,
        the filter must forward that prepared read-model instead of forcing the
        provider into a late DB lookup.
        """
        context: dict[str, Any] = {"db": self.db, "user_id": user_id}
        if not isinstance(state, dict):
            return context

        candidate_sources: list[dict[str, Any]] = [state]
        for key in ("execution_input_data", "input_data", "request_metadata", "metadata", "filter_params"):
            nested = state.get(key)
            if isinstance(nested, dict):
                candidate_sources.append(nested)

        for source in candidate_sources:
            for key in ("filesystem_config", "filesystem_config_json", "_user_env_cache"):
                if key not in context and key in source:
                    context[key] = source[key]
            env_cache = source.get("env") or source.get("env_variables")
            if "_user_env_cache" not in context and isinstance(env_cache, dict):
                context["_user_env_cache"] = dict(env_cache)

        return context

    async def _maybe_collect_health_probe(
        self,
        *,
        started_at: float,
        cfg: dict[str, Any],
        user_id: UUID | None,
        allowed_paths: list[str],
        active_directories: dict[str, Any],
        unrestricted: bool,
    ) -> dict[str, Any]:
        if not cfg["include_health_probe"]:
            return self._build_skipped_health_probe(reason="disabled_by_config")
        if not has_budget(
            started_at=started_at,
            max_total_budget_ms=cfg["max_total_budget_ms"],
            min_required_ms=cfg["min_budget_for_health_probe_ms"],
        ):
            return self._build_skipped_health_probe(reason="budget_exceeded")

        try:
            raw = await collect_fs_health_probe(
                context={"db": self.db, "user_id": user_id},
                allowed_paths=allowed_paths,
                active_directories=active_directories,
                unrestricted=unrestricted,
                timeout_seconds=cfg["health_probe_timeout_seconds"],
            )
            return self._normalize_health_probe_result(raw)
        except Exception as error:
            return {
                "executed": False,
                "reason": "probe_error",
                "probes": {
                    "list": "fail",
                    "read": "skip",
                    "search": "fail",
                    "glob": "fail",
                },
                "policy_runtime_consistency": False,
                "errors": [f"{type(error).__name__}:{str(error)[:160]}"],
            }

    async def _maybe_collect_recent_files(
        self,
        *,
        started_at: float,
        cfg: dict[str, Any],
        allowed_paths: list[str],
    ) -> list[dict[str, Any]]:
        if not cfg["include_recent_files"]:
            return []
        if not has_budget(
            started_at=started_at,
            max_total_budget_ms=cfg["max_total_budget_ms"],
            min_required_ms=cfg["min_budget_for_recent_files_ms"],
        ):
            return []

        return await collect_recent_files(
            allowed_paths=allowed_paths,
            max_depth=cfg["max_scan_depth"],
            max_scan_files_per_root=cfg["max_scan_files_per_root"],
            recent_files_limit=cfg["recent_files_limit"],
            excluded_dirs=set(cfg["excluded_dirs"]),
            max_roots=cfg["max_recent_scan_roots"],
            cache_ttl_seconds=cfg["cache_ttl_seconds"],
            scan_timeout_seconds=cfg["recent_scan_timeout_seconds"],
            max_scan_dirs_per_root=cfg["max_scan_dirs_per_root"],
            fallback_scan=cfg["recent_files_fallback_scan"],
        )

    def _build_git_context(
        self,
        *,
        started_at: float,
        cfg: dict[str, Any],
        active_directories: dict[str, Any],
        user_query: str,
    ) -> dict[str, Any]:
        can_collect = cfg["include_git_context"] and has_budget(
            started_at=started_at,
            max_total_budget_ms=cfg["max_total_budget_ms"],
            min_required_ms=cfg["min_budget_for_git_ms"],
        )
        if can_collect:
            return collect_git_context(
                active_directories=active_directories,
                user_query=user_query,
                timeout_seconds=cfg["git_status_timeout_seconds"],
                cache_ttl_seconds=cfg["cache_ttl_seconds"],
                query_related_only=cfg["git_query_related_only"],
                include_worktree_summary=cfg["git_include_worktree_summary"],
                worktree_max_entries=cfg["git_worktree_max_entries"],
                worktree_include_paths=cfg["git_worktree_include_paths"],
            )

        return {
            "detected": False,
            "reason": "disabled_or_budget",
            "query_related": is_git_related_query(user_query),
        }

    def _build_query_search_context(
        self,
        *,
        started_at: float,
        cfg: dict[str, Any],
        user_query: str,
        allowed_paths: list[str],
        active_directories: dict[str, Any],
        git_context: dict[str, Any],
    ) -> dict[str, Any]:
        can_run_query_search = cfg["include_query_search_context"]
        query_search_skip_reason = "disabled_by_config"
        if can_run_query_search and not is_search_intent_query(user_query):
            can_run_query_search = False
            query_search_skip_reason = "no_search_intent"
        elif can_run_query_search and not has_budget(
            started_at=started_at,
            max_total_budget_ms=cfg["max_total_budget_ms"],
            min_required_ms=cfg["min_budget_for_dynamic_search_ms"],
        ):
            can_run_query_search = False
            query_search_skip_reason = "budget_exceeded"

        if not can_run_query_search:
            return {
                "enabled": cfg["include_query_search_context"],
                "executed": False,
                "reason": query_search_skip_reason,
                "matches": [],
            }

        return collect_query_search_context_sync(
            user_query,
            allowed_paths,
            active_directories,
            git_context,
            cfg["query_search_max_results"],
            cfg["query_search_max_terms"],
            cfg["query_search_timeout_seconds"],
            cfg["query_search_max_per_term"],
            cfg["query_search_rg_fallback"],
            cfg["cache_ttl_seconds"],
        )

    def _build_work_coordination(
        self,
        *,
        cfg: dict[str, Any],
        viewport_activity: list[dict[str, Any]],
        recent_files: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if not cfg["include_work_coordination"]:
            return {
                "enabled": False,
                "claim_count": 0,
                "conflict_count": 0,
                "claims": [],
                "conflicts": [],
                "focus_files": [],
                "avoid_files": [],
            }

        return build_work_coordination_context(
            viewport_activity=viewport_activity,
            recent_files=recent_files,
            max_claims=cfg["max_coordination_claims"],
            max_conflicts=cfg["max_coordination_conflicts"],
            max_focus_files=cfg["max_coordination_focus_files"],
        )

    def _extract_user_query(self, pipeline_state: dict[str, Any]) -> str:
        for key in ("current_input", "original_user_input", "user_message", "query", "input"):
            if key not in pipeline_state:
                continue
            try:
                text = (extract_text(pipeline_state.get(key)) or "").strip()
            except Exception:
                text = str(pipeline_state.get(key) or "").strip()
            if text:
                return text
        return ""

    def _resolve_session_key(self, *, state: dict[str, Any], user_id: UUID | None) -> str:
        for field in ("session_id", "world_session_id", "ai_instance_id"):
            value = state.get(field)
            if value:
                return f"{field}:{value}"
        if user_id:
            return f"user:{user_id}"
        return "global"

    def _build_compact_state(
        self,
        *,
        fs_config: Any,
        allowed_paths: list[str],
        git_context: dict[str, Any],
        health_probe: dict[str, Any],
        hide_empty_fields: bool,
    ) -> dict[str, Any]:
        unrestricted = bool(getattr(fs_config, "unrestricted", False))
        policies = self._build_effective_tool_policies(fs_config)
        compact_git = self._build_compact_git_context(git_context, hide_empty_fields=hide_empty_fields)
        compact_health = self._build_compact_health(health_probe, hide_empty_fields=hide_empty_fields)
        policy_runtime_consistency = bool(health_probe.get("policy_runtime_consistency", True))

        state: dict[str, Any] = {
            "read_only": bool(getattr(fs_config, "read_only", False)),
        }

        if unrestricted:
            state["scope"] = "all_access"
        else:
            state["allowed_paths_summary"] = self._summarize_allowed_paths(
                allowed_paths=allowed_paths,
                unrestricted=False,
            )

        if (not hide_empty_fields) or (not self._is_allow_all_policy(policies)):
            state["effective_tool_policies"] = policies

        if compact_git and ((not hide_empty_fields) or bool(compact_git.get("detected"))):
            state["git_context"] = compact_git

        if compact_health:
            state["health"] = compact_health

        if (not hide_empty_fields) or (not policy_runtime_consistency):
            state["policy_runtime_consistency"] = policy_runtime_consistency

        if hide_empty_fields:
            return self._strip_empty_values(state)
        return state

    def _build_effective_tool_policies(self, fs_config: Any) -> dict[str, str]:
        dangerous_actions = getattr(fs_config, "dangerous_actions", {}) or {}
        read_only = bool(getattr(fs_config, "read_only", False))
        write_policy = self._resolve_policy_label("overwrite", dangerous_actions, read_only=read_only)
        delete_primary = self._resolve_policy_label("delete", dangerous_actions, read_only=read_only)
        delete_recursive = self._resolve_policy_label("rmtree", dangerous_actions, read_only=read_only)
        delete_policy = self._merge_policy_labels(delete_primary, delete_recursive)
        return {
            "read": "allow",
            "write": write_policy,
            "delete": delete_policy,
        }

    def _resolve_policy_label(self, action: str, dangerous_actions: dict[str, Any], *, read_only: bool) -> str:
        if read_only and action in {"overwrite", "delete", "rmtree"}:
            return "deny"
        raw = str((dangerous_actions or {}).get(action, "")).strip().lower()
        if raw == "deny":
            return "deny"
        if raw == "ask":
            return "require_approval"
        return "allow"

    def _merge_policy_labels(self, first: str, second: str) -> str:
        if _POLICY_PRIORITY.get(first, 0) >= _POLICY_PRIORITY.get(second, 0):
            return first
        return second

    def _summarize_allowed_paths(self, *, allowed_paths: list[str], unrestricted: bool) -> str:
        if unrestricted:
            return "ALL"
        count = len(allowed_paths)
        if count <= 0:
            return "NONE"
        if count == 1:
            return "1_PATH"
        return f"{count}_PATHS"

    def _build_compact_git_context(
        self,
        git_context: dict[str, Any],
        *,
        hide_empty_fields: bool,
    ) -> dict[str, Any]:
        detected = bool(git_context.get("detected"))
        payload: dict[str, Any] = {"detected": detected}
        if detected:
            branch = str(git_context.get("branch") or "").strip()
            if branch and branch != "unknown":
                payload["branch"] = branch
            if git_context.get("dirty") is not None:
                payload["dirty"] = bool(git_context.get("dirty"))

            worktree = git_context.get("worktree")
            if isinstance(worktree, dict):
                summary = {
                    "total": int(worktree.get("total") or 0),
                    "staged": int(worktree.get("staged") or 0),
                    "unstaged": int(worktree.get("unstaged") or 0),
                    "untracked": int(worktree.get("untracked") or 0),
                    "truncated": bool(worktree.get("truncated", False)),
                }
                entries = worktree.get("entries")
                if isinstance(entries, list) and entries:
                    summary["entries"] = [
                        {
                            "path": str(item.get("path") or ""),
                            "xy": str(item.get("xy") or ".."),
                            "type": str(item.get("type") or "change"),
                        }
                        for item in entries
                        if isinstance(item, dict)
                    ]
                payload["worktree"] = summary
        elif not hide_empty_fields:
            payload["reason"] = str(git_context.get("reason") or "not_detected")
        return payload

    def _build_changed_fields(
        self,
        *,
        session_key: str,
        current_state: dict[str, Any],
        emit_delta: bool,
    ) -> list[str]:
        previous_state = self._last_compact_state_by_session.get(session_key)
        self._remember_compact_state(session_key, current_state)
        if (not emit_delta) or previous_state is None:
            return []

        previous_flat = self._flatten_fields(previous_state)
        current_flat = self._flatten_fields(current_state)
        changed: list[str] = []
        for field in sorted(set(previous_flat.keys()) | set(current_flat.keys())):
            if previous_flat.get(field) != current_flat.get(field):
                changed.append(field)
        return changed

    def _remember_compact_state(self, session_key: str, current_state: dict[str, Any]) -> None:
        if session_key not in self._last_compact_state_by_session and len(self._last_compact_state_by_session) >= 256:
            oldest_key = next(iter(self._last_compact_state_by_session))
            self._last_compact_state_by_session.pop(oldest_key, None)
        self._last_compact_state_by_session[session_key] = self._clone_mapping(current_state)

    def _flatten_fields(self, payload: dict[str, Any], prefix: str = "") -> dict[str, Any]:
        flattened: dict[str, Any] = {}
        for key in sorted(payload.keys()):
            value = payload.get(key)
            path = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(value, dict):
                flattened.update(self._flatten_fields(value, path))
            else:
                flattened[path] = value
        return flattened

    def _build_compact_payload(
        self,
        *,
        fs_state: dict[str, Any],
        changed_fields: list[str],
        emit_delta: bool,
        hide_empty_fields: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "fs_state": fs_state,
        }
        if emit_delta and (changed_fields or (not hide_empty_fields)):
            payload["changed_fields"] = changed_fields
        return payload

    def _normalize_health_probe_result(self, payload: dict[str, Any] | None) -> dict[str, Any]:
        source = payload if isinstance(payload, dict) else {}
        probes_raw = source.get("probes") if isinstance(source.get("probes"), dict) else {}
        probes: dict[str, str] = {}
        for key, default_value in _DEFAULT_HEALTH_PROBES.items():
            value = str(probes_raw.get(key, default_value)).strip().lower()
            probes[key] = value if value in _HEALTH_STATES else default_value

        normalized: dict[str, Any] = {
            "executed": bool(source.get("executed", True)),
            "probes": probes,
            "policy_runtime_consistency": bool(source.get("policy_runtime_consistency", True)),
        }
        if source.get("probe_path"):
            normalized["probe_path"] = str(source.get("probe_path"))
        if source.get("reason"):
            normalized["reason"] = str(source.get("reason"))
        errors = source.get("errors")
        if isinstance(errors, list) and errors:
            normalized["errors"] = [str(item)[:200] for item in errors[:6]]
        return normalized

    def _build_skipped_health_probe(self, *, reason: str) -> dict[str, Any]:
        return {
            "executed": False,
            "reason": reason,
            "probes": dict(_DEFAULT_HEALTH_PROBES),
            "policy_runtime_consistency": True,
        }

    def _build_compact_health(self, health_probe: dict[str, Any], *, hide_empty_fields: bool) -> dict[str, str]:
        probes = dict(health_probe.get("probes") or _DEFAULT_HEALTH_PROBES)
        if not hide_empty_fields:
            return probes
        degraded: dict[str, str] = {}
        for key, value in probes.items():
            status = str(value).strip().lower()
            if status != "ok":
                degraded[str(key)] = status
        return degraded

    def _is_allow_all_policy(self, policies: dict[str, str]) -> bool:
        return all(str(policies.get(key, "allow")) == "allow" for key in ("read", "write", "delete"))

    def _should_include_guidelines(self, *, cfg: dict[str, Any], session_key: str) -> bool:
        if not cfg["include_guidelines"]:
            return False
        if not cfg["guidelines_once_per_session"]:
            return True
        if session_key in self._guideline_emitted_sessions:
            return False
        if len(self._guideline_emitted_sessions) >= 256:
            oldest_key = next(iter(self._guideline_emitted_sessions))
            self._guideline_emitted_sessions.pop(oldest_key, None)
        self._guideline_emitted_sessions[session_key] = None
        return True

    def _strip_empty_values(self, payload: dict[str, Any]) -> dict[str, Any]:
        cleaned: dict[str, Any] = {}
        for key, value in payload.items():
            if isinstance(value, dict):
                nested = self._strip_empty_values(value)
                if nested:
                    cleaned[key] = nested
                continue
            if value is None:
                continue
            if isinstance(value, str) and value == "":
                continue
            if isinstance(value, list) and not value:
                continue
            cleaned[key] = value
        return cleaned

    def _clone_mapping(self, payload: dict[str, Any]) -> dict[str, Any]:
        cloned: dict[str, Any] = {}
        for key, value in payload.items():
            if isinstance(value, dict):
                cloned[key] = self._clone_mapping(value)
            elif isinstance(value, list):
                cloned[key] = list(value)
            else:
                cloned[key] = value
        return cloned

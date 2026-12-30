from __future__ import annotations

import platform
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from kait_os_main.utils.json_utils import safe_json_dumps


def render_context_xml(
    *,
    fs_config: Any,
    allowed_paths: list[str],
    active_directories: dict[str, Any],
    git_context: dict[str, Any],
    query_search_context: dict[str, Any],
    viewport_summary: dict[str, Any],
    tool_summary: dict[str, Any],
    recent_files: list[dict[str, Any]],
    work_coordination: dict[str, Any],
    path_hints: dict[str, Any],
    include_guidelines: bool,
    output_level: str = "compact",
    hide_empty_fields: bool = True,
    compact_payload: dict[str, Any] | None = None,
) -> str:
    if output_level == "compact":
        return _render_compact_payload_xml(
            compact_payload=compact_payload or {},
            include_guidelines=include_guidelines,
        )

    lines: list[str] = ["<filesystem_context>"]
    _append_runtime(lines, active_directories)
    _append_filesystem_connector(lines, fs_config, allowed_paths)
    _append_active_directories(lines, active_directories)
    _append_git_context(lines, git_context)
    _append_dynamic_search_context(lines, query_search_context)
    _append_bound_filesystem_tools(lines, tool_summary)
    _append_viewport_sessions(lines, viewport_summary)
    _append_recent_files(lines, recent_files, hide_empty_fields=hide_empty_fields)
    _append_work_coordination(lines, work_coordination, hide_empty_fields=hide_empty_fields)
    _append_path_hints(lines, path_hints)
    if include_guidelines:
        _append_guidelines(lines)
    lines.append("</filesystem_context>")
    return "\n".join(lines)


def _render_compact_payload_xml(
    *,
    compact_payload: dict[str, Any],
    include_guidelines: bool,
) -> str:
    lines = ["<filesystem_context mode=\"compact\" format=\"json\">"]
    serialized = safe_json_dumps(compact_payload, ensure_ascii=False, separators=(",", ":"))
    lines.append(f"  <payload><![CDATA[{serialized}]]></payload>")
    if include_guidelines:
        _append_guidelines(lines)
    lines.append("</filesystem_context>")
    return "\n".join(lines)


def _append_runtime(lines: list[str], active_directories: dict[str, Any]) -> None:
    os_name = platform.system() or "unknown"
    os_release = platform.release() or "unknown"
    machine = platform.machine() or "unknown"
    primary_active_dir = active_directories.get("primary")

    lines.extend(
        [
            "  <runtime>",
            f"    <os>{escape(os_name)}</os>",
            f"    <os_release>{escape(os_release)}</os_release>",
            f"    <machine>{escape(machine)}</machine>",
            f"    <agent_working_directory>{escape(str(primary_active_dir)) if primary_active_dir else 'NONE'}</agent_working_directory>",
            "  </runtime>",
        ]
    )


def _append_filesystem_connector(lines: list[str], fs_config: Any, allowed_paths: list[str]) -> None:
    unrestricted = bool(getattr(fs_config, "unrestricted", False))
    lines.extend(
        [
            "  <filesystem_connector>",
            f"    <read_only>{str(bool(getattr(fs_config, 'read_only', False))).lower()}</read_only>",
            f"    <unrestricted>{str(unrestricted).lower()}</unrestricted>",
            f"    <allowed_paths total=\"{len(allowed_paths)}\">",
        ]
    )

    if unrestricted:
        lines.append("      <path exists=\"true\">ALL_PATHS_ALLOWED</path>")
    elif allowed_paths:
        for path in allowed_paths:
            exists = Path(path).exists()
            lines.append(f"      <path exists=\"{str(exists).lower()}\">{escape(path)}</path>")
    else:
        lines.append("      <path exists=\"false\">NO_ALLOWED_PATHS</path>")
    lines.append("    </allowed_paths>")

    dangerous_actions = getattr(fs_config, "dangerous_actions", {}) or {}
    lines.append(f"    <dangerous_actions total=\"{len(dangerous_actions)}\">")
    for action in sorted(dangerous_actions.keys()):
        policy = str(dangerous_actions.get(action))
        lines.append(f"      <action name=\"{escape(action)}\" policy=\"{escape(policy)}\" />")
    lines.extend(["    </dangerous_actions>", "  </filesystem_connector>"])


def _append_active_directories(lines: list[str], active_directories: dict[str, Any]) -> None:
    active_dirs = active_directories.get("directories", [])
    primary_dir = active_directories.get("primary")
    primary_source = active_directories.get("primary_source", "none")

    lines.append(
        f"  <active_directories total=\"{len(active_dirs)}\" primary_source=\"{escape(str(primary_source))}\">"
    )
    lines.append(f"    <primary>{escape(str(primary_dir)) if primary_dir else 'NONE'}</primary>")
    for item in active_dirs:
        lines.append(
            "    <directory "
            f"path=\"{escape(str(item.get('path') or ''))}\" "
            f"role=\"{escape(str(item.get('role') or 'secondary'))}\" "
            f"source=\"{escape(str(item.get('source') or 'allowed_paths'))}\" "
            f"exists=\"{str(bool(item.get('exists'))).lower()}\" />"
        )
    lines.append("  </active_directories>")


def _append_git_context(lines: list[str], git_context: dict[str, Any]) -> None:
    git_detected = bool(git_context.get("detected"))
    query_related = bool(git_context.get("query_related"))
    status_available = bool(git_context.get("status_available", git_detected))

    lines.append(
        "  <git_context "
        f"detected=\"{str(git_detected).lower()}\" "
        f"query_related=\"{str(query_related).lower()}\" "
        f"status_available=\"{str(status_available).lower()}\">"
    )

    if git_detected:
        lines.append(f"    <repo_root>{escape(str(git_context.get('repo_root') or ''))}</repo_root>")
        lines.append(f"    <source_role>{escape(str(git_context.get('source_role') or 'unknown'))}</source_role>")
        if git_context.get("source_path"):
            lines.append(f"    <source_path>{escape(str(git_context.get('source_path')))}</source_path>")

        if status_available:
            lines.append(f"    <branch>{escape(str(git_context.get('branch') or 'unknown'))}</branch>")
            lines.append(f"    <head_oid>{escape(str(git_context.get('head_oid') or 'unknown'))}</head_oid>")
            lines.append(f"    <upstream>{escape(str(git_context.get('upstream') or 'NONE'))}</upstream>")
            lines.append(f"    <ahead>{int(git_context.get('ahead') or 0)}</ahead>")
            lines.append(f"    <behind>{int(git_context.get('behind') or 0)}</behind>")
            lines.append(f"    <dirty>{str(bool(git_context.get('dirty'))).lower()}</dirty>")
            lines.append(
                "    <changes "
                f"staged=\"{int(git_context.get('staged') or 0)}\" "
                f"unstaged=\"{int(git_context.get('unstaged') or 0)}\" "
                f"untracked=\"{int(git_context.get('untracked') or 0)}\" />"
            )
        else:
            lines.append(f"    <status_error>{escape(str(git_context.get('error') or 'unknown'))}</status_error>")
    else:
        lines.append(f"    <reason>{escape(str(git_context.get('reason') or 'not_detected'))}</reason>")

    lines.append("  </git_context>")


def _append_dynamic_search_context(lines: list[str], query_search_context: dict[str, Any]) -> None:
    qs_enabled = bool(query_search_context.get("enabled", True))
    qs_executed = bool(query_search_context.get("executed", False))
    qs_error = query_search_context.get("error")
    qs_reason = query_search_context.get("reason")
    qs_root = query_search_context.get("search_root")
    qs_terms = query_search_context.get("terms") or []
    qs_matches = query_search_context.get("matches") or []

    lines.append(
        "  <dynamic_search_context "
        f"enabled=\"{str(qs_enabled).lower()}\" "
        f"executed=\"{str(qs_executed).lower()}\" "
        f"match_count=\"{len(qs_matches)}\">"
    )
    lines.append(f"    <search_root>{escape(str(qs_root)) if qs_root else 'NONE'}</search_root>")
    if qs_reason:
        lines.append(f"    <reason>{escape(str(qs_reason))}</reason>")
    if qs_error:
        lines.append(f"    <error>{escape(str(qs_error))}</error>")

    lines.append(f"    <terms total=\"{len(qs_terms)}\">")
    for term in qs_terms:
        lines.append(f"      <term>{escape(str(term))}</term>")
    lines.append("    </terms>")

    lines.append(f"    <matches total=\"{len(qs_matches)}\">")
    for item in qs_matches:
        lines.append(
            "      <match "
            f"path=\"{escape(str(item.get('path') or ''))}\" "
            f"line=\"{int(item.get('line') or 0)}\" "
            f"term=\"{escape(str(item.get('term') or ''))}\">"
            f"{escape(str(item.get('snippet') or ''))}</match>"
        )
    lines.append("    </matches>")
    lines.append("  </dynamic_search_context>")


def _append_bound_filesystem_tools(lines: list[str], tool_summary: dict[str, Any]) -> None:
    count = tool_summary["count"]
    total_allowed = tool_summary["total_allowed_tools"]
    lines.append(f"  <bound_filesystem_tools total=\"{count}\" allowed_tools_total=\"{total_allowed}\">")

    for tool in tool_summary["tools"]:
        lines.append(
            "    <tool "
            f"name=\"{escape(tool['name'])}\" "
            f"category=\"{escape(tool['category'])}\" "
            f"filesystem_action=\"{escape(tool['filesystem_action'])}\" "
            f"effective_policy=\"{escape(tool['effective_policy'])}\" />"
        )
    lines.append("  </bound_filesystem_tools>")


def _append_viewport_sessions(lines: list[str], viewport_summary: dict[str, Any]) -> None:
    sessions = viewport_summary.get("sessions", [])
    lines.append(f"  <viewport_sessions total=\"{viewport_summary.get('count', 0)}\">")
    for session in sessions:
        lines.append(
            "    <session "
            f"id=\"{escape(str(session.get('session_id') or ''))}\" "
            f"type=\"{escape(str(session.get('slot_type') or 'unknown'))}\" "
            f"status=\"{escape(str(session.get('status') or 'unknown'))}\" "
            f"active=\"{str(bool(session.get('is_active'))).lower()}\" "
            f"updated_at_utc=\"{escape(str(session.get('updated_at') or ''))}\">"
        )

        if session.get("slot_type") == "file":
            file_path = session.get("file_path")
            if file_path:
                lines.append(f"      <file_path>{escape(str(file_path))}</file_path>")
            cursor_line = session.get("cursor_line")
            cursor_col = session.get("cursor_column")
            if cursor_line is not None and cursor_col is not None:
                lines.append(f"      <cursor line=\"{cursor_line}\" column=\"{cursor_col}\" />")
            lines.append(f"      <readonly>{str(bool(session.get('readonly'))).lower()}</readonly>")
            lines.append(f"      <is_modified>{str(bool(session.get('is_modified'))).lower()}</is_modified>")

        lines.append("    </session>")

    lines.append("  </viewport_sessions>")


def _append_recent_files(lines: list[str], recent_files: list[dict[str, Any]], *, hide_empty_fields: bool) -> None:
    if hide_empty_fields and not recent_files:
        return
    lines.append(f"  <recent_files total=\"{len(recent_files)}\">")
    for item in recent_files:
        source = str(item.get("source") or "recent")
        lines.append(
            f"    <file path=\"{escape(str(item.get('path') or ''))}\" "
            f"mtime_utc=\"{escape(str(item.get('mtime') or ''))}\" "
            f"source=\"{escape(source)}\" />"
        )
    lines.append("  </recent_files>")


def _append_work_coordination(lines: list[str], work_coordination: dict[str, Any], *, hide_empty_fields: bool) -> None:
    enabled = bool(work_coordination.get("enabled", False))
    claims = work_coordination.get("claims") or []
    conflicts = work_coordination.get("conflicts") or []
    focus_files = work_coordination.get("focus_files") or []
    avoid_files = work_coordination.get("avoid_files") or []

    if hide_empty_fields and (not enabled) and not claims and not conflicts and not focus_files and not avoid_files:
        return

    lines.append(
        "  <work_coordination "
        f"enabled=\"{str(enabled).lower()}\" "
        f"claim_count=\"{int(work_coordination.get('claim_count') or 0)}\" "
        f"conflict_count=\"{int(work_coordination.get('conflict_count') or 0)}\">"
    )

    lines.append(f"    <focus_files total=\"{len(focus_files)}\">")
    for item in focus_files:
        lines.append(
            "      <file "
            f"path=\"{escape(str(item.get('path') or ''))}\" "
            f"reason=\"{escape(str(item.get('reason') or 'recent'))}\" />"
        )
    lines.append("    </focus_files>")

    lines.append(f"    <avoid_overlap total=\"{len(avoid_files)}\">")
    for item in avoid_files:
        lines.append(
            "      <file "
            f"path=\"{escape(str(item.get('path') or ''))}\" "
            f"reason=\"{escape(str(item.get('reason') or 'contested'))}\" />"
        )
    lines.append("    </avoid_overlap>")

    lines.append(f"    <claims total=\"{len(claims)}\">")
    for claim in claims:
        lines.append(
            "      <claim "
            f"path=\"{escape(str(claim.get('path') or ''))}\" "
            f"status=\"{escape(str(claim.get('status') or 'open'))}\" "
            f"session_count=\"{int(claim.get('session_count') or 0)}\" "
            f"modified_sessions=\"{int(claim.get('modified_sessions') or 0)}\" "
            f"active_sessions=\"{int(claim.get('active_sessions') or 0)}\" "
            f"updated_at_utc=\"{escape(str(claim.get('updated_at') or ''))}\" />"
        )
    lines.append("    </claims>")

    lines.append(f"    <conflicts total=\"{len(conflicts)}\">")
    for conflict in conflicts:
        lines.append(
            "      <conflict "
            f"path=\"{escape(str(conflict.get('path') or ''))}\" "
            f"session_count=\"{int(conflict.get('session_count') or 0)}\" "
            f"modified_sessions=\"{int(conflict.get('modified_sessions') or 0)}\" />"
        )
    lines.append("    </conflicts>")

    lines.append("  </work_coordination>")


def _append_path_hints(lines: list[str], path_hints: dict[str, Any]) -> None:
    query_tokens = path_hints.get("query_path_tokens", [])
    resolved_candidates = path_hints.get("resolved_candidates", [])
    search_anchor = path_hints.get("search_anchor")

    lines.append("  <path_hints>")
    lines.append(f"    <query_tokens total=\"{len(query_tokens)}\">")
    for token in query_tokens:
        lines.append(f"      <token>{escape(str(token))}</token>")
    lines.append("    </query_tokens>")

    lines.append(f"    <resolved_candidates total=\"{len(resolved_candidates)}\">")
    for candidate in resolved_candidates:
        lines.append(
            "      <candidate "
            f"token=\"{escape(str(candidate.get('token') or ''))}\" "
            f"path=\"{escape(str(candidate.get('resolved_path') or ''))}\" "
            f"kind=\"{escape(str(candidate.get('kind') or 'unknown'))}\" "
            f"exists=\"{str(bool(candidate.get('exists'))).lower()}\" />"
        )
    lines.append("    </resolved_candidates>")
    lines.append(f"    <search_anchor>{escape(str(search_anchor)) if search_anchor else 'NONE'}</search_anchor>")
    lines.append("  </path_hints>")


def _append_guidelines(lines: list[str]) -> None:
    lines.extend(
        [
            "  <filesystem_guidelines>",
            "    <rule>허용된 경로 목록은 이미 제공되므로, 가능하면 중복 조회 도구 호출을 줄인다.</rule>",
            "    <rule>이 섹션은 파일시스템 정책의 시스템 상태를 설명하는 컨텍스트이며, 의사결정 세계관 인지에 사용한다.</rule>",
            "    <rule>effective_policy=require_approval는 사용자 설득/행동 지시가 아니라 시스템 승인 파이프라인 상태 표기다.</rule>",
            "    <rule>effective_policy=deny 및 read_only는 시스템 정책 경계를 나타내는 상태 정보다.</rule>",
            "    <rule>사용자가 경로를 명시하면 path_hints.search_anchor를 시작점으로 list/search/read를 수행한다.</rule>",
            "    <rule>read_only=true면 변경 작업(create/edit/write/delete/move)을 시도하지 않는다.</rule>",
            "  </filesystem_guidelines>",
        ]
    )

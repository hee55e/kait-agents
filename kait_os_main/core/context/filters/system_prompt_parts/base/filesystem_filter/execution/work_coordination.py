from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _normalize_path(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        return str(Path(raw).expanduser().resolve(strict=False))
    except Exception:
        return raw


def _parse_epoch(value: Any, *, fallback_path: str | None = None) -> float:
    if isinstance(value, (int, float)):
        return float(value)

    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()

    if isinstance(value, str):
        text = value.strip()
        if text:
            try:
                if text.endswith("Z"):
                    text = text[:-1] + "+00:00"
                parsed = datetime.fromisoformat(text)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed.timestamp()
            except Exception:
                pass

    if fallback_path:
        try:
            return float(Path(fallback_path).stat().st_mtime)
        except Exception:
            return 0.0
    return 0.0


def _iso_from_epoch(epoch: float) -> str:
    if epoch <= 0:
        return ""
    try:
        return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()
    except Exception:
        return ""


def _coerce_recent_item(item: dict[str, Any], *, source_fallback: str) -> dict[str, Any] | None:
    path = _normalize_path(item.get("path"))
    if not path:
        return None

    epoch = _parse_epoch(item.get("mtime_epoch"), fallback_path=path)
    if epoch <= 0:
        epoch = _parse_epoch(item.get("mtime"), fallback_path=path)
    mtime = str(item.get("mtime") or "").strip() or _iso_from_epoch(epoch)

    payload: dict[str, Any] = {
        "path": path,
        "mtime_epoch": epoch,
        "mtime": mtime,
        "source": str(item.get("source") or source_fallback),
    }
    if item.get("session_id"):
        payload["session_id"] = str(item.get("session_id"))
    if "is_modified" in item:
        payload["is_modified"] = bool(item.get("is_modified"))
    if "is_active" in item:
        payload["is_active"] = bool(item.get("is_active"))
    return payload


def collect_viewport_file_activity(
    *,
    viewport_summary: dict[str, Any],
    max_files: int,
) -> list[dict[str, Any]]:
    if max_files <= 0:
        return []

    sessions = viewport_summary.get("sessions")
    if not isinstance(sessions, list):
        return []

    items: list[dict[str, Any]] = []
    for session in sessions:
        if not isinstance(session, dict):
            continue
        if str(session.get("slot_type") or "") != "file":
            continue

        path = _normalize_path(session.get("file_path"))
        if not path:
            continue

        is_modified = bool(session.get("is_modified"))
        is_active = bool(session.get("is_active"))
        epoch = _parse_epoch(session.get("updated_at"), fallback_path=path)
        mtime = str(session.get("updated_at") or "").strip() or _iso_from_epoch(epoch)
        source = "viewport_modified" if is_modified else ("viewport_active" if is_active else "viewport_open")

        items.append(
            {
                "path": path,
                "mtime_epoch": epoch,
                "mtime": mtime,
                "source": source,
                "session_id": str(session.get("session_id") or ""),
                "is_modified": is_modified,
                "is_active": is_active,
            }
        )

    items.sort(
        key=lambda item: (
            1 if item.get("is_modified") else 0,
            1 if item.get("is_active") else 0,
            float(item.get("mtime_epoch") or 0.0),
        ),
        reverse=True,
    )
    return items[:max_files]


def merge_recent_files_with_activity(
    *,
    recent_files: list[dict[str, Any]],
    viewport_activity: list[dict[str, Any]],
    recent_files_limit: int,
    prioritize_activity: bool,
) -> list[dict[str, Any]]:
    if recent_files_limit <= 0:
        return []

    merged_by_path: dict[str, dict[str, Any]] = {}

    def _merge_item(item: dict[str, Any], *, source_fallback: str) -> None:
        normalized = _coerce_recent_item(item, source_fallback=source_fallback)
        if not normalized:
            return

        path = normalized["path"]
        existing = merged_by_path.get(path)
        if existing is None:
            merged_by_path[path] = normalized
            return

        # Viewport activity는 사용자의 현재 작업 신호이므로 보존 우선순위를 높게 둔다.
        incoming_is_viewport = str(normalized.get("source") or "").startswith("viewport_")
        existing_is_viewport = str(existing.get("source") or "").startswith("viewport_")
        if prioritize_activity and incoming_is_viewport and not existing_is_viewport:
            merged_by_path[path] = normalized
            return

        if float(normalized.get("mtime_epoch") or 0.0) > float(existing.get("mtime_epoch") or 0.0):
            merged_by_path[path] = normalized

    for item in recent_files or []:
        if isinstance(item, dict):
            _merge_item(item, source_fallback="git_status")
    for item in viewport_activity or []:
        if isinstance(item, dict):
            _merge_item(item, source_fallback="viewport_open")

    merged = list(merged_by_path.values())
    if prioritize_activity:
        def _score(item: dict[str, Any]) -> tuple[int, float]:
            source = str(item.get("source") or "")
            if source == "viewport_modified":
                priority = 3
            elif source == "viewport_active":
                priority = 2
            elif source.startswith("viewport_"):
                priority = 1
            else:
                priority = 0
            return (priority, float(item.get("mtime_epoch") or 0.0))

        merged.sort(key=_score, reverse=True)
    else:
        merged.sort(key=lambda item: float(item.get("mtime_epoch") or 0.0), reverse=True)

    return merged[:recent_files_limit]


def build_work_coordination_context(
    *,
    viewport_activity: list[dict[str, Any]],
    recent_files: list[dict[str, Any]],
    max_claims: int,
    max_conflicts: int,
    max_focus_files: int,
) -> dict[str, Any]:
    by_path: dict[str, dict[str, Any]] = {}
    for item in viewport_activity or []:
        if not isinstance(item, dict):
            continue
        path = _normalize_path(item.get("path"))
        if not path:
            continue

        bucket = by_path.setdefault(
            path,
            {
                "path": path,
                "session_ids": set(),
                "active_sessions": 0,
                "modified_sessions": 0,
                "latest_epoch": 0.0,
            },
        )
        session_id = str(item.get("session_id") or "").strip()
        if session_id:
            bucket["session_ids"].add(session_id)
        if bool(item.get("is_active")):
            bucket["active_sessions"] += 1
        if bool(item.get("is_modified")):
            bucket["modified_sessions"] += 1
        epoch = float(item.get("mtime_epoch") or 0.0)
        if epoch > float(bucket["latest_epoch"]):
            bucket["latest_epoch"] = epoch

    claims_all: list[dict[str, Any]] = []
    for bucket in by_path.values():
        modified = int(bucket["modified_sessions"])
        active = int(bucket["active_sessions"])
        if modified > 0:
            status = "modified"
        elif active > 0:
            status = "active"
        else:
            status = "open"

        claims_all.append(
            {
                "path": bucket["path"],
                "session_count": len(bucket["session_ids"]),
                "active_sessions": active,
                "modified_sessions": modified,
                "status": status,
                "updated_at": _iso_from_epoch(float(bucket["latest_epoch"])),
                "mtime_epoch": float(bucket["latest_epoch"]),
            }
        )

    claims_all.sort(
        key=lambda item: (
            int(item.get("modified_sessions") or 0),
            int(item.get("active_sessions") or 0),
            float(item.get("mtime_epoch") or 0.0),
        ),
        reverse=True,
    )

    conflicts_all = [item for item in claims_all if int(item.get("session_count") or 0) > 1]
    conflicts_all.sort(
        key=lambda item: (
            int(item.get("modified_sessions") or 0),
            int(item.get("session_count") or 0),
            float(item.get("mtime_epoch") or 0.0),
        ),
        reverse=True,
    )

    focus_files: list[dict[str, Any]] = []
    seen_focus_paths: set[str] = set()
    for claim in claims_all:
        path = str(claim.get("path") or "")
        if not path or path in seen_focus_paths:
            continue
        reason = "active_modified" if claim.get("status") == "modified" else "active_context"
        focus_files.append({"path": path, "reason": reason})
        seen_focus_paths.add(path)
        if len(focus_files) >= max(0, max_focus_files):
            break

    if len(focus_files) < max(0, max_focus_files):
        for item in recent_files or []:
            if not isinstance(item, dict):
                continue
            path = _normalize_path(item.get("path"))
            if not path or path in seen_focus_paths:
                continue
            source = str(item.get("source") or "recent")
            focus_files.append({"path": path, "reason": source})
            seen_focus_paths.add(path)
            if len(focus_files) >= max(0, max_focus_files):
                break

    avoid_files = [
        {"path": str(conflict.get("path") or ""), "reason": "contested"}
        for conflict in conflicts_all[: max(0, max_conflicts)]
        if conflict.get("path")
    ]

    claims_limit = max(0, max_claims)
    return {
        "enabled": True,
        "claim_count": len(claims_all),
        "conflict_count": len(conflicts_all),
        "claims": claims_all[:claims_limit],
        "conflicts": conflicts_all[: max(0, max_conflicts)],
        "focus_files": focus_files[: max(0, max_focus_files)],
        "avoid_files": avoid_files,
    }

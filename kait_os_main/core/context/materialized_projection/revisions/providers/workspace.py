from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from typing import Any

from kait_os_main.core.context.materialized_projection.contracts import RevisionDependency
from kait_os_main.core.context.materialized_projection.keying import stable_projection_digest
from kait_os_main.core.context.materialized_projection.revisions.base import (
    RevisionProviderContext,
    RevisionProviderResult,
)


def _file_content_hash(path: Path, *, max_bytes: int = 2_000_000) -> str:
    try:
        stat = path.stat()
        if not path.is_file() or stat.st_size > max_bytes:
            return ""
        digest = sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except Exception:
        return ""


def _coerce_bool(value: Any, *, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "on", "yes"}:
            return True
        if normalized in {"0", "false", "off", "no"}:
            return False
    return default


def _coerce_int(value: Any, *, default: int, minimum: int) -> int:
    try:
        coerced = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, coerced)


def _normalize_focus_paths(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple, set)):
        return []
    normalized: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, (str, Path)):
            continue
        text = str(item).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        normalized.append(text)
    return normalized


def compute_workspace_projection_config_fingerprint(workspace_cfg: dict[str, Any]) -> str:
    """Fingerprint focus-rendering config that affects workspace projection text.

    Broad directory and active-file scans are intentionally not represented here;
    the provider fails closed for those modes until there is a source-owned
    workspace index revision. This fingerprint only covers focus-file rendering
    semantics that can be proven from explicit files plus config.
    """

    content_options = workspace_cfg.get("content_options") if isinstance(workspace_cfg.get("content_options"), dict) else {}
    scan_options = workspace_cfg.get("scan_options") if isinstance(workspace_cfg.get("scan_options"), dict) else {}
    return stable_projection_digest(
        {
            "workspace_projection_semantics": "focus_files_only_v1",
            "content_options": {
                "include_full_content": _coerce_bool(
                    content_options.get("include_full_content"),
                    default=True,
                ),
                "max_total_length": _coerce_int(
                    content_options.get("max_total_length"),
                    default=300000,
                    minimum=0,
                ),
                "focus_file_summary_length": _coerce_int(
                    content_options.get("focus_file_summary_length"),
                    default=0,
                    minimum=0,
                ),
                "max_focus_file_chars": _coerce_int(
                    content_options.get("max_focus_file_chars"),
                    default=0,
                    minimum=0,
                ),
            },
            "scan_options": {
                "max_file_size": str(scan_options.get("max_file_size", "500KB")),
            },
        }
    )


def compute_workspace_focus_revision(
    *,
    root_path: str | Path,
    focus_paths: list[str] | tuple[str, ...],
    config_fingerprint: str | None = None,
    content_hash_max_bytes: int = 2_000_000,
) -> str:
    """Compute a deterministic revision for selected workspace focus files.

    This helper intentionally scopes itself to explicit focus paths. Broad tree
    scans/symbol indexes need a separate workspace index revision before rollout.
    The caller must choose a hashing envelope that covers every file the filter
    can actually render; the revision is not a freshness proof otherwise.
    """

    root = Path(root_path).expanduser().resolve()
    payload: list[dict[str, Any]] = []
    normalized_focus_paths = _normalize_focus_paths(focus_paths)
    for raw_focus in normalized_focus_paths:
        path = (root / raw_focus).expanduser().resolve()
        entry: dict[str, Any] = {
            "focus": raw_focus,
            "path": str(path),
            "exists": path.exists(),
            "is_file": path.is_file(),
            "is_dir": path.is_dir(),
        }
        try:
            stat = path.stat()
            entry.update(
                {
                    "mtime_ns": stat.st_mtime_ns,
                    "size": stat.st_size,
                    "content_hash": _file_content_hash(
                        path,
                        max_bytes=max(int(content_hash_max_bytes), 0),
                    ),
                }
            )
        except Exception:
            entry.update({"mtime_ns": None, "size": None, "content_hash": ""})
        payload.append(entry)
    return stable_projection_digest(
        {
            "root_path": str(root),
            "focus": payload,
            "config_fingerprint": config_fingerprint,
        }
    )


class WorkspaceSnapshotRevisionProvider:
    """Focus-file workspace snapshot provider.

    This provider deliberately fails closed for broad directory/active-file scans
    until a source-owned workspace index revision exists.
    """

    name = "workspace_focus_revision"

    async def resolve(self, context: RevisionProviderContext) -> RevisionProviderResult:
        state = context.pipeline_state if isinstance(context.pipeline_state, dict) else {}
        workspace_cfg = None
        processor_config = getattr(context.processor, "config", None)
        if isinstance(processor_config, dict):
            workspace_cfg = processor_config.get("workspace_filter")
        if not isinstance(workspace_cfg, dict):
            return RevisionProviderResult(
                RevisionDependency(name=self.name, value="unconfigured", source="workspace", status="unknown")
            )
        if not _coerce_bool(workspace_cfg.get("enabled"), default=True):
            return RevisionProviderResult(
                RevisionDependency(name=self.name, value="disabled", source="workspace", status="unknown")
            )

        raw_root_path = workspace_cfg.get("root_path")
        root_path = str(raw_root_path).strip() if isinstance(raw_root_path, (str, Path)) else ""
        if not root_path:
            return RevisionProviderResult(
                RevisionDependency(name=self.name, value="unconfigured", source="workspace", status="unknown")
            )

        root = Path(root_path).expanduser().resolve()
        if not root.exists() or not root.is_dir():
            return RevisionProviderResult(
                RevisionDependency(name=self.name, value="root_unavailable", source="workspace", status="unknown")
            )

        display_options = workspace_cfg.get("display_options") if isinstance(workspace_cfg.get("display_options"), dict) else {}
        if _coerce_bool(display_options.get("show_directory_structure"), default=False) or _coerce_bool(
            display_options.get("show_active_files"),
            default=False,
        ):
            return RevisionProviderResult(
                RevisionDependency(
                    name=self.name,
                    value="broad_scan_requires_workspace_index",
                    source="workspace_focus_fingerprint",
                    status="unknown",
                )
            )

        normalized_focus_paths = _normalize_focus_paths(workspace_cfg.get("focus"))
        if not normalized_focus_paths:
            return RevisionProviderResult(
                RevisionDependency(
                    name=self.name,
                    value="no_focus_files",
                    source="workspace_focus_fingerprint",
                    status="unknown",
                )
            )

        from kait_os_main.core.context.filters.system_prompt_parts.base.workspace_filter.workspace_filter import (
            WorkspaceFilter,
        )

        max_renderable_file_size = WorkspaceFilter(None)._parse_size(
            (workspace_cfg.get("scan_options") or {}).get("max_file_size", "500KB")
            if isinstance(workspace_cfg.get("scan_options"), dict)
            else "500KB"
        )
        for raw_focus in normalized_focus_paths:
            focus_path = (root / raw_focus).resolve()
            try:
                focus_path.relative_to(root)
                stat = focus_path.stat()
            except Exception:
                return RevisionProviderResult(
                    RevisionDependency(
                        name=self.name,
                        value="focus_unavailable",
                        source="workspace_focus_fingerprint",
                        status="unknown",
                    )
                )
            if not focus_path.is_file():
                return RevisionProviderResult(
                    RevisionDependency(
                        name=self.name,
                        value="focus_not_file",
                        source="workspace_focus_fingerprint",
                        status="unknown",
                    )
                )
            if not _file_content_hash(
                focus_path,
                max_bytes=max_renderable_file_size,
            ):
                return RevisionProviderResult(
                    RevisionDependency(
                        name=self.name,
                        value="focus_content_unfingerprinted",
                        source="workspace_focus_fingerprint",
                        status="unknown",
                    )
                )

        config_fingerprint = stable_projection_digest(
            {
                "provider_config": compute_workspace_projection_config_fingerprint(workspace_cfg),
                "state_config": state.get("workspace_projection_config_fingerprint"),
            }
        )
        return RevisionProviderResult(
            RevisionDependency(
                name=self.name,
                value=compute_workspace_focus_revision(
                    root_path=root,
                    focus_paths=normalized_focus_paths,
                    config_fingerprint=config_fingerprint,
                    content_hash_max_bytes=max_renderable_file_size,
                ),
                source="workspace_focus_fingerprint",
                status="fresh",
            )
        )


__all__ = [
    "WorkspaceSnapshotRevisionProvider",
    "compute_workspace_focus_revision",
    "compute_workspace_projection_config_fingerprint",
]

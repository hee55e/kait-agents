from __future__ import annotations

from types import SimpleNamespace
from typing import Any


async def mutate_execution_input_data_for_user(
    db: Any,
    **kwargs: Any,
) -> bool | None:
    """Preserve the central mutation owner's live module/monkeypatch boundary."""

    from kait_os_main.services.execution import parent_session_snapshot_lifecycle

    return await parent_session_snapshot_lifecycle.mutate_execution_input_data_for_user(
        db,
        **kwargs,
    )


def get_browser_use_source_api() -> Any:
    from kait_os_main.services.browser.browser_use_source import (
        configure_browser_dependency_logging,
        ensure_browser_use_source,
        import_browser_use_module,
    )

    return SimpleNamespace(
        configure_browser_dependency_logging=configure_browser_dependency_logging,
        ensure_browser_use_source=ensure_browser_use_source,
        import_browser_use_module=import_browser_use_module,
    )


def get_browser_runtime_artifacts_api() -> Any:
    from kait_os_main.services.browser.runtime_artifacts import (
        _files_root,
        _safe_session_id,
        _screenshot_root,
        _session_screenshot_dir,
        materialize_browser_page_overview_bytes,
        materialize_browser_screenshot_base64,
        materialize_browser_screenshot_bytes,
    )

    return SimpleNamespace(
        _files_root=_files_root,
        _safe_session_id=_safe_session_id,
        _screenshot_root=_screenshot_root,
        _session_screenshot_dir=_session_screenshot_dir,
        materialize_browser_page_overview_bytes=materialize_browser_page_overview_bytes,
        materialize_browser_screenshot_base64=materialize_browser_screenshot_base64,
        materialize_browser_screenshot_bytes=materialize_browser_screenshot_bytes,
    )


def get_browser_snapshot_api() -> Any:
    from kait_os_main.services.browser.snapshot import build_browser_viewport_metrics_script

    return SimpleNamespace(build_browser_viewport_metrics_script=build_browser_viewport_metrics_script)


def get_git_service_api() -> Any:
    from kait_os_main.services.git import GitService, GitServiceError, GitStatusSummary, to_plain_data

    return SimpleNamespace(
        GitService=GitService,
        GitServiceError=GitServiceError,
        GitStatusSummary=GitStatusSummary,
        to_plain_data=to_plain_data,
    )

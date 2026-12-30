from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from kait_os_main.core.runtime import service_ports
from kait_os_main.core.viewport.base import BaseViewportSession, ViewportSessionStatus

logger = logging.getLogger(__name__)
_GIT_DIFF_REVIEW_STREAM_STOP_EVENT = "__git_diff_review_stream_stop__"
_GIT_DIFF_REVIEW_INITIAL_DISCOVERY_WAIT_SECONDS = 0.5
_GIT_DIFF_REVIEW_STOP_WAIT_SECONDS = 0.35


def _git_api() -> Any:
    return service_ports.get_git_service_api()


def _git_service_error_type() -> type[Exception]:
    error_type = _git_api().GitServiceError
    if not isinstance(error_type, type) or not issubclass(error_type, Exception):
        raise TypeError("git_service_api.GitServiceError must be an Exception type")
    return error_type


def _git_service_error(error_code: str, message: str, **kwargs: Any) -> Exception:
    return _git_service_error_type()(error_code, message, **kwargs)


def _to_plain_data(value: Any) -> Any:
    return _git_api().to_plain_data(value)


@dataclass
class GitDiffReviewSessionState:
    selected_repo_id: str | None = None
    repositories: list[dict[str, Any]] = field(default_factory=list)
    status_by_repo: dict[str, dict[str, Any]] = field(default_factory=dict)
    selected_file_path: str | None = None
    selected_diff_kind: Literal["unstaged", "staged"] = "unstaged"
    last_refresh_at: str | None = None
    last_error: dict[str, Any] | None = None
    discovery_loading: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "selected_repo_id": self.selected_repo_id,
            "repositories": self.repositories,
            "status_by_repo": self.status_by_repo,
            "selected_file_path": self.selected_file_path,
            "selected_diff_kind": self.selected_diff_kind,
            "last_refresh_at": self.last_refresh_at,
            "last_error": self.last_error,
            "discovery_loading": self.discovery_loading,
        }


class GitDiffReviewViewportSession(BaseViewportSession):
    """Viewport session for Git Diff Review / Source Control."""

    slot_type = "git_diff_review"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._state = GitDiffReviewSessionState(
            selected_repo_id=self.config.get("initial_repo_id") or self.config.get("repo_id"),
            selected_file_path=self.config.get("initial_path") or self.config.get("path"),
            selected_diff_kind=self.config.get("initial_diff_kind") or self.config.get("diff_kind") or "unstaged",
        )
        if self._state.selected_diff_kind not in ("unstaged", "staged"):
            self._state.selected_diff_kind = "unstaged"
        self._service: Any | None = None
        self._event_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        self._discovery_task: asyncio.Task[None] | None = None
        self._discovery_cancel_event = threading.Event()

    async def start(self) -> None:
        self._service = await _git_api().GitService.from_context(self.config)
        self._running = True
        self.status = ViewportSessionStatus.RUNNING
        seeded_repository = self.service.seed_preferred_repository(
            refresh_status_counts=bool(self.config.get("initial_refresh", False)),
        )
        if seeded_repository is not None:
            self._state.repositories = _to_plain_data([seeded_repository])
            self._state.selected_repo_id = self._state.selected_repo_id or seeded_repository.repo_id
        self._state.discovery_loading = True
        self._discovery_task = asyncio.create_task(self._run_repository_discovery(refresh=bool(self.config.get("initial_refresh", False))))
        timeout_seconds = min(
            self.service.limits.repository_discovery_result_timeout_seconds,
            _GIT_DIFF_REVIEW_INITIAL_DISCOVERY_WAIT_SECONDS,
        )
        if seeded_repository is None:
            try:
                await asyncio.wait_for(asyncio.shield(self._discovery_task), timeout=timeout_seconds)
            except TimeoutError:
                logger.warning(
                    "Git diff review initial discovery did not finish within %.2fs; session will stream results later",
                    timeout_seconds,
                )
        self.update_state(**self._build_state_event())

    async def stop(self) -> None:
        self._running = False
        self.status = ViewportSessionStatus.STOPPED
        self._state.discovery_loading = False
        self._discovery_cancel_event.set()
        if self._discovery_task and not self._discovery_task.done():
            try:
                await asyncio.wait_for(
                    asyncio.shield(self._discovery_task),
                    timeout=_GIT_DIFF_REVIEW_STOP_WAIT_SECONDS,
                )
            except TimeoutError:
                # Do not let a Git scan or a Git CLI timeout hold viewport close.
                # The cooperative cancel_event is already set; cancelling the
                # asyncio task detaches the session lifecycle from any remaining
                # worker-thread cleanup.
                self._discovery_task.cancel()
                await asyncio.gather(self._discovery_task, return_exceptions=True)
        self.update_state(**self._build_state_event())
        self._wake_stream_waiters_for_stop()

    async def stream_updates(self) -> AsyncIterator[dict[str, Any]]:
        yield self._build_state_event()
        while self._running:
            try:
                event = await asyncio.wait_for(self._event_queue.get(), timeout=15)
                if event.get("type") == _GIT_DIFF_REVIEW_STREAM_STOP_EVENT or not self._running:
                    break
                yield event
            except TimeoutError:
                if not self._running:
                    break
                yield {"type": "keepalive", "timestamp": datetime.now(UTC).isoformat()}

    async def handle_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        GitServiceError = _git_service_error_type()
        try:
            payload = params or {}
            if action == "list_repositories":
                return await self._action_list_repositories(payload)
            if action == "select_repository":
                return await self._action_select_repository(payload)
            if action == "refresh":
                return await self._action_refresh(payload)
            if action == "get_status":
                return await self._action_get_status(payload)
            if action == "get_file_diff":
                return await self._action_get_file_diff(payload)
            if action == "stage_file":
                return await self._action_stage_file(payload)
            if action == "unstage_file":
                return await self._action_unstage_file(payload)
            return {"success": False, "ok": False, "type": "git_error", "error_code": "unknown_action", "error": f"Unknown action: {action}"}
        except GitServiceError as exc:
            self._record_error(exc)
            await self._push_event("git_error", exc.to_response())
            return exc.to_response()
        except Exception as exc:  # pragma: no cover - defensive normalization
            logger.error("Git diff review action '%s' failed: %s", action, exc, exc_info=True)
            error = _git_service_error("git_command_failed", "Git viewport action failed.")
            self._record_error(error)
            await self._push_event("git_error", error.to_response())
            return error.to_response()

    async def _action_list_repositories(self, params: dict[str, Any]) -> dict[str, Any]:
        refresh = bool(params.get("refresh", False))
        had_running_discovery = self._discovery_task is not None and not self._discovery_task.done()
        if refresh or self._discovery_task is None:
            await self._ensure_discovery_task(refresh=refresh)
        if self._discovery_task and not self._discovery_task.done() and not had_running_discovery:
            try:
                await asyncio.wait_for(
                    asyncio.shield(self._discovery_task),
                    timeout=self.service.limits.repository_discovery_result_timeout_seconds,
                )
            except TimeoutError:
                pass
        if self._discovery_task and not self._discovery_task.done():
            return {
                "success": True,
                "ok": True,
                "type": "git_repositories",
                "repositories": self._state.repositories,
                "selected_repo_id": self._state.selected_repo_id,
                "loading": not bool(self._state.repositories),
                "discovery_loading": True,
            }
        if self._state.last_error and not self._state.repositories:
            return dict(self._state.last_error)
        return {
            "success": True,
            "ok": True,
            "type": "git_repositories",
            "repositories": self._state.repositories,
            "selected_repo_id": self._state.selected_repo_id,
            "loading": self._state.discovery_loading,
        }

    async def _action_select_repository(self, params: dict[str, Any]) -> dict[str, Any]:
        repo_id = str(params.get("repo_id") or "").strip()
        if not repo_id:
            raise _git_service_error("repo_not_found", "Repository id is required.")
        repository = self.service.resolve_repository(repo_id)
        self._state.selected_repo_id = repo_id
        response: dict[str, Any] = {
            "success": True,
            "ok": True,
            "type": "git_repository_selected",
            "repository": _to_plain_data(repository),
        }
        if params.get("refresh", True):
            status = self.service.get_status(repo_id)
            self._record_status(status)
            response["status"] = _to_plain_data(status)
            await self._push_status_event(status)
        self.update_state(**self._build_state_event())
        return response

    async def _action_refresh(self, params: dict[str, Any]) -> dict[str, Any]:
        repo_id = self._repo_id_from_params(params)
        status = self.service.get_status(repo_id)
        self._record_status(status)
        self.update_state(**self._build_state_event())
        await self._push_status_event(status)
        return {"success": True, "ok": True, "type": "git_status", "status": _to_plain_data(status)}

    async def _action_get_status(self, params: dict[str, Any]) -> dict[str, Any]:
        repo_id = self._repo_id_from_params(params)
        status = self.service.get_status(repo_id)
        self._record_status(status)
        self.update_state(**self._build_state_event())
        await self._push_status_event(status)
        return {"success": True, "ok": True, "type": "git_status", "status": _to_plain_data(status)}

    async def _action_get_file_diff(self, params: dict[str, Any]) -> dict[str, Any]:
        repo_id = self._repo_id_from_params(params)
        path = str(params.get("path") or "").strip()
        if not path:
            raise _git_service_error("path_not_changed", "Path is required.")
        diff_kind = str(params.get("diff_kind") or self._state.selected_diff_kind or "unstaged")
        if diff_kind not in ("unstaged", "staged"):
            raise _git_service_error("git_command_failed", "diff_kind must be 'unstaged' or 'staged'.")
        diff = self.service.get_file_diff(repo_id=repo_id, path=path, diff_kind=diff_kind)  # type: ignore[arg-type]
        self._state.selected_repo_id = repo_id
        self._state.selected_file_path = diff.path
        self._state.selected_diff_kind = diff.diff_kind
        self.update_state(**self._build_state_event())
        await self._push_event(
            "git_diff_update",
            {"repo_id": repo_id, "path": diff.path, "diff_kind": diff.diff_kind, "diff": _to_plain_data(diff)},
        )
        return {"success": True, "ok": True, "type": "git_file_diff", "diff": _to_plain_data(diff)}

    async def _action_stage_file(self, params: dict[str, Any]) -> dict[str, Any]:
        repo_id = self._repo_id_from_params(params)
        path = str(params.get("path") or "").strip()
        if not path:
            raise _git_service_error("path_not_changed", "Path is required.")
        await self._push_event("git_operation_update", {"repo_id": repo_id, "operation": "stage_file", "status": "running", "message": "Staging file..."})
        result = self.service.stage_file(repo_id=repo_id, path=path)
        self._record_status(result.status)
        self.update_state(**self._build_state_event())
        await self._push_status_event(result.status)
        await self._push_event("git_operation_update", {"repo_id": repo_id, "operation": "stage_file", "status": "succeeded", "message": result.message or "File staged."})
        return {"success": True, "ok": True, "type": "git_mutation_result", "result": _to_plain_data(result)}

    async def _action_unstage_file(self, params: dict[str, Any]) -> dict[str, Any]:
        repo_id = self._repo_id_from_params(params)
        path = str(params.get("path") or "").strip()
        if not path:
            raise _git_service_error("path_not_changed", "Path is required.")
        await self._push_event("git_operation_update", {"repo_id": repo_id, "operation": "unstage_file", "status": "running", "message": "Unstaging file..."})
        result = self.service.unstage_file(repo_id=repo_id, path=path)
        self._record_status(result.status)
        self.update_state(**self._build_state_event())
        await self._push_status_event(result.status)
        await self._push_event("git_operation_update", {"repo_id": repo_id, "operation": "unstage_file", "status": "succeeded", "message": result.message or "File unstaged."})
        return {"success": True, "ok": True, "type": "git_mutation_result", "result": _to_plain_data(result)}

    async def _ensure_discovery_task(self, *, refresh: bool) -> None:
        if self._discovery_task and not self._discovery_task.done():
            return
        self._discovery_cancel_event = threading.Event()
        self._state.discovery_loading = True
        self.update_state(**self._build_state_event())
        self._discovery_task = asyncio.create_task(self._run_repository_discovery(refresh=refresh))
        await asyncio.sleep(0)

    async def _run_repository_discovery(self, *, refresh: bool) -> None:
        GitServiceError = _git_service_error_type()
        try:
            repositories = await asyncio.to_thread(
                self.service.list_repositories,
                refresh=refresh,
                cancel_event=self._discovery_cancel_event,
            )
            if not self._running:
                return
            self._state.discovery_loading = False
            self._state.repositories = _to_plain_data(repositories)
            if self._state.selected_repo_id is None and repositories:
                self._state.selected_repo_id = repositories[0].repo_id
            if self._state.selected_repo_id and refresh:
                status = await asyncio.to_thread(self.service.get_status, self._state.selected_repo_id)
                if not self._running:
                    return
                self._record_status(status)
            self._state.last_error = None
            self._state.discovery_loading = False
            self.update_state(**self._build_state_event())
            await self._push_event(
                "git_repositories_update",
                {
                    "repositories": self._state.repositories,
                    "selected_repo_id": self._state.selected_repo_id,
                    "scanned_at": datetime.now(UTC).isoformat(),
                },
            )
        except asyncio.CancelledError:
            raise
        except GitServiceError as exc:
            self._state.discovery_loading = False
            if not self._running:
                return
            if self._state.repositories:
                # Preferred/current repo bootstrap already made the viewport
                # actionable; broad discovery failure is enrichment failure, not
                # a fatal Source Control startup error.
                terminal_state = self._build_state_event()
                self.update_state(**terminal_state)
                await self._push_event("git_diff_review_state", terminal_state)
                logger.warning("Git diff review background repository discovery failed: %s", exc.message)
                return
            self._record_error(exc)
            await self._push_event("git_error", exc.to_response())
            logger.warning("Git diff review repository discovery failed: %s", exc.message)
        except Exception as exc:  # pragma: no cover - defensive normalization
            self._state.discovery_loading = False
            if not self._running:
                return
            logger.error("Git diff review repository discovery failed: %s", exc, exc_info=True)
            if self._state.repositories:
                terminal_state = self._build_state_event()
                self.update_state(**terminal_state)
                await self._push_event("git_diff_review_state", terminal_state)
                return
            error = _git_service_error("git_command_failed", "Git repository discovery failed.")
            self._record_error(error)
            await self._push_event("git_error", error.to_response())

    @property
    def service(self) -> Any:
        if self._service is None:
            raise _git_service_error("git_command_failed", "Git service is not initialized.")
        return self._service

    def _repo_id_from_params(self, params: dict[str, Any]) -> str:
        repo_id = str(params.get("repo_id") or self._state.selected_repo_id or "").strip()
        if not repo_id:
            raise _git_service_error("repo_not_found", "Repository id is required.")
        return repo_id

    def _record_status(self, status: Any) -> None:
        self._state.status_by_repo[status.repo_id] = _to_plain_data(status)
        self._state.last_refresh_at = status.refreshed_at
        self._state.last_error = None

    def _record_error(self, error: Any) -> None:
        self._state.last_error = error.to_response()
        self.update_state(**self._build_state_event())

    def _build_state_event(self) -> dict[str, Any]:
        return {
            "type": "git_diff_review_state",
            "timestamp": datetime.now(UTC).isoformat(),
            **self._state.to_dict(),
        }

    async def _push_status_event(self, status: Any) -> None:
        await self._push_event("git_status_update", {"repo_id": status.repo_id, "status": _to_plain_data(status)})

    async def _push_event(self, event_type: str, data: dict[str, Any]) -> None:
        event = {"type": event_type, "data": data, "timestamp": datetime.now(UTC).isoformat()}
        try:
            self._event_queue.put_nowait(event)
        except asyncio.QueueFull:
            logger.warning("Git diff review event queue full; dropping %s event", event_type)

    def _wake_stream_waiters_for_stop(self) -> None:
        while True:
            try:
                self._event_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        try:
            self._event_queue.put_nowait({"type": _GIT_DIFF_REVIEW_STREAM_STOP_EVENT, "timestamp": datetime.now(UTC).isoformat()})
        except asyncio.QueueFull:  # pragma: no cover - queue was just drained
            pass

    def get_binding_context(self) -> dict[str, Any]:
        context = super().get_binding_context()
        context["state"].update(self._state.to_dict())
        context["focus_element"] = {
            "element_id": self._state.selected_file_path,
            "element_type": "git_changed_file",
            "current_value": self._state.selected_file_path or "",
            "attributes": {
                "repo_id": self._state.selected_repo_id,
                "diff_kind": self._state.selected_diff_kind,
            },
        }
        return context

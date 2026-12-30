"""Active Tasks Manager for cancellable operations"""

import asyncio
import logging
from uuid import UUID

logger = logging.getLogger(__name__)


class ActiveTasksManager:
    """Manages active async tasks that can be cancelled"""

    def __init__(self):
        # Session ID -> Set of tasks
        self._session_tasks: dict[UUID, set[asyncio.Task]] = {}
        # Request ID -> Task mapping
        self._request_tasks: dict[UUID, asyncio.Task] = {}
        self._lock = asyncio.Lock()

    async def register_task(
        self, session_id: UUID, request_id: UUID | None = None, task: asyncio.Task | None = None
    ) -> asyncio.Task:
        """Register a task for tracking

        Args:
            session_id: World session ID
            request_id: Optional request ID for individual cancellation
            task: The async task to track (if None, gets current task)

        Returns:
            The registered task
        """
        if task is None:
            task = asyncio.current_task()

        if task is None:
            logger.warning("No task to register")
            return None

        async with self._lock:
            # Add to session tasks
            if session_id not in self._session_tasks:
                self._session_tasks[session_id] = set()
            self._session_tasks[session_id].add(task)

            # Add to request tasks if request_id provided
            if request_id:
                self._request_tasks[request_id] = task

            logger.info(f"✅ Registered task for session {session_id}, request {request_id}")

            # Add cleanup callback
            def cleanup_callback(t):
                asyncio.create_task(self._cleanup_task(session_id, request_id, t))

            task.add_done_callback(cleanup_callback)

            return task

    async def _cleanup_task(self, session_id: UUID, request_id: UUID | None, task: asyncio.Task):
        """Clean up completed/cancelled task from registry"""
        async with self._lock:
            # Remove from session tasks
            if session_id in self._session_tasks:
                self._session_tasks[session_id].discard(task)
                if not self._session_tasks[session_id]:
                    del self._session_tasks[session_id]

            # Remove from request tasks
            if request_id and request_id in self._request_tasks:
                if self._request_tasks[request_id] == task:
                    del self._request_tasks[request_id]

            logger.info(f"🧹 Cleaned up task for session {session_id}, request {request_id}")

    async def cancel_request(self, request_id: UUID) -> bool:
        """Cancel a specific request by ID

        Returns:
            True if cancelled, False if not found or already done
        """
        async with self._lock:
            task = self._request_tasks.get(request_id)

            if task and not task.done():
                logger.info(f"🛑 Cancelling request {request_id}")
                task.cancel()
                return True

            logger.warning(f"❌ Request {request_id} not found or already completed")
            return False

    async def cancel_session_tasks(self, session_id: UUID) -> int:
        """Cancel all tasks for a session

        Returns:
            Number of tasks cancelled
        """
        async with self._lock:
            tasks = self._session_tasks.get(session_id, set())
            cancelled_count = 0

            for task in list(tasks):  # Copy to avoid modification during iteration
                if not task.done():
                    logger.info(f"🛑 Cancelling task for session {session_id}")
                    task.cancel()
                    cancelled_count += 1

            logger.info(f"✅ Cancelled {cancelled_count} tasks for session {session_id}")
            return cancelled_count

    async def get_active_task_count(self, session_id: UUID) -> int:
        """Get count of active tasks for a session"""
        async with self._lock:
            tasks = self._session_tasks.get(session_id, set())
            return sum(1 for t in tasks if not t.done())

    async def is_task_active(self, request_id: UUID) -> bool:
        """Check if a specific request is still active"""
        async with self._lock:
            task = self._request_tasks.get(request_id)
            return task is not None and not task.done()


# Global singleton instance
active_tasks_manager = ActiveTasksManager()

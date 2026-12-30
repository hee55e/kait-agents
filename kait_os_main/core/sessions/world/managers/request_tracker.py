"""Request Tracker for World Session
Tracks individual AI requests with order, status, and cancellation capability
"""

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Any
from uuid import UUID, uuid4


class RequestStatus(Enum):
    """Request status enumeration"""

    PENDING = "pending"  # Waiting to start
    PROCESSING = "processing"  # Currently being processed
    COMPLETED = "completed"  # Successfully completed
    CANCELLED = "cancelled"  # Cancelled by user
    FAILED = "failed"  # Failed with error


@dataclass
class RequestInfo:
    """Information about a single request"""

    request_id: UUID
    session_id: UUID
    participant_id: UUID  # AI instance that will process this
    participant_name: str  # Display name of the AI
    sender_id: UUID  # Who sent the request
    sender_name: str
    message: str
    status: RequestStatus
    order: int  # Order in the request queue
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error: str | None = None
    task: asyncio.Task | None = field(default=None, repr=False)


class RequestTracker:
    """Manages and tracks all requests in a world session"""

    def __init__(self):
        # Session -> List of requests
        self._requests: dict[UUID, list[RequestInfo]] = {}
        # Request ID -> Request Info for quick lookup
        self._request_map: dict[UUID, RequestInfo] = {}
        # Lock for thread-safe operations
        self._lock = asyncio.Lock()

    async def add_request(
        self,
        session_id: UUID,
        participant_id: UUID,
        participant_name: str,
        sender_id: UUID,
        sender_name: str,
        message: str,
        task: asyncio.Task | None = None,
    ) -> RequestInfo:
        """Add a new request to tracking"""
        async with self._lock:
            # Create request info
            request = RequestInfo(
                request_id=uuid4(),
                session_id=session_id,
                participant_id=participant_id,
                participant_name=participant_name,
                sender_id=sender_id,
                sender_name=sender_name,
                message=message,
                status=RequestStatus.PENDING,
                order=self._get_next_order(session_id),
                created_at=datetime.now(UTC),
                task=task,
            )

            # Add to tracking
            if session_id not in self._requests:
                self._requests[session_id] = []

            self._requests[session_id].append(request)
            self._request_map[request.request_id] = request

            return request

    async def update_status(
        self, request_id: UUID, status: RequestStatus, error: str | None = None
    ) -> RequestInfo | None:
        """Update request status"""
        async with self._lock:
            request = self._request_map.get(request_id)
            if not request:
                return None

            request.status = status

            if status == RequestStatus.PROCESSING:
                request.started_at = datetime.now(UTC)
            elif status in [RequestStatus.COMPLETED, RequestStatus.CANCELLED, RequestStatus.FAILED]:
                request.completed_at = datetime.now(UTC)
                if error:
                    request.error = error

            return request

    async def cancel_request(self, request_id: UUID) -> bool:
        """Cancel a specific request"""
        async with self._lock:
            request = self._request_map.get(request_id)
            if not request:
                return False

            # Can only cancel pending or processing requests
            if request.status not in [RequestStatus.PENDING, RequestStatus.PROCESSING]:
                return False

            # Cancel the task if it exists
            if request.task and not request.task.done():
                request.task.cancel()

            request.status = RequestStatus.CANCELLED
            request.completed_at = datetime.now(UTC)
            return True

    async def cancel_all_requests(self, session_id: UUID) -> int:
        """Cancel all pending/processing requests for a session"""
        async with self._lock:
            if session_id not in self._requests:
                return 0

            cancelled_count = 0
            for request in self._requests[session_id]:
                if request.status in [RequestStatus.PENDING, RequestStatus.PROCESSING]:
                    if request.task and not request.task.done():
                        request.task.cancel()
                    request.status = RequestStatus.CANCELLED
                    request.completed_at = datetime.now(UTC)
                    cancelled_count += 1

            return cancelled_count

    async def get_session_requests(self, session_id: UUID, include_completed: bool = False) -> list[RequestInfo]:
        """Get all requests for a session"""
        async with self._lock:
            if session_id not in self._requests:
                return []

            requests = self._requests[session_id]

            if not include_completed:
                # Filter out completed/cancelled/failed
                requests = [r for r in requests if r.status in [RequestStatus.PENDING, RequestStatus.PROCESSING]]

            # Sort by order
            return sorted(requests, key=lambda x: x.order)

    async def get_request_info(self, request_id: UUID) -> RequestInfo | None:
        """Get info for a specific request"""
        async with self._lock:
            return self._request_map.get(request_id)

    async def get_pending_count(self, session_id: UUID) -> int:
        """Get count of pending requests for a session"""
        async with self._lock:
            if session_id not in self._requests:
                return 0

            return sum(1 for r in self._requests[session_id] if r.status == RequestStatus.PENDING)

    async def get_processing_count(self, session_id: UUID) -> int:
        """Get count of currently processing requests"""
        async with self._lock:
            if session_id not in self._requests:
                return 0

            return sum(1 for r in self._requests[session_id] if r.status == RequestStatus.PROCESSING)

    async def cleanup_completed(self, session_id: UUID, older_than_minutes: int = 30) -> int:
        """Remove completed requests older than specified minutes"""
        async with self._lock:
            if session_id not in self._requests:
                return 0

            cutoff_time = datetime.now(UTC)
            cutoff_time = cutoff_time - timedelta(minutes=older_than_minutes)

            removed_count = 0
            remaining_requests = []

            for request in self._requests[session_id]:
                should_remove = (
                    request.status in [RequestStatus.COMPLETED, RequestStatus.CANCELLED, RequestStatus.FAILED]
                    and request.completed_at
                    and request.completed_at < cutoff_time
                )

                if should_remove:
                    del self._request_map[request.request_id]
                    removed_count += 1
                else:
                    remaining_requests.append(request)

            self._requests[session_id] = remaining_requests
            return removed_count

    def _get_next_order(self, session_id: UUID) -> int:
        """Get the next order number for a session"""
        if session_id not in self._requests or not self._requests[session_id]:
            return 1

        max_order = max(r.order for r in self._requests[session_id])
        return max_order + 1

    async def to_dict(self, request: RequestInfo) -> dict[str, Any]:
        """Convert RequestInfo to dictionary for API response"""
        return {
            "request_id": str(request.request_id),
            "session_id": str(request.session_id),
            "participant_id": str(request.participant_id),
            "participant_name": request.participant_name,
            "sender_id": str(request.sender_id),
            "sender_name": request.sender_name,
            "message": request.message[:100] + "..." if len(request.message) > 100 else request.message,
            "status": request.status.value,
            "order": request.order,
            "created_at": request.created_at.isoformat(),
            "started_at": request.started_at.isoformat() if request.started_at else None,
            "completed_at": request.completed_at.isoformat() if request.completed_at else None,
            "error": request.error,
        }


# Global instance
request_tracker = RequestTracker()

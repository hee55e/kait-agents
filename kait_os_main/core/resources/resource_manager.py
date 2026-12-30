"""
Resource Manager
CPU, 메모리, 시간 등 시스템 리소스 관리
"""

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import psutil


@dataclass
class ResourceLimits:
    """리소스 제한"""

    max_cpu_percent: float = 100.0  # 최대 CPU 사용률 (%)
    max_memory_mb: float = 1024.0  # 최대 메모리 (MB)
    max_execution_time_seconds: float = 300.0  # 최대 실행 시간 (초)
    max_concurrent_tasks: int = 10  # 최대 동시 작업 수


@dataclass
class ResourceUsage:
    """리소스 사용량"""

    cpu_percent: float = 0.0
    memory_mb: float = 0.0
    execution_time_seconds: float = 0.0
    concurrent_tasks: int = 0
    timestamp: datetime = field(default_factory=datetime.now)

    def to_dict(self) -> dict[str, Any]:
        """딕셔너리 변환"""
        return {
            "cpu_percent": self.cpu_percent,
            "memory_mb": self.memory_mb,
            "execution_time_seconds": self.execution_time_seconds,
            "concurrent_tasks": self.concurrent_tasks,
            "timestamp": self.timestamp.isoformat(),
        }


class ResourceExceededError(Exception):
    """리소스 제한 초과 예외"""

    def __init__(self, resource_type: str, limit: float, current: float):
        self.resource_type = resource_type
        self.limit = limit
        self.current = current
        super().__init__(f"Resource limit exceeded: {resource_type} (limit: {limit}, current: {current})")


class ResourceManager:
    """
    리소스 관리자

    시스템 리소스를 추적하고 제한을 강제합니다.

    Example:
        manager = ResourceManager(
            limits=ResourceLimits(
                max_cpu_percent=80.0,
                max_memory_mb=512.0,
                max_execution_time_seconds=60.0
            )
        )

        # 리소스 제한 내에서 작업 실행
        async with manager.track("task_1"):
            # CPU/메모리 사용량 추적됨
            await do_something()

        # 사용량 조회
        usage = manager.get_usage()
        print(f"CPU: {usage.cpu_percent}%")
        print(f"Memory: {usage.memory_mb}MB")
    """

    def __init__(self, limits: ResourceLimits | None = None):
        self.limits = limits or ResourceLimits()
        self.process = psutil.Process()

        # 작업 추적
        self.active_tasks: dict[str, dict[str, Any]] = {}
        self.task_history: list = []

        # 통계
        self.total_tasks = 0
        self.failed_tasks = 0

    def get_current_usage(self) -> ResourceUsage:
        """현재 리소스 사용량 조회"""
        # CPU 사용률
        cpu_percent = self.process.cpu_percent(interval=0.1)

        # 메모리 사용량
        memory_info = self.process.memory_info()
        memory_mb = memory_info.rss / (1024 * 1024)  # bytes -> MB

        # 동시 작업 수
        concurrent_tasks = len(self.active_tasks)

        return ResourceUsage(cpu_percent=cpu_percent, memory_mb=memory_mb, concurrent_tasks=concurrent_tasks)

    def check_limits(self, usage: ResourceUsage | None = None) -> bool:
        """
        리소스 제한 검사

        Args:
            usage: 검사할 사용량 (None이면 현재 사용량)

        Returns:
            제한 내 여부

        Raises:
            ResourceExceededError: 제한 초과 시
        """
        if usage is None:
            usage = self.get_current_usage()

        # CPU 검사
        if usage.cpu_percent > self.limits.max_cpu_percent:
            raise ResourceExceededError("CPU", self.limits.max_cpu_percent, usage.cpu_percent)

        # 메모리 검사
        if usage.memory_mb > self.limits.max_memory_mb:
            raise ResourceExceededError("Memory", self.limits.max_memory_mb, usage.memory_mb)

        # 동시 작업 수 검사
        if usage.concurrent_tasks > self.limits.max_concurrent_tasks:
            raise ResourceExceededError("Concurrent Tasks", self.limits.max_concurrent_tasks, usage.concurrent_tasks)

        return True

    def track(self, task_id: str):
        """
        작업 추적 컨텍스트 매니저

        Example:
            async with manager.track("my_task"):
                await do_work()
        """
        return TaskTracker(self, task_id)

    async def monitor(self, interval: float = 1.0, callback=None):
        """
        주기적 모니터링 (백그라운드)

        Args:
            interval: 모니터링 간격 (초)
            callback: 사용량 콜백 함수 (optional)
        """
        while True:
            usage = self.get_current_usage()

            # 콜백 실행
            if callback:
                await callback(usage)

            # 로깅 (선택적)
            # logger.debug(f"Resource usage: {usage.to_dict()}")

            await asyncio.sleep(interval)

    def get_stats(self) -> dict[str, Any]:
        """통계 조회"""
        return {
            "total_tasks": self.total_tasks,
            "active_tasks": len(self.active_tasks),
            "failed_tasks": self.failed_tasks,
            "success_rate": (
                (self.total_tasks - self.failed_tasks) / self.total_tasks * 100 if self.total_tasks > 0 else 0.0
            ),
            "current_usage": self.get_current_usage().to_dict(),
        }


class TaskTracker:
    """
    작업 추적 컨텍스트 매니저

    사용량 추적 및 제한 검사
    """

    def __init__(self, manager: ResourceManager, task_id: str):
        self.manager = manager
        self.task_id = task_id
        self.start_time = None
        self.start_usage = None

    async def __aenter__(self):
        """작업 시작"""
        # 동시 작업 수 검사
        if len(self.manager.active_tasks) >= self.manager.limits.max_concurrent_tasks:
            raise ResourceExceededError(
                "Concurrent Tasks", self.manager.limits.max_concurrent_tasks, len(self.manager.active_tasks)
            )

        # 시작 시간 및 사용량 기록
        self.start_time = time.time()
        self.start_usage = self.manager.get_current_usage()

        # 작업 등록
        self.manager.active_tasks[self.task_id] = {"start_time": self.start_time, "start_usage": self.start_usage}

        self.manager.total_tasks += 1

        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """작업 종료"""
        # 실행 시간 계산
        execution_time = time.time() - self.start_time

        # 실행 시간 제한 검사
        if execution_time > self.manager.limits.max_execution_time_seconds:
            self.manager.failed_tasks += 1
            raise ResourceExceededError(
                "Execution Time", self.manager.limits.max_execution_time_seconds, execution_time
            )

        # 종료 사용량
        end_usage = self.manager.get_current_usage()

        # 작업 기록 저장
        task_record = {
            "task_id": self.task_id,
            "start_time": self.start_time,
            "end_time": time.time(),
            "execution_time": execution_time,
            "start_usage": self.start_usage.to_dict(),
            "end_usage": end_usage.to_dict(),
            "success": exc_type is None,
        }

        self.manager.task_history.append(task_record)

        # 실패 카운트
        if exc_type is not None:
            self.manager.failed_tasks += 1

        # 작업 제거
        if self.task_id in self.manager.active_tasks:
            del self.manager.active_tasks[self.task_id]

        return False  # 예외 전파

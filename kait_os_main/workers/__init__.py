"""
KAIT Workers Package

비동기 작업 큐 워커 모듈

Usage (Docker Compose):
    python -m workers.arq_worker_entrypoint workers.graph_worker.WorkerSettings

Usage (Local Development):
    python -m kait_os_main.workers.arq_worker_entrypoint kait_os_main.workers.graph_worker.WorkerSettings
"""

__all__ = ["WorkerSettings", "execute_graph_task"]


def __getattr__(name: str):
    if name not in __all__:
        raise AttributeError(name)

    from .graph_worker import WorkerSettings, execute_graph_task

    return {
        "WorkerSettings": WorkerSettings,
        "execute_graph_task": execute_graph_task,
    }[name]

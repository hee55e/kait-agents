"""
KAIT Launcher - 온보딩 및 통합 실행기

기능:
1. 의존성 체크 (Python, Node, Docker, PostgreSQL/Redis)
2. 온보딩 UI (설정 마법사)
3. 백엔드 + 프론트엔드(Electron) 통합 실행
4. 시스템 트레이 관리
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kait_os_main.utils.subprocess_text import run_subprocess_text


# =============================================================================
# Configuration
# =============================================================================

def _subprocess_windows_kwargs(process_group: bool = False) -> dict[str, Any]:
    """
    Windows에서 콘솔 깜빡임을 줄이기 위한 subprocess 옵션.
    """
    if os.name != "nt":
        return {}

    creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if process_group:
        creationflags |= int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))

    kwargs: dict[str, Any] = {"creationflags": creationflags}
    startupinfo_cls = getattr(subprocess, "STARTUPINFO", None)
    if startupinfo_cls is not None:
        startupinfo = startupinfo_cls()
        startupinfo.dwFlags |= int(getattr(subprocess, "STARTF_USESHOWWINDOW", 0))
        startupinfo.wShowWindow = 0
        kwargs["startupinfo"] = startupinfo
    return kwargs


def _read_project_env_value(project_root: Path, key: str) -> str | None:
    for env_path in (project_root / ".env", project_root / "kait_os_main" / ".env"):
        if not env_path.exists():
            continue
        try:
            for line in env_path.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                name, value = stripped.split("=", 1)
                if name.strip() == key:
                    return value.strip().strip('"').strip("'")
        except Exception:
            continue
    return None


def _runtime_db_endpoint_overrides(project_root: Path) -> dict[str, str]:
    db_host = os.environ.get("DB_HOST") or _read_project_env_value(project_root, "DB_HOST") or "127.0.0.1"
    db_port = os.environ.get("DB_PORT") or _read_project_env_value(project_root, "DB_PORT") or "5432"
    return {"DB_HOST": db_host, "DB_PORT": db_port}


def _viewport_route_overrides(*, backend_port: int) -> dict[str, str]:
    runtime_instance_id = f"backend-launcher-{os.getpid()}"
    owner_api_base_url = f"http://127.0.0.1:{int(backend_port)}/api/v1/viewport"
    return {
        "KAIT_VIEWPORT_OWNER_API_BASE_URL": owner_api_base_url,
        "KAIT_RUNTIME_INSTANCE_ID": runtime_instance_id,
        "KAIT_VIEWPORT_CONTROL_PLANE_API_BASE_URL": owner_api_base_url,
        "KAIT_VIEWPORT_CONTROL_PLANE_RUNTIME_INSTANCE_ID": runtime_instance_id,
    }


def _backend_env_overrides(project_root: Path, *, backend_port: int = 17801) -> dict[str, str]:
    overrides = {
        "MEMORY_ENABLED": "true",
        "KAIT_EXECUTION_BACKEND": "arq",
        "RELOAD": "false",
        "KAIT_ALLOW_WINDOWS_UVICORN_RELOAD": "false",
        **_viewport_route_overrides(backend_port=backend_port),
        **_runtime_db_endpoint_overrides(project_root),
    }
    if os.name == "nt":
        overrides.update({"WORKERS": "1", "WEB_CONCURRENCY": "1"})
    return overrides


def _is_frozen_app() -> bool:
    """PyInstaller 등으로 패키징된 실행 파일인지 확인."""
    return bool(getattr(sys, "frozen", False))


def _detect_project_root() -> Path:
    """
    실행 환경(소스/EXE)에 따라 프로젝트 루트를 추론.

    우선순위:
    1) 실행 파일 위치 주변
    2) 현재 작업 디렉토리
    3) 소스 파일 기준 상위 경로
    """
    source_root = Path(__file__).resolve().parents[3]
    candidates: list[Path] = []

    if _is_frozen_app():
        exe_dir = Path(sys.executable).resolve().parent
        candidates.extend([exe_dir, exe_dir.parent, Path.cwd(), source_root])
    else:
        candidates.extend([source_root, Path.cwd()])

    for candidate in candidates:
        if (candidate / "kait_os_main").exists():
            return candidate
    return source_root

@dataclass
class LauncherConfig:
    """런처 설정"""
    project_root: Path = field(default_factory=_detect_project_root)
    config_file: Path = field(default_factory=lambda: Path.home() / ".kait" / "launcher_config.json")

    # 서비스 포트
    backend_port: int = 17801
    frontend_port: int = 3001

    # Windows native execution scaling. Keep backend single-process and split
    # graph execution across worker processes so one busy stream does not own
    # the only arq worker event loop.
    graph_worker_count: int = 2
    graph_worker_max_jobs: int = 24
    memory_worker_max_jobs: int = 4

    # 프로세스 참조
    backend_process: subprocess.Popen | None = None
    frontend_process: subprocess.Popen | None = None

    def load(self) -> dict[str, Any]:
        """설정 로드"""
        if self.config_file.exists():
            try:
                return json.loads(self.config_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {}

    def save(self, data: dict[str, Any]) -> None:
        """설정 저장"""
        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        self.config_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


# =============================================================================
# Dependency Checker
# =============================================================================

@dataclass
class DependencyStatus:
    name: str
    installed: bool
    version: str | None = None
    message: str = ""
    install_url: str = ""


class DependencyChecker:
    """의존성 체크"""

    def __init__(self, config: LauncherConfig):
        self.config = config

    @staticmethod
    def _run_check_command(command: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
        return run_subprocess_text(
            command,
            capture_output=True,
            timeout=timeout,
            **_subprocess_windows_kwargs(),
        )

    def check_all(self) -> list[DependencyStatus]:
        """모든 의존성 체크"""
        return [
            self.check_python(),
            self.check_node(),
            self.check_docker(),
            self.check_redis(),
            self.check_postgres(),
        ]

    def check_python(self) -> DependencyStatus:
        """Python 체크"""
        # PyInstaller EXE 환경에서 sys.executable은 자기 자신(EXE)이므로
        # 이를 subprocess로 실행하면 무한 재귀(Fork Bomb)가 발생함.
        # 따라서 시스템의 'python' 명령어를 직접 체크함.
        commands: list[list[str]] = [["python", "--version"], ["python3", "--version"]]
        if os.name == "nt":
            commands.append(["py", "-3", "--version"])

        for command in commands:
            try:
                result = self._run_check_command(command, timeout=5)
            except Exception:
                continue

            if result.returncode != 0:
                continue

            version = result.stdout.strip().replace("Python ", "")
            if not version and result.stderr:
                version = result.stderr.strip().replace("Python ", "")
            if version:
                return DependencyStatus("Python", True, version, f"✅ Python {version}")

        return DependencyStatus("Python", False, None, "❌ Python 미설치 또는 Path 미설정",
                                "https://www.python.org/downloads/")

    def check_node(self) -> DependencyStatus:
        """Node.js 체크"""
        try:
            result = self._run_check_command(["node", "--version"], timeout=5)
            version = result.stdout.strip()
            if result.returncode != 0 or not version:
                return DependencyStatus("Node.js", False, None, "❌ Node.js 미설치",
                                        "https://nodejs.org/")
            return DependencyStatus("Node.js", True, version, f"✅ Node.js {version}")
        except Exception:
            return DependencyStatus("Node.js", False, None, "❌ Node.js 미설치",
                                    "https://nodejs.org/")

    def check_docker(self) -> DependencyStatus:
        """Docker 체크"""
        try:
            result = self._run_check_command(["docker", "--version"], timeout=5)
            version = result.stdout.strip()
            if result.returncode != 0 or not version:
                return DependencyStatus("Docker", False, None, "❌ Docker 미설치",
                                        "https://www.docker.com/products/docker-desktop/")

            # Docker Desktop 실행 중인지 확인
            ps_result = self._run_check_command(["docker", "ps"], timeout=10)
            if ps_result.returncode == 0:
                return DependencyStatus("Docker", True, version, "✅ Docker 실행 중")
            return DependencyStatus("Docker", True, version, "⚠️ Docker 설치됨 (실행 필요)",
                                    "Docker Desktop을 실행해주세요")
        except Exception:
            return DependencyStatus("Docker", False, None, "❌ Docker 미설치",
                                    "https://www.docker.com/products/docker-desktop/")

    def _read_env_value(self, key: str) -> str | None:
        return _read_project_env_value(self.config.project_root, key)

    def _resolve_redis_endpoint(self) -> tuple[str, int, str]:
        redis_url = (
            os.environ.get("REDIS_URL")
            or self._read_env_value("REDIS_URL")
            or "redis://127.0.0.1:6380/0"
        )
        parsed = urllib.parse.urlparse(redis_url)
        host = parsed.hostname or "127.0.0.1"
        port = int(parsed.port or 6379)
        return host, port, redis_url

    @staticmethod
    def _check_tcp_endpoint(host: str, port: int, *, timeout_seconds: float = 1.0) -> bool:
        try:
            import socket

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(timeout_seconds)
                return sock.connect_ex((host, port)) == 0
        except Exception:
            return False

    def check_redis(self) -> DependencyStatus:
        """Redis 체크 (Docker 또는 로컬)"""
        redis_host, redis_port, redis_url = self._resolve_redis_endpoint()
        if self._check_tcp_endpoint(redis_host, redis_port):
            return DependencyStatus(
                "Redis",
                True,
                redis_url,
                f"✅ Redis 실행 중 ({redis_host}:{redis_port})",
            )

        try:
            result = self._run_check_command(
                ["docker", "ps", "--filter", "name=redis", "--format", "{{.Names}}\t{{.Image}}\t{{.Ports}}"],
                timeout=10,
            )
            redis_containers = [
                line for line in result.stdout.splitlines()
                if "redis" in line.lower()
            ]
            if redis_containers:
                return DependencyStatus(
                    "Redis",
                    False,
                    redis_url,
                    f"⚠️ Redis 컨테이너는 실행 중이나 설정 endpoint가 닫혀 있음 ({redis_host}:{redis_port})",
                    f"docker compose -f {self.config.project_root / 'kait_os_main' / 'docker-compose.yml'} up -d redis",
                )
        except Exception:
            pass

        return DependencyStatus("Redis", False, None, "❌ Redis 미실행",
                                f"docker run -d -p {redis_port}:6379 redis:alpine")

    def _resolve_db_endpoint(self) -> tuple[str, int]:
        overrides = _runtime_db_endpoint_overrides(self.config.project_root)
        host = overrides.get("DB_HOST") or "127.0.0.1"
        raw_port = overrides.get("DB_PORT") or "5432"
        try:
            port = int(raw_port)
        except (TypeError, ValueError):
            port = 5432
        return host, port

    def check_postgres(self) -> DependencyStatus:
        """PostgreSQL 체크 (선택사항 - SQLite도 가능)"""
        db_host, db_port = self._resolve_db_endpoint()
        if self._check_tcp_endpoint(db_host, db_port):
            return DependencyStatus("PostgreSQL", True, f"{db_host}:{db_port}", f"✅ PostgreSQL 실행 중 ({db_host}:{db_port})")

        return DependencyStatus("PostgreSQL", False, None, f"ℹ️ PostgreSQL 미실행 ({db_host}:{db_port})",
                                f"docker run -d -p {db_port}:5432 -e POSTGRES_PASSWORD=kait postgres:alpine")

    def all_required_ready(self) -> bool:
        """필수 의존성 모두 준비됨?"""
        statuses = self.check_all()
        # Python, Node, Docker, Redis는 필수
        required = ["Python", "Node.js", "Docker", "Redis"]
        for status in statuses:
            if status.name in required and not status.installed:
                return False
        return True


# =============================================================================
# Service Manager
# =============================================================================

class ServiceManager:
    """Start-KAIT.ps1 흐름을 따르는 서비스 관리자"""

    def __init__(self, config: LauncherConfig):
        self.config = config
        self.backend_process: subprocess.Popen | None = None
        self.graph_worker_processes: list[subprocess.Popen] = []
        self.graph_worker_process: subprocess.Popen | None = None
        self.memory_worker_process: subprocess.Popen | None = None
        self.studio_process: subprocess.Popen | None = None
        self.frontend_process: subprocess.Popen | None = None  # Electron desktop
        self.runtime_dir = self.config.project_root / ".kait-runtime"
        self.logs_dir = self.runtime_dir / "launcher-logs"
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self._log_streams: dict[str, Any] = {}

        self._service_specs: tuple[tuple[str, str, str], ...] = (
            ("desktop", "Desktop(Electron)", "frontend_process"),
            ("studio", "Kait Studio", "studio_process"),
            ("memory_worker", "Memory Worker", "memory_worker_process"),
            ("graph_worker", "Graph Worker", "graph_worker_processes"),
            ("backend", "백엔드", "backend_process"),
        )

    @staticmethod
    def _process_alive(process: subprocess.Popen | None) -> bool:
        return process is not None and process.poll() is None

    @classmethod
    def _alive_processes(cls, process_ref: subprocess.Popen | list[subprocess.Popen] | None) -> list[subprocess.Popen]:
        if isinstance(process_ref, list):
            return [process for process in process_ref if cls._process_alive(process)]
        if cls._process_alive(process_ref):
            return [process_ref]
        return []

    def _iter_log_specs(self) -> list[tuple[str, str, str]]:
        specs: list[tuple[str, str, str]] = []
        for service_key, label, process_attr in self._service_specs:
            if service_key == "graph_worker":
                total = max(1, int(self.config.graph_worker_count or 1))
                specs.extend(
                    (f"graph_worker_{index}", f"{label} {index}", process_attr)
                    for index in range(1, total + 1)
                )
                continue
            specs.append((service_key, label, process_attr))
        return specs

    def _log_path(self, service_key: str) -> Path:
        return self.logs_dir / f"{service_key}.log"

    def _close_log_stream(self, service_key: str) -> None:
        stream = self._log_streams.pop(service_key, None)
        if stream is None:
            return
        try:
            stream.flush()
            stream.close()
        except Exception:
            pass

    def _close_all_log_streams(self) -> None:
        for service_key in list(self._log_streams.keys()):
            self._close_log_stream(service_key)

    def read_recent_logs(self, per_service_lines: int = 60) -> str:
        sections: list[str] = []
        for service_key, label, _ in self._iter_log_specs():
            path = self._log_path(service_key)
            if not path.exists():
                continue
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except Exception:
                continue
            if not lines:
                continue
            tail = "\n".join(lines[-per_service_lines:])
            sections.append(f"[{label}] {path}\n{tail}")
        return "\n\n".join(sections)

    @staticmethod
    def _check_port_open(port: int, host: str = "127.0.0.1") -> bool:
        try:
            import socket

            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(1)
            result = sock.connect_ex((host, port))
            sock.close()
            return result == 0
        except Exception:
            return False

    def _wait_for_url(
        self,
        url: str,
        timeout_sec: int,
        process: subprocess.Popen | None = None,
        label: str = "서비스",
    ) -> bool:
        print(f"⏳ {label} 준비 대기 중... ({url})")
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            if process is not None and process.poll() is not None:
                print(f"❌ {label} 프로세스가 종료됨 (exit={process.returncode})")
                return False
            try:
                with urllib.request.urlopen(url, timeout=3) as resp:
                    if 200 <= int(resp.status) < 400:
                        return True
            except (urllib.error.URLError, TimeoutError):
                pass
            except Exception:
                pass
            time.sleep(0.5)

        print(f"⚠️ {label} 준비 시간 초과 ({timeout_sec}s)")
        return False

    def _resolve_backend_python(self) -> Path | None:
        project_root = self.config.project_root
        candidates = [
            project_root / "kait_os_main" / "venv" / "Scripts" / "python.exe",
            project_root / ".venv" / "Scripts" / "python.exe",
            project_root / ".venv" / "bin" / "python",
            project_root / "kait_os_main" / "venv" / "bin" / "python",
        ]

        # 소스 실행 환경에서만 sys.executable 사용 (EXE 환경에서는 자기 자신일 수 있음)
        if not _is_frozen_app():
            executable = Path(sys.executable)
            if executable.exists():
                candidates.append(executable)

        for candidate in candidates:
            if candidate.exists():
                return candidate

        for command in ("python", "python3"):
            resolved = shutil.which(command)
            if resolved:
                return Path(resolved)
        return None

    def _cleanup_runtime_artifacts(self) -> None:
        backend_python = self._resolve_backend_python()
        if backend_python is None:
            print("⚠️ Runtime artifact cleanup skipped: Python runtime not found")
            return
        command = [
            str(backend_python),
            "-m",
            "kait_os_main.scripts.cleanup_runtime_artifacts",
            "--apply",
            "--root",
            str(self.config.project_root),
            "--family",
            "engine_trace",
            "--family",
            "staged_validate",
            "--family",
            "browser_use_cache",
        ]
        try:
            result = run_subprocess_text(
                command,
                cwd=str(self.config.project_root),
                timeout=60,
                check=False,
                **_subprocess_windows_kwargs(),
            )
            if result.returncode != 0:
                print(f"⚠️ Runtime artifact cleanup failed: {result.stderr or result.stdout}")
        except Exception as exc:
            print(f"⚠️ Runtime artifact cleanup failed: {exc}")

    def _spawn_process(
        self,
        *,
        service_key: str,
        name: str,
        command: list[str],
        cwd: Path,
        env_overrides: dict[str, str] | None = None,
        startup_delay: float = 0.8,
    ) -> subprocess.Popen | None:
        env = os.environ.copy()
        env.setdefault("KAIT_PROCESS_NAME", service_key)
        if env_overrides:
            env.update(env_overrides)
        env.setdefault("KAIT_PROCESS_NAME", service_key)

        self._close_log_stream(service_key)
        log_path = self._log_path(service_key)
        log_stream = None

        try:
            log_stream = log_path.open("a", encoding="utf-8", buffering=1)
            log_stream.write(
                f"\n[{datetime.now().isoformat(timespec='seconds')}] START {name}\n"
                f"cwd={cwd}\ncmd={' '.join(command)}\n"
            )
        except Exception as e:
            print(f"⚠️ {name} 로그 파일 준비 실패: {e}")
            log_stream = None

        try:
            process = subprocess.Popen(
                command,
                cwd=str(cwd),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_stream if log_stream is not None else subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
                **_subprocess_windows_kwargs(process_group=True),
            )
        except Exception as e:
            print(f"❌ {name} 시작 실패: {e}")
            if log_stream is not None:
                try:
                    log_stream.write(f"[{datetime.now().isoformat(timespec='seconds')}] START FAILED: {e}\n")
                    log_stream.flush()
                    log_stream.close()
                except Exception:
                    pass
            return None

        if log_stream is not None:
            self._log_streams[service_key] = log_stream

        time.sleep(startup_delay)
        if process.poll() is not None:
            print(f"❌ {name}가 즉시 종료됨 (exit={process.returncode})")
            if log_stream is not None:
                try:
                    log_stream.write(
                        f"[{datetime.now().isoformat(timespec='seconds')}] EXIT {process.returncode}\n"
                    )
                except Exception:
                    pass
            self._close_log_stream(service_key)
            return None

        print(f"✅ {name} 시작됨 (PID: {process.pid})")
        if log_stream is not None:
            try:
                log_stream.write(
                    f"[{datetime.now().isoformat(timespec='seconds')}] PID {process.pid}\n"
                )
            except Exception:
                pass
        return process

    def _start_infra(self) -> None:
        kait_os_root = self.config.project_root / "kait_os_main"
        if not kait_os_root.exists():
            return

        db_port = _runtime_db_endpoint_overrides(self.config.project_root).get("DB_PORT") or "5432"
        compose_override = self.runtime_dir / "docker-compose.launcher.override.yml"
        compose_override.parent.mkdir(parents=True, exist_ok=True)
        compose_override.write_text(
            "services:\n"
            "  postgres:\n"
            "    ports:\n"
            f"      - \"127.0.0.1:{db_port}:5432\"\n",
            encoding="utf-8",
        )

        command: list[str] | None = None
        if shutil.which("docker-compose"):
            command = ["docker-compose", "-f", "docker-compose.yml", "-f", str(compose_override), "up", "-d", "postgres", "redis"]
        elif shutil.which("docker"):
            command = ["docker", "compose", "-f", "docker-compose.yml", "-f", str(compose_override), "up", "-d", "postgres", "redis"]

        if command is None:
            print("⚠️ Docker 명령을 찾지 못해 인프라 자동 시작을 건너뜁니다.")
            return

        try:
            result = subprocess.run(
                command,
                cwd=str(kait_os_root),
                capture_output=True,
                timeout=60,
                check=False,
                **_subprocess_windows_kwargs(),
            )
            if result.returncode == 0:
                print("✅ 인프라(PostgreSQL/Redis) 준비 완료")
            else:
                print("⚠️ 인프라 자동 시작 실패 (수동 실행 필요)")
        except Exception as e:
            print(f"⚠️ 인프라 시작 중 예외: {e}")

    def _terminate_process(self, name: str, process: subprocess.Popen) -> None:
        if process.poll() is not None:
            return

        if os.name == "nt":
            # npm/electron 자식까지 함께 종료
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    check=False,
                    capture_output=True,
                    timeout=8,
                    **_subprocess_windows_kwargs(),
                )
                time.sleep(0.3)
            except Exception as e:
                print(f"⚠️ {name} taskkill 실패: {e}")

        if process.poll() is not None:
            return

        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                print(f"⚠️ {name} 프로세스 강제 종료 실패 (PID: {process.pid})")

    def start_backend(self) -> bool:
        """백엔드(uvicorn) 시작"""
        if self._process_alive(self.backend_process):
            print("⚠️ 백엔드가 이미 실행 중입니다")
            return True
        if self._check_port_open(self.config.backend_port):
            print(f"⚠️ 백엔드 포트가 이미 열려 있습니다 ({self.config.backend_port})")
            return True

        project_root = self.config.project_root
        app_file = project_root / "kait_os_main" / "app.py"
        if not app_file.exists():
            print(f"❌ 런처 루트 탐지 실패: {project_root}")
            return False

        venv_python = self._resolve_backend_python()
        if venv_python is None:
            print("❌ Python 실행 파일을 찾을 수 없습니다.")
            return False

        self.backend_process = self._spawn_process(
            service_key="backend",
            name="백엔드",
            command=[
                str(venv_python),
                "-m",
                "kait_os_main.run",
                "--profile",
                "server",
                "--host",
                "0.0.0.0",
                "--port",
                str(self.config.backend_port),
            ],
            cwd=project_root,
            env_overrides={
                **_backend_env_overrides(project_root, backend_port=self.config.backend_port),
                "KAIT_PROCESS_NAME": "backend",
            },
            startup_delay=1.0,
        )
        return self.backend_process is not None

    def start_graph_worker(self) -> bool:
        """Graph Worker 시작"""
        self.graph_worker_processes = self._alive_processes(self.graph_worker_processes)
        target_count = max(1, int(self.config.graph_worker_count or 1))
        if len(self.graph_worker_processes) >= target_count:
            self.graph_worker_process = self.graph_worker_processes[0]
            return True

        venv_python = self._resolve_backend_python()
        if venv_python is None:
            return False

        for index in range(len(self.graph_worker_processes) + 1, target_count + 1):
            process = self._spawn_process(
                service_key=f"graph_worker_{index}",
                name=f"Graph Worker {index}/{target_count}",
                command=[str(venv_python), "-m", "kait_os_main.workers.arq_worker_entrypoint", "kait_os_main.workers.graph_worker.WorkerSettings"],
                cwd=self.config.project_root,
                env_overrides={
                    "KAIT_EXECUTION_BACKEND": "arq",
                    "KAIT_PROCESS_NAME": f"graph_worker_{index}",
                    "KAIT_VIEWPORT_CONTROL_PLANE_API_BASE_URL": f"http://127.0.0.1:{self.config.backend_port}/api/v1/viewport",
                    "KAIT_VIEWPORT_CONTROL_PLANE_RUNTIME_INSTANCE_ID": f"backend-launcher-{os.getpid()}",
                    **_runtime_db_endpoint_overrides(self.config.project_root),
                    "GRAPH_WORKER_MAX_JOBS": str(max(1, int(self.config.graph_worker_max_jobs or 1))),
                    "KAIT_WORKER_INSTANCE_INDEX": str(index),
                    "KAIT_WORKER_PROCESS_COUNT": str(target_count),
                },
                startup_delay=1.0,
            )
            if process is None:
                break
            self.graph_worker_processes.append(process)

        self.graph_worker_process = self.graph_worker_processes[0] if self.graph_worker_processes else None
        return len(self.graph_worker_processes) == target_count

    def start_memory_worker(self) -> bool:
        """Memory Worker 시작"""
        if self._process_alive(self.memory_worker_process):
            return True

        venv_python = self._resolve_backend_python()
        if venv_python is None:
            return False

        self.memory_worker_process = self._spawn_process(
            service_key="memory_worker",
            name="Memory Worker",
            command=[str(venv_python), "-m", "kait_os_main.workers.arq_worker_entrypoint", "kait_os_main.workers.memory_worker.WorkerSettings"],
            cwd=self.config.project_root,
            env_overrides={
                "MEMORY_ENABLED": "true",
                "KAIT_EXECUTION_BACKEND": "arq",
                "KAIT_PROCESS_NAME": "memory_worker",
                "KAIT_VIEWPORT_CONTROL_PLANE_API_BASE_URL": f"http://127.0.0.1:{self.config.backend_port}/api/v1/viewport",
                "KAIT_VIEWPORT_CONTROL_PLANE_RUNTIME_INSTANCE_ID": f"backend-launcher-{os.getpid()}",
                **_runtime_db_endpoint_overrides(self.config.project_root),
                "MEMORY_WORKER_MAX_JOBS": str(max(1, int(self.config.memory_worker_max_jobs or 1))),
                "KAIT_WORKER_INSTANCE_INDEX": "1",
                "KAIT_WORKER_PROCESS_COUNT": "1",
            },
            startup_delay=1.0,
        )
        return self.memory_worker_process is not None

    def start_studio(self) -> bool:
        """Kait Studio(Vite) 시작"""
        if self._process_alive(self.studio_process):
            return True
        if self._check_port_open(self.config.frontend_port):
            print(f"⚠️ Kait Studio 포트가 이미 열려 있습니다 ({self.config.frontend_port})")
            return True

        kait_studio = self.config.project_root / "kait_studio"
        if not kait_studio.exists():
            print("❌ kait_studio 폴더를 찾을 수 없습니다.")
            return False

        npm_cmd = "npm.cmd" if os.name == "nt" else "npm"
        self.studio_process = self._spawn_process(
            service_key="studio",
            name="Kait Studio",
            command=[npm_cmd, "run", "dev"],
            cwd=kait_studio,
            env_overrides={"VITE_BACKEND_URL": f"http://127.0.0.1:{self.config.backend_port}"},
            startup_delay=1.2,
        )
        return self.studio_process is not None

    def start_frontend(self) -> bool:
        """Desktop(Electron) 시작"""
        if self._process_alive(self.frontend_process):
            print("⚠️ Electron이 이미 실행 중입니다")
            return True

        kait_desktop = self.config.project_root / "kait_desktop"
        if not kait_desktop.exists():
            print("❌ kait_desktop 폴더를 찾을 수 없습니다.")
            return False

        npm_cmd = "npm.cmd" if os.name == "nt" else "npm"
        self.frontend_process = self._spawn_process(
            service_key="desktop",
            name="Desktop(Electron)",
            command=[npm_cmd, "run", "dev"],
            cwd=kait_desktop,
            env_overrides={
                "KAIT_ENGINE_PORT": str(self.config.backend_port),
                "KAIT_DESKTOP_DEVTOOLS": "false",
                "KAIT_DESKTOP_UNCAP_FPS": "false",
                "KAIT_DEV_MODE": "true",
                "VITE_DEV_URL": f"http://127.0.0.1:{self.config.frontend_port}",
            },
            startup_delay=1.2,
        )
        return self.frontend_process is not None

    def start_all(self) -> bool:
        """모든 서비스 시작"""
        self._start_infra()
        self._cleanup_runtime_artifacts()

        if not self.start_backend():
            return False
        if not self._wait_for_url(
            f"http://127.0.0.1:{self.config.backend_port}/health",
            timeout_sec=180,
            process=self.backend_process,
            label="백엔드",
        ):
            return False

        if not self.start_graph_worker():
            print("❌ Graph Worker 시작 실패")
            return False
        if not self.start_memory_worker():
            print("⚠️ Memory Worker 시작 실패 (백엔드는 계속 실행)")

        if not self.start_studio():
            return False
        if not self._wait_for_url(
            f"http://127.0.0.1:{self.config.frontend_port}",
            timeout_sec=180,
            process=self.studio_process,
            label="Kait Studio",
        ):
            return False

        return self.start_frontend()

    def _check_backend_ready(self) -> bool:
        """백엔드 준비 상태 확인"""
        return self._check_port_open(self.config.backend_port)

    def has_running_processes(self) -> bool:
        return any(self._alive_processes(getattr(self, process_attr)) for _, _, process_attr in self._service_specs)

    def is_runtime_active(self) -> bool:
        return (
            self.has_running_processes()
            or self._check_backend_ready()
            or self._check_port_open(self.config.frontend_port)
        )

    def runtime_snapshot(self) -> dict[str, bool]:
        return {
            "backend": self._check_backend_ready(),
            "studio": self._check_port_open(self.config.frontend_port),
            "desktop": self._process_alive(self.frontend_process),
            "graph_worker": bool(self._alive_processes(self.graph_worker_processes)),
            "memory_worker": self._process_alive(self.memory_worker_process),
            "managed_any": self.has_running_processes(),
        }

    def is_fully_running(self) -> bool:
        snap = self.runtime_snapshot()
        return snap["backend"] and snap["studio"] and snap["desktop"]

    def runtime_summary(self) -> str:
        snap = self.runtime_snapshot()
        backend = "ON" if snap["backend"] else "OFF"
        studio = "ON" if snap["studio"] else "OFF"
        desktop = "ON" if snap["desktop"] else "OFF"
        workers = "ON" if snap["graph_worker"] or snap["memory_worker"] else "OFF"

        if snap["backend"] and not snap["studio"]:
            phase = "상태: 엔진만 실행 중 (Studio/Desktop 미기동)"
        elif snap["backend"] and snap["studio"] and not snap["desktop"]:
            phase = "상태: 웹은 실행 중, Desktop 미기동 (이어 시작 가능)"
        elif self.is_fully_running():
            phase = "상태: 전체 실행 중"
        elif snap["managed_any"]:
            phase = "상태: 런처 관리 프로세스 일부 실행 중"
        else:
            phase = "상태: 대기"

        return (
            f"Engine(Backend): http://127.0.0.1:{self.config.backend_port} [{backend}]  |  "
            f"Studio(Web): http://127.0.0.1:{self.config.frontend_port} [{studio}]  |  "
            f"Desktop: [{desktop}]  |  Workers: [{workers}]\n"
            f"{phase}"
        )

    def get_access_urls(self) -> list[tuple[str, str, str, str]]:
        backend_base = f"http://127.0.0.1:{self.config.backend_port}"
        studio_base = f"http://127.0.0.1:{self.config.frontend_port}"
        return [
            ("studio", "KAIT Studio (Web)", studio_base, "studio"),
            ("backend_root", "KAIT Backend", backend_base, "backend"),
            ("backend_health", "Backend Health", f"{backend_base}/health", "backend"),
            ("api_docs", "API Docs (Swagger)", f"{backend_base}/docs", "backend"),
            ("api_redoc", "API Docs (ReDoc)", f"{backend_base}/redoc", "backend"),
            ("openapi", "OpenAPI JSON", f"{backend_base}/openapi.json", "backend"),
        ]

    def stop_all(self) -> None:
        """모든 서비스 중지"""
        for service_key, name, process_attr in self._service_specs:
            process_ref = getattr(self, process_attr)
            processes = self._alive_processes(process_ref)
            if not processes:
                if isinstance(process_ref, list):
                    setattr(self, process_attr, [])
                    if process_attr == "graph_worker_processes":
                        self.graph_worker_process = None
                    for index in range(1, max(1, int(self.config.graph_worker_count or 1)) + 1):
                        self._close_log_stream(f"{service_key}_{index}")
                else:
                    setattr(self, process_attr, None)
                self._close_log_stream(service_key)
                continue

            for index, process in enumerate(processes, start=1):
                process_name = f"{name} {index}" if isinstance(process_ref, list) else name
                self._terminate_process(process_name, process)
                print(f"🛑 {process_name} 중지됨")

            if isinstance(process_ref, list):
                setattr(self, process_attr, [])
                if process_attr == "graph_worker_processes":
                    self.graph_worker_process = None
                for index in range(1, max(1, int(self.config.graph_worker_count or 1)) + 1):
                    self._close_log_stream(f"{service_key}_{index}")
            else:
                setattr(self, process_attr, None)
            self._close_log_stream(service_key)

        self._close_all_log_streams()


# =============================================================================
# Onboarding UI (Tkinter)
# =============================================================================

class OnboardingUI:
    """온보딩 GUI"""

    def __init__(self, config: LauncherConfig, checker: DependencyChecker, manager: ServiceManager):
        self.config = config
        self.checker = checker
        self.manager = manager
        self.root = None
        self._is_starting = False
        self._messagebox = None
        self.runtime_label = None
        self.log_window = None
        self.log_text = None
        self.url_status_labels: dict[str, Any] = {}

    def run(self) -> None:
        """UI 실행"""
        try:
            import tkinter as tk
            from tkinter import ttk, messagebox
        except ImportError:
            print("Tkinter not available, running in CLI mode")
            self._run_cli()
            return

        self._messagebox = messagebox
        self.root = tk.Tk()
        self.root.title("KAIT Launcher")
        self.root.geometry("760x560")
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close_window)

        # 스타일
        style = ttk.Style()
        style.configure("Title.TLabel", font=("Segoe UI", 18, "bold"))
        style.configure("Status.TLabel", font=("Segoe UI", 11))
        style.configure("Big.TButton", font=("Segoe UI", 12), padding=10)

        # 타이틀
        title_frame = ttk.Frame(self.root, padding=20)
        title_frame.pack(fill="x")

        ttk.Label(title_frame, text="🤖 KAIT AI OS", style="Title.TLabel").pack()
        ttk.Label(title_frame, text="시스템 상태 및 실행 관리", style="Status.TLabel").pack(pady=(5, 0))

        # 의존성 상태
        status_frame = ttk.LabelFrame(self.root, text="시스템 상태", padding=15)
        status_frame.pack(fill="both", expand=True, padx=20, pady=10)

        self.status_labels: dict[str, ttk.Label] = {}
        statuses = self.checker.check_all()

        for status in statuses:
            row = ttk.Frame(status_frame)
            row.pack(fill="x", pady=3)

            icon = "✅" if status.installed else "❌"
            label = ttk.Label(row, text=f"{icon} {status.name}: {status.message}", style="Status.TLabel")
            label.pack(side="left")
            self.status_labels[status.name] = label

            if not status.installed and status.install_url:
                btn = ttk.Button(row, text="설치 안내",
                                command=lambda url=status.install_url: self._open_url(url))
                btn.pack(side="right")

        # 버튼 영역
        btn_frame = ttk.Frame(self.root, padding=20)
        btn_frame.pack(fill="x")

        self.refresh_btn = ttk.Button(btn_frame, text="🔄 상태 새로고침",
                                      command=self._refresh_status, style="Big.TButton")
        self.refresh_btn.pack(side="left", padx=5)

        self.logs_btn = ttk.Button(btn_frame, text="📄 로그 보기",
                                   command=self._open_logs_window, style="Big.TButton")
        self.logs_btn.pack(side="left", padx=5)

        self.start_btn = ttk.Button(btn_frame, text="🚀 KAIT 시작",
                                    command=self._start_kait, style="Big.TButton")
        self.start_btn.pack(side="right", padx=5)

        # Docker 컨테이너 시작 버튼
        docker_frame = ttk.Frame(self.root, padding=(20, 0, 20, 20))
        docker_frame.pack(fill="x")

        ttk.Button(docker_frame, text="🐳 Redis 컨테이너 시작",
                  command=self._start_redis).pack(side="left", padx=5)
        ttk.Button(docker_frame, text="🐘 PostgreSQL 컨테이너 시작",
                  command=self._start_postgres).pack(side="left", padx=5)

        runtime_frame = ttk.LabelFrame(self.root, text="런타임", padding=12)
        runtime_frame.pack(fill="x", padx=20, pady=(0, 14))
        self.runtime_label = ttk.Label(
            runtime_frame,
            text=self.manager.runtime_summary(),
            style="Status.TLabel",
            justify="left",
        )
        self.runtime_label.pack(anchor="w")

        access_frame = ttk.LabelFrame(self.root, text="접속 URL", padding=12)
        access_frame.pack(fill="both", expand=False, padx=20, pady=(0, 14))
        for key, label, url, _kind in self.manager.get_access_urls():
            row = ttk.Frame(access_frame)
            row.pack(fill="x", pady=2)
            status = ttk.Label(row, text=f"⚪ {label}: {url}", style="Status.TLabel")
            status.pack(side="left")
            self.url_status_labels[key] = status
            ttk.Button(row, text="열기", command=lambda link=url: self._open_url(link)).pack(side="right")

        # 시작 시 상태 확인
        if self.checker.all_required_ready():
            self.start_btn.config(state="normal")
        else:
            self.start_btn.config(state="disabled")

        self._refresh_runtime_indicator()
        self.root.after(1500, self._poll_runtime_state)

        self.root.mainloop()

    def _refresh_status(self) -> None:
        """상태 새로고침"""
        statuses = self.checker.check_all()
        for status in statuses:
            if status.name in self.status_labels:
                icon = "✅" if status.installed else "❌"
                self.status_labels[status.name].config(text=f"{icon} {status.name}: {status.message}")
        self._refresh_runtime_indicator()

    def _refresh_runtime_indicator(self) -> None:
        if self.runtime_label is not None:
            self.runtime_label.config(text=self.manager.runtime_summary())
        self._refresh_access_url_status()

        if self._is_starting:
            return

        snapshot = self.manager.runtime_snapshot()
        if self.manager.is_fully_running():
            self.start_btn.config(state="disabled", text="✅ 전체 실행 중")
            return

        if snapshot["backend"] or snapshot["studio"] or snapshot["managed_any"]:
            self.start_btn.config(state="normal", text="🔄 KAIT 이어서 시작")
            return

        if self.checker.all_required_ready():
            self.start_btn.config(state="normal", text="🚀 KAIT 시작")
        else:
            self.start_btn.config(state="disabled", text="🚀 KAIT 시작")

    def _refresh_access_url_status(self) -> None:
        if not self.url_status_labels:
            return

        backend_up = self.manager._check_backend_ready()
        studio_up = self.manager._check_port_open(self.config.frontend_port)
        url_map = {key: (label, url, kind) for key, label, url, kind in self.manager.get_access_urls()}

        for key, widget in self.url_status_labels.items():
            item = url_map.get(key)
            if item is None:
                continue
            label, url, kind = item
            is_up = backend_up if kind == "backend" else studio_up
            icon = "🟢" if is_up else "⚪"
            widget.config(text=f"{icon} {label}: {url}")

    def _poll_runtime_state(self) -> None:
        if self.root is None:
            return
        self._refresh_runtime_indicator()
        if self.log_window is not None and self.log_text is not None:
            self._refresh_logs_content()
        self.root.after(1500, self._poll_runtime_state)

    def _start_kait(self) -> None:
        """KAIT 시작"""
        self._is_starting = True
        self.start_btn.config(state="disabled", text="⏳ 시작 중...")
        self.root.update()

        def run():
            try:
                success = self.manager.start_all()
            except Exception as e:
                print(f"❌ 시작 중 예외 발생: {e}")
                success = False
            self.root.after(0, lambda: self._on_start_complete(success))

        threading.Thread(target=run, daemon=True).start()

    def _on_start_complete(self, success: bool) -> None:
        """시작 완료 콜백"""
        self._is_starting = False
        self._refresh_runtime_indicator()
        if success:
            # 3초 후 창 최소화
            self.root.after(3000, self.root.iconify)
            return
        if self._messagebox is not None:
            self._messagebox.showerror("KAIT 시작 실패", "서비스 시작에 실패했습니다. 로그를 확인해주세요.")

    def _open_logs_window(self) -> None:
        if self.root is None:
            return
        import tkinter as tk
        from tkinter import ttk

        if self.log_window is not None and self.log_window.winfo_exists():
            self.log_window.lift()
            self.log_window.focus_force()
            self._refresh_logs_content()
            return

        self.log_window = tk.Toplevel(self.root)
        self.log_window.title("KAIT Launcher Logs")
        self.log_window.geometry("980x620")

        top = ttk.Frame(self.log_window, padding=(10, 10, 10, 6))
        top.pack(fill="x")
        ttk.Label(top, text=f"로그 디렉토리: {self.manager.logs_dir}").pack(side="left")
        ttk.Button(top, text="새로고침", command=self._refresh_logs_content).pack(side="right")

        body = ttk.Frame(self.log_window, padding=(10, 0, 10, 10))
        body.pack(fill="both", expand=True)

        self.log_text = tk.Text(body, wrap="none", font=("Consolas", 10))
        yscroll = ttk.Scrollbar(body, orient="vertical", command=self.log_text.yview)
        xscroll = ttk.Scrollbar(body, orient="horizontal", command=self.log_text.xview)
        self.log_text.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)

        self.log_text.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=1)

        self._refresh_logs_content()
        self.log_window.protocol("WM_DELETE_WINDOW", self._close_logs_window)

    def _refresh_logs_content(self) -> None:
        if self.log_window is None or self.log_text is None or not self.log_window.winfo_exists():
            return
        content = self.manager.read_recent_logs(per_service_lines=80)
        if not content:
            content = "아직 생성된 런타임 로그가 없습니다."
        self.log_text.delete("1.0", "end")
        self.log_text.insert("1.0", content)
        self.log_text.see("end")

    def _close_logs_window(self) -> None:
        if self.log_window is None:
            return
        try:
            self.log_window.destroy()
        except Exception:
            pass
        self.log_window = None
        self.log_text = None

    def _on_close_window(self) -> None:
        if self.root is None:
            return
        should_stop = self.manager.has_running_processes()
        if should_stop and self._messagebox is not None:
            ok = self._messagebox.askyesno(
                "종료 확인",
                "런처를 닫으면 런처가 시작한 백엔드/워커/Studio/Desktop도 함께 종료합니다.\n종료할까요?",
            )
            if not ok:
                return

        def shutdown():
            try:
                self.manager.stop_all()
            finally:
                if self.root is not None:
                    self.root.after(0, self.root.destroy)

        threading.Thread(target=shutdown, daemon=True).start()

    def _start_redis(self) -> None:
        """Redis 컨테이너 시작"""
        redis_host, redis_port, _redis_url = self.checker._resolve_redis_endpoint()
        if redis_host not in {"127.0.0.1", "localhost", "::1"}:
            redis_port = 6380
        try:
            subprocess.run(
                ["docker", "run", "-d", "--name", "kait-redis", "-p", f"{redis_port}:6379", "redis:alpine"],
                check=True,
                **_subprocess_windows_kwargs(),
            )
            self._refresh_status()
        except subprocess.CalledProcessError:
            # 이미 존재하면 시작
            subprocess.run(
                ["docker", "start", "kait-redis"],
                check=False,
                **_subprocess_windows_kwargs(),
            )
            self._refresh_status()

    def _start_postgres(self) -> None:
        """PostgreSQL 컨테이너 시작"""
        try:
            subprocess.run(
                ["docker", "run", "-d", "--name", "kait-postgres",
                 "-p", "5432:5432", "-e", "POSTGRES_PASSWORD=kait", "postgres:alpine"],
                check=True,
                **_subprocess_windows_kwargs(),
            )
            self._refresh_status()
        except subprocess.CalledProcessError:
            subprocess.run(
                ["docker", "start", "kait-postgres"],
                check=False,
                **_subprocess_windows_kwargs(),
            )
            self._refresh_status()

    def _open_url(self, url: str) -> None:
        """URL 열기"""
        if url.startswith("http"):
            webbrowser.open(url)
        else:
            # 명령어면 클립보드에 복사
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(url)
                from tkinter import messagebox
                messagebox.showinfo("명령어 복사됨", f"다음 명령어가 클립보드에 복사되었습니다:\n\n{url}")
            except Exception:
                print(f"실행 명령어: {url}")

    def _run_cli(self) -> None:
        """CLI 모드 실행"""
        print("\n" + "=" * 50)
        print("🤖 KAIT AI OS Launcher (CLI Mode)")
        print("=" * 50 + "\n")

        print("📋 시스템 상태 확인 중...\n")
        statuses = self.checker.check_all()

        for status in statuses:
            print(f"  {status.message}")
            if not status.installed and status.install_url:
                print(f"     → {status.install_url}")

        print()

        if self.checker.all_required_ready():
            print("✅ 모든 의존성 준비됨!\n")
            input("Enter를 눌러 KAIT를 시작하세요...")
            started = self.manager.start_all()
            if not started:
                print("❌ KAIT 시작 실패")
                return
            print("\n🚀 KAIT가 시작되었습니다!")
            print(f"   백엔드: http://localhost:{self.config.backend_port}")
            print("   접속 URL:")
            for _, label, url, _ in self.manager.get_access_urls():
                print(f"   - {label}: {url}")
            print("\nCtrl+C를 눌러 종료하세요.")
            try:
                while True:
                    managed_alive = self.manager.has_running_processes()
                    backend_port_alive = self.manager._check_backend_ready()
                    studio_port_alive = self.manager._check_port_open(self.config.frontend_port)
                    if not managed_alive and not backend_port_alive and not studio_port_alive:
                        print("⚠️ 실행 중인 서비스가 없어 런처를 종료합니다.")
                        break
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
            finally:
                self.manager.stop_all()
        else:
            print("❌ 필수 의존성이 부족합니다. 위 안내를 따라 설치해주세요.")


# =============================================================================
# Main Entry Point
# =============================================================================

def main():
    config = LauncherConfig()
    checker = DependencyChecker(config)
    manager = ServiceManager(config)
    ui = OnboardingUI(config, checker, manager)

    try:
        ui.run()
    except KeyboardInterrupt:
        manager.stop_all()


if __name__ == "__main__":
    main()

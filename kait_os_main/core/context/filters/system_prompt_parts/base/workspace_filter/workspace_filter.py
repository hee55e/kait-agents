# 파일명: core/context/filters/workspace_filter.py
"""
워크스페이스 필터 - 실시간 로컬 작업 환경
프로젝트 필터와 달리 완전한 실시간 파일 시스템 접근
"""

from __future__ import annotations

import asyncio
from collections import deque
from pathlib import Path
from typing import Any
from uuid import UUID

from kait_os_main.core.context.filters.base import BaseContextFilter
from kait_os_main.core.filesystem.exclude_policy import DEFAULT_BROAD_DISCOVERY_EXCLUDED_DIRS
from kait_os_main.schemas.context import ContextPart
from kait_os_main.utils.logger import get_logger
from kait_os_main.utils.text_truncation import truncate_text_middle

logger = get_logger(__name__)

# 전역 캐시: 파일 경로 → (mtime_ns, size, content)
_FILE_CACHE: dict[str, tuple[int, int, str]] = {}
_CACHE_LOCK = asyncio.Lock()


class WorkspaceFilter(BaseContextFilter):
    """
    실시간 워크스페이스 필터

    특징:
    - 실시간 파일 변경 감지 (watchdog 사용)
    - 파일 경로만 저장 (내용 저장 안함)
    - 매 요청마다 최신 파일 읽기
    - 로컬 환경 전용 (웹 브라우저 제한 없음)
    """
    filter_type = "workspace"
    requires_database = False

    TEXT_EXTENSIONS = {
        ".py",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".java",
        ".c",
        ".cpp",
        ".h",
        ".md",
        ".txt",
        ".json",
        ".xml",
        ".yaml",
        ".yml",
        ".toml",
        ".html",
        ".css",
        ".scss",
        ".sass",
        ".less",
        ".sh",
        ".bat",
        ".ps1",
        ".dockerfile",
        ".gitignore",
        ".env.example",
        ".sql",
        ".graphql",
        ".proto",
    }

    # Broad directory exclusions for workspace *scan* surfaces only. Explicit
    # focus files are still read when requested by path.
    DEFAULT_EXCLUDE = set(DEFAULT_BROAD_DISCOVERY_EXCLUDED_DIRS) | {
        ".idea",
        ".vscode",
        ".claude",
        "assets",
        "_archive_trash",
    }

    def __init__(self, db_connection=None):
        """워크스페이스 필터 초기화"""
        super().__init__(db_connection)
        self._watchers = {}  # 파일 감시자 저장 (선택적)

    async def initialize(self):
        """초기화 - 필요시 감시자 설정"""
        pass

    async def apply(self, processor, pipeline_state: dict[str, Any], user_id: UUID = None) -> list[ContextPart]:
        """
        워크스페이스 필터 적용 - 실시간 파일 읽기
        """
        try:
            # processor가 None인 경우 처리
            if not processor:
                return []

            cfg = getattr(processor, "config", {}) or {}
            workspace_cfg = self._resolve_workspace_config(cfg.get("workspace_filter"))

            if not workspace_cfg["enabled"]:
                return []

            display_opts = workspace_cfg["display_options"]
            scan_opts = workspace_cfg["scan_options"]
            content_opts = workspace_cfg["content_options"]

            root_path = workspace_cfg["root_path"]
            if not root_path:
                return []

            workspace_path = Path(root_path).resolve()
            if not workspace_path.exists() or not workspace_path.is_dir():
                logger.warning(f"Workspace not found: {workspace_path}")
                return []

            focus_paths = workspace_cfg["focus"]
            show_directory_structure = display_opts["show_directory_structure"]
            directory_structure_max_lines = display_opts["directory_structure_max_lines"]
            include_full = content_opts["include_full_content"]
            max_length = content_opts["max_total_length"]
            focus_file_summary_length = content_opts["focus_file_summary_length"]
            max_focus_file_chars = content_opts["max_focus_file_chars"]
            max_depth = scan_opts["max_depth"]
            file_extensions = set(scan_opts["file_extensions"])
            exclude_patterns = set(scan_opts["exclude_patterns"])
            max_files = scan_opts["max_files"]
            max_file_size = self._parse_size(scan_opts["max_file_size"])

            # 컨텍스트 구성
            parts = []

            # focus_paths가 있을 때만 워크스페이스 정보 표시
            if focus_paths:
                parts.append(f"## 🌳 워크스페이스: {workspace_path}")
                parts.append("")

            # 1. 전체 구조 표시 (옵션이 켜져있고 focus_paths가 있을 때만)
            if show_directory_structure and focus_paths:
                structure = await self._get_structure(
                    workspace_path, max_depth, file_extensions, exclude_patterns, directory_structure_max_lines
                )
                if structure:
                    parts.append("### 📂 디렉토리 구조")
                    parts.append("```")
                    parts.append(structure)
                    parts.append("```")
                    parts.append("")

            # 2. 포커스 파일들 (우선순위)
            if focus_paths:
                parts.append("### 🎯 포커스 파일")
                for focus_path in focus_paths:
                    full_path = workspace_path / focus_path
                    if full_path.exists():
                        content = await self._read_file_cached(full_path, max_file_size)
                        if content:
                            parts.append(f"#### `{full_path}`")
                            rendered_content = self._format_focus_content(
                                content,
                                include_full=include_full,
                                focus_file_summary_length=focus_file_summary_length,
                                max_focus_file_chars=max_focus_file_chars,
                            )
                            parts.append("```")
                            parts.append(rendered_content)
                            parts.append("```")
                            parts.append("")

            # 3. 활성 파일 목록 (focus_paths가 있을 때만 표시)
            active_files_opts = display_opts.get("show_active_files", False)
            if focus_paths and active_files_opts:
                active_files = await self._scan_active_files(
                    workspace_path, file_extensions, exclude_patterns, max_files
                )

                if active_files:
                    parts.append("### 📜 활성 파일 목록")
                    for file_path in active_files[:max_files]:
                        rel_path = Path(file_path).relative_to(workspace_path)
                        parts.append(f"- `{workspace_path / rel_path}`")
                    parts.append("")

            # 크기 제한
            context = "\n".join(parts)
            if max_length > 0 and len(context) > max_length:
                context = self._truncate_context(context, max_length)

            if not context:
                return []

            logger.info(f"[WorkspaceFilter] Generated {len(context)} chars from {workspace_path}")
            return [
                ContextPart(
                    type="system_prompt",
                    content=context,
                    metadata={"source_filter": "workspace_filter", "workspace_path": str(workspace_path)},
                )
            ]

        except Exception as e:
            logger.error(f"워크스페이스 필터 적용 실패: {e}")
            # ContextBuilder owns partial-failure policy.  Returning [] here
            # converts an unexpected filesystem/configuration failure into a
            # false successful empty context and bypasses
            # allow_partial_filter_failures entirely.
            raise

    def _resolve_workspace_config(self, workspace_cfg: Any) -> dict[str, Any]:
        """workspace_filter canonical 키만 해석하여 실행 설정으로 변환한다."""
        cfg = workspace_cfg if isinstance(workspace_cfg, dict) else {}
        display_opts_raw = cfg.get("display_options")
        content_opts_raw = cfg.get("content_options")
        scan_opts_raw = cfg.get("scan_options")

        display_opts = display_opts_raw if isinstance(display_opts_raw, dict) else {}
        content_opts = content_opts_raw if isinstance(content_opts_raw, dict) else {}
        scan_opts = scan_opts_raw if isinstance(scan_opts_raw, dict) else {}

        root_path = cfg.get("root_path")
        if isinstance(root_path, (str, Path)):
            root_path_value = str(root_path).strip()
        else:
            root_path_value = ""

        focus_paths = self._normalize_string_list(cfg.get("focus"), default=[])
        file_extensions = self._normalize_string_list(scan_opts.get("file_extensions"), default=self.TEXT_EXTENSIONS)
        exclude_patterns = self._normalize_string_list(scan_opts.get("exclude_patterns"), default=self.DEFAULT_EXCLUDE)

        return {
            "enabled": self._coerce_bool(cfg.get("enabled"), default=True),
            "root_path": root_path_value,
            "focus": focus_paths,
            "display_options": {
                "show_directory_structure": self._coerce_bool(
                    display_opts.get("show_directory_structure"),
                    default=False,
                ),
                "directory_structure_max_lines": self._coerce_int(
                    display_opts.get("directory_structure_max_lines"),
                    default=100,
                    minimum=0,
                ),
                "show_active_files": self._coerce_bool(display_opts.get("show_active_files"), default=False),
            },
            "content_options": {
                "include_full_content": self._coerce_bool(content_opts.get("include_full_content"), default=True),
                "max_total_length": self._coerce_int(content_opts.get("max_total_length"), default=300000, minimum=0),
                "focus_file_summary_length": self._coerce_int(
                    content_opts.get("focus_file_summary_length"),
                    default=0,
                    minimum=0,
                ),
                "max_focus_file_chars": self._coerce_int(
                    content_opts.get("max_focus_file_chars"),
                    default=0,
                    minimum=0,
                ),
            },
            "scan_options": {
                "max_depth": self._coerce_int(scan_opts.get("max_depth"), default=3, minimum=1),
                "file_extensions": file_extensions,
                "exclude_patterns": exclude_patterns,
                "max_files": self._coerce_int(scan_opts.get("max_files"), default=100, minimum=1),
                "max_file_size": scan_opts.get("max_file_size", "500KB"),
            },
        }

    @staticmethod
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

    @staticmethod
    def _coerce_int(value: Any, *, default: int, minimum: int) -> int:
        try:
            coerced = int(value)
        except (TypeError, ValueError):
            return default
        return max(minimum, coerced)

    @staticmethod
    def _normalize_string_list(value: Any, *, default: set[str] | list[str]) -> list[str]:
        if not isinstance(value, (list, tuple, set)):
            return sorted(str(item).strip() for item in default if str(item).strip())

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

    def resolve_sensor_dependency_entries(
        self,
        workspace_cfg: dict[str, Any],
    ) -> tuple[Path | None, list[tuple[str, int, int]], str]:
        """Resolve a compact signature over the workspace surface this filter renders."""

        root_text = str(workspace_cfg.get("root_path") or "").strip()
        if not root_text:
            return None, [], "unconfigured"
        root = Path(root_text).expanduser().resolve()
        if not root.exists() or not root.is_dir():
            return root, [], "root_unavailable"

        focus_paths = workspace_cfg.get("focus")
        focus = [str(item).strip() for item in focus_paths if str(item).strip()] if isinstance(focus_paths, list) else []
        display_options = workspace_cfg.get("display_options") if isinstance(workspace_cfg.get("display_options"), dict) else {}
        scan_options = workspace_cfg.get("scan_options") if isinstance(workspace_cfg.get("scan_options"), dict) else {}
        show_directory_structure = bool(display_options.get("show_directory_structure"))
        show_active_files = bool(display_options.get("show_active_files"))

        entries: list[tuple[str, int, int]] = []
        seen: set[str] = set()

        def add_path(path: Path) -> None:
            try:
                resolved = path.expanduser().resolve()
                resolved.relative_to(root)
                stat = resolved.stat()
            except Exception:
                return
            rel_path = str(resolved.relative_to(root))
            if rel_path in seen:
                return
            seen.add(rel_path)
            entries.append((rel_path, int(stat.st_mtime_ns), int(stat.st_size)))

        for raw_focus in focus:
            add_path(root / raw_focus)

        # Broad surfaces are rendered only when at least one explicit focus path
        # exists. Reuse the exact render traversals so sensor invalidation cannot
        # drift from directory-structure or active-file output semantics.
        if focus and show_directory_structure:
            extensions = set(scan_options.get("file_extensions") or [])
            excludes = set(scan_options.get("exclude_patterns") or [])
            max_depth = max(int(scan_options.get("max_depth") or 3), 1)
            max_lines = max(int(display_options.get("directory_structure_max_lines") or 0), 0)
            _, structure_paths = self._build_structure_snapshot(
                root,
                max_depth,
                extensions,
                excludes,
                max_lines,
            )
            for dependency_path in structure_paths:
                add_path(dependency_path)

        if focus and show_active_files:
            extensions = set(scan_options.get("file_extensions") or [])
            excludes = set(scan_options.get("exclude_patterns") or [])
            max_files = max(int(scan_options.get("max_files") or 100), 1)
            for active_file in self._scan_active_files_sync(
                root,
                extensions,
                excludes,
                max_files,
            ):
                add_path(Path(active_file))

        entries.sort(key=lambda item: item[0].lower())
        if not entries:
            add_path(root)
        return root, entries, "ready"

    def _format_focus_content(
        self,
        content: str,
        *,
        include_full: bool,
        focus_file_summary_length: int,
        max_focus_file_chars: int,
    ) -> str:
        """Render one focus file with an opt-in per-file content cap.

        `max_focus_file_chars=0` preserves the historical behavior. When a
        positive cap is configured, at most that many source characters are
        projected for this focus file while preserving head/tail context.
        """
        if max_focus_file_chars > 0 and len(content) > max_focus_file_chars:
            return self._truncate_focus_content(content, max_focus_file_chars)

        if include_full:
            return content

        if focus_file_summary_length > 0 and len(content) > focus_file_summary_length:
            return self._truncate_focus_content(content, focus_file_summary_length)
        return content

    @staticmethod
    def _truncate_focus_content(content: str, max_chars: int) -> str:
        return truncate_text_middle(content, max_chars=max_chars)

    @staticmethod
    def _build_structure_snapshot(
        root: Path,
        max_depth: int,
        extensions: set[str],
        excludes: set[str],
        max_lines: int = 0,
    ) -> tuple[list[str], list[Path]]:
        """Return rendered structure lines and every path that can affect them."""
        if max_lines == 1:
            return [f"{root.name}/"], [root]

        lines: list[str] = []
        dependency_paths: list[Path] = [root]
        tail_limit = max(max_lines, 0)
        tail_buffer: deque[str] = deque(maxlen=tail_limit) if tail_limit > 0 else deque()
        total_lines = 0

        def emit(line: str) -> None:
            nonlocal total_lines
            total_lines += 1
            if max_lines <= 0:
                lines.append(line)
                return
            if len(lines) < max_lines:
                lines.append(line)
            if tail_limit > 0:
                tail_buffer.append(line)

        def should_exclude(path: Path) -> bool:
            for part in path.parts:
                if part in excludes:
                    return True
                for pattern in excludes:
                    if pattern.startswith("*") and part.endswith(pattern[1:]):
                        return True
            return False

        def walk_dir(path: Path, prefix: str = "", depth: int = 0) -> None:
            if depth > max_depth:
                return

            try:
                items = sorted(path.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower()))
                filtered_items = [item for item in items if not should_exclude(item)]

                for index, item in enumerate(filtered_items):
                    is_last = index == len(filtered_items) - 1
                    current = "└── " if is_last else "├── "
                    next_prefix = prefix + ("    " if is_last else "│   ")

                    if item.is_dir():
                        dependency_paths.append(item)
                        emit(f"{prefix}{current}{item.name}/")
                        if depth < max_depth:
                            walk_dir(item, next_prefix, depth + 1)
                    elif item.suffix in extensions:
                        dependency_paths.append(item)
                        emit(f"{prefix}{current}{item.name}")
            except PermissionError:
                pass

        emit(f"{root.name}/")
        walk_dir(root, "", 0)

        if max_lines <= 0 or total_lines <= max_lines:
            return lines, dependency_paths
        if max_lines <= 2:
            return lines[:max_lines], dependency_paths

        half_lines = max_lines // 2
        tail_count = max_lines - half_lines - 1
        omitted_lines = max(total_lines - half_lines - tail_count, 0)
        rendered_lines = lines[:half_lines] + [f"... {omitted_lines} lines omitted ..."] + list(tail_buffer)[-tail_count:]
        return rendered_lines, dependency_paths

    @staticmethod
    def _scan_active_files_sync(
        root: Path,
        extensions: set[str],
        excludes: set[str],
        max_files: int,
    ) -> list[str]:
        """Return the exact active-file list used by both rendering and sensors."""
        files: list[str] = []
        if max_files <= 0:
            return files

        def should_exclude(path: Path) -> bool:
            for part in path.parts:
                if part in excludes:
                    return True
            return False

        stack = [root]
        while stack and len(files) < max_files:
            current = stack.pop()
            try:
                children = sorted(
                    current.iterdir(),
                    key=lambda item: (not item.is_dir(), item.name.lower()),
                    reverse=True,
                )
            except (OSError, PermissionError):
                continue

            for child in children:
                if len(files) >= max_files:
                    break
                if should_exclude(child):
                    continue
                try:
                    is_dir = child.is_dir()
                except OSError:
                    continue
                if is_dir:
                    stack.append(child)
                    continue
                try:
                    is_file = child.is_file()
                except OSError:
                    continue
                if is_file and child.suffix in extensions:
                    files.append(str(child))

        return files

    async def _get_structure(
        self, root: Path, max_depth: int, extensions: set[str], excludes: set[str], max_lines: int = 0
    ) -> str:
        """디렉토리 구조 생성 (비동기 - 이벤트 루프 블로킹 방지).

        출력 계약은 유지하되, max_lines가 지정된 경우 필요한 head/tail 윈도우만
        보존한다. 기존 구현은 전체 트리를 끝까지 만든 뒤 잘랐기 때문에 대형
        workspace에서 ContextBuilder hot path를 불필요하게 점유할 수 있었다.
        """

        # 동기 I/O를 별도 스레드에서 실행하여 이벤트 루프 블로킹 방지
        lines, _ = await asyncio.to_thread(
            self._build_structure_snapshot,
            root,
            max_depth,
            extensions,
            excludes,
            max_lines,
        )
        return "\n".join(lines)

    async def _scan_active_files(
        self, root: Path, extensions: set[str], excludes: set[str], max_files: int
    ) -> list[str]:
        """활성 파일 스캔 (비동기 - 이벤트 루프 블로킹 방지).

        기능 계약은 기존처럼 최대 max_files개의 경로를 반환하는 것이다. 다만
        Path.rglob("*")는 max_files에 도달하기 전까지 깊은 생성기 탐색을 계속할 수
        있으므로, 명시 stack 탐색으로 필요한 수량을 찾는 즉시 하위 탐색을 멈춘다.
        """

        # 동기 I/O를 별도 스레드에서 실행
        return await asyncio.to_thread(
            self._scan_active_files_sync,
            root,
            extensions,
            excludes,
            max_files,
        )

    async def _read_file_cached(self, file_path: Path, max_size: int) -> str | None:
        """
        수정 시간(mtime) 기반 캐시를 사용해 파일을 읽습니다.
        """
        path_str = str(file_path.resolve())

        try:
            stat_result = file_path.stat()
        except FileNotFoundError:
            await self._evict_cache(path_str)
            return None
        except Exception as exc:
            logger.debug(f"[WorkspaceFilter] stat failed for {file_path}: {exc}")
            await self._evict_cache(path_str)
            return None

        mtime_ns = stat_result.st_mtime_ns
        size = stat_result.st_size

        # 캐시 조회: mtime_ns와 size를 함께 비교해 동일 timestamp 내 크기 변경까지 감지한다.
        cached = None
        async with _CACHE_LOCK:
            cached = _FILE_CACHE.get(path_str)
        if cached and cached[0] == mtime_ns and cached[1] == size:
            return cached[2]

        # 캐시 미스 → 디스크에서 읽기
        if size > max_size:
            content = f"[파일이 너무 큼: {size} bytes]"
        else:
            try:
                content = await asyncio.to_thread(file_path.read_text, encoding="utf-8", errors="ignore")
            except FileNotFoundError:
                await self._evict_cache(path_str)
                return None
            except Exception as exc:
                logger.debug(f"[WorkspaceFilter] 파일 읽기 실패 {file_path}: {exc}")
                await self._evict_cache(path_str)
                return None

        # 재확인 후 캐시에 저장 (읽는 동안 변경되었을 수 있으므로 mtime/size 갱신 시도)
        try:
            latest_stat = file_path.stat()
            latest_mtime_ns = latest_stat.st_mtime_ns
            latest_size = latest_stat.st_size
        except Exception:
            latest_mtime_ns = mtime_ns
            latest_size = size

        async with _CACHE_LOCK:
            _FILE_CACHE[path_str] = (latest_mtime_ns, latest_size, content)

        return content

    async def _evict_cache(self, path_str: str) -> None:
        """캐시에서 특정 파일을 제거합니다."""
        async with _CACHE_LOCK:
            _FILE_CACHE.pop(path_str, None)

    def _parse_size(self, size_str: str) -> int:
        """크기 문자열 파싱"""
        if isinstance(size_str, int):
            return size_str

        size_str = str(size_str).upper().strip()
        units = {
            "GB": 1024 * 1024 * 1024,
            "MB": 1024 * 1024,
            "KB": 1024,
            "K": 1024,  # K도 KB로 처리
            "B": 1,
        }

        for unit, multiplier in units.items():
            if size_str.endswith(unit):
                number_str = size_str[: -len(unit)].strip()
                if number_str:
                    try:
                        number = float(number_str)
                        return int(number * multiplier)
                    except ValueError:
                        pass

        # 단위 없이 숫자만 있는 경우
        try:
            return int(float(size_str))
        except ValueError:
            # 파싱 실패시 기본값 500KB
            return 500 * 1024

    def _truncate_context(self, context: str, max_length: int) -> str:
        """Apply the configured exact total-character budget, marker included."""
        return truncate_text_middle(context, max_chars=max_length)

    async def cleanup(self):
        """정리 작업"""
        # 파일 감시자가 있다면 정리
        for watcher in self._watchers.values():
            try:
                watcher.stop()
            except Exception as e:
                logger.debug(f"Error stopping file watcher: {e}")
        self._watchers.clear()

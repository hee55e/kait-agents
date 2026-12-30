# 파일명: services/context_filters/project_filter.py
"""
프로젝트 필터 - Claude 프로젝트 스타일 고정 컨텍스트
파일 내용을 DB에 저장하여 어디서든 접근 가능
10억 명 규모 지원을 위한 완전 무상태 설계
"""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from kait_os_main.modules.content_processing.parsers import UniversalFileParser
from kait_os_main.core.filesystem.exclude_policy import DEFAULT_BROAD_DISCOVERY_EXCLUDED_DIRS
from kait_os_main.core.runtime.service_ports import get_document_intelligence_service
from kait_os_main.schemas.context import ContextPart
from kait_os_main.utils.logger import get_logger
from kait_os_main.utils.text_truncation import truncate_text_middle

from kait_os_main.core.context.filters.base import BaseContextFilter

logger = get_logger(__name__)


class ProjectFilter(BaseContextFilter):
    """
    Claude 스타일 프로젝트 필터

    특징:
    - 파일 내용을 DB에 저장 (어디서든 접근 가능)
    - 완전 무상태 설계 (10억 명 규모 지원)
    - 프로젝트당 용량 제한 관리
    - 파일 버전 관리 지원
    - 요청별 완전 격리
    """
    filter_type = "project"
    requires_database = False

    # Broad directory exclusions for project folder scans only. Explicitly
    # attached files remain readable by path.
    DEFAULT_EXCLUDE_PATTERNS = set(DEFAULT_BROAD_DISCOVERY_EXCLUDED_DIRS) | {
        ".idea",
        ".vscode",
        ".claude",
        "assets",
        "_archive_trash",
    }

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

    def __init__(self, db_connection=None):
        """무상태 초기화 - 아무것도 저장하지 않음"""
        super().__init__(db_connection)
        self.file_parser = UniversalFileParser()
        self.document_intelligence_service = get_document_intelligence_service()

    async def initialize(self):
        """무상태이므로 초기화 불필요"""
        pass

    async def apply(self, processor, pipeline_state: dict[str, Any], user_id: UUID = None) -> list[ContextPart]:
        """
        무상태 프로젝트 필터 적용
        매 요청마다 독립적으로 파일을 읽어서 반환

        Returns:
            List[ContextPart]: 프로젝트 컨텍스트를 담은 ContextPart 리스트
        """
        try:
            # processor가 None인 경우 처리
            if not processor:
                return []

            cfg = getattr(processor, "config", {}) or {}
            project_cfg = cfg.get("project_filter") or {}

            # 설정 추출
            include_full = project_cfg.get("include_full_documents", True)
            file_summary_length = project_cfg.get("file_summary_length", 0)  # 0 for unlimited
            files = project_cfg.get("files") or []
            folders = project_cfg.get("folders") or []

            logger.info(
                f"[ProjectFilter] Starting - Files: {len(files)}, Folders: {len(folders)}, Time: {datetime.now().isoformat()}"
            )

            parts = []

            # 1. 개별 파일 처리
            if files:
                file_parts = await self._process_files_stateless(files, include_full, file_summary_length)
                if file_parts:
                    parts.append("## 📎 첨부 파일")
                    parts.extend(file_parts)
                    parts.append("")

            # 2. 폴더 처리
            if folders:
                folder_parts = await self._process_folders_stateless(folders, include_full)
                if folder_parts:
                    parts.append("## 📄 프로젝트 폴더")
                    parts.extend(folder_parts)
                    parts.append("")

            if not parts:
                # 빈 프로젝트인 경우에도 ContextPart 반환
                return [
                    ContextPart(
                        type="system_prompt",
                        content="",
                        metadata={"source": "project_filter", "source_filter": "project_filter", "status": "empty"},
                    )
                ]

            context = "\n".join(parts)

            max_length = project_cfg.get("max_context_length", 200000)
            if max_length > 0 and len(context) > max_length:
                context = self._truncate_context(context, max_length)

            # ContextPart 객체로 래핑하여 반환
            return [
                ContextPart(
                    type="system_prompt",
                    content=context,
                    metadata={
                        "source": "project_filter",
                        "source_filter": "project_filter",
                        "file_count": len(files),
                        "folder_count": len(folders),
                        "include_full_documents": include_full,
                    },
                )
            ]

        except Exception as e:
            logger.error(f"프로젝트 필터 적용 실패: {e}")
            # 에러인 경우에도 ContextPart 반환 (빈 내용)
            return [
                ContextPart(
                    type="system_prompt",
                    content="",
                    metadata={"source": "project_filter", "source_filter": "project_filter", "error": str(e)},
                )
            ]

    async def _process_files_stateless(
        self, files: list[dict], include_full: bool, file_summary_length: int
    ) -> list[str]:
        """
        무상태 파일 처리 - 실시간 읽기
        """
        parts = []

        for att in files:
            try:
                name = att.get("filename") or att.get("file_name") or "file"
                b64 = att.get("content_base64") or att.get("file_data") or att.get("content")
                url = att.get("url") or att.get("file_url")
                file_path = att.get("file_path")

                logger.info(f"[ProjectFilter] Processing file: {name}")

                max_chars_limit = None
                if not include_full:
                    max_chars_limit = file_summary_length if file_summary_length > 0 else None

                if b64:
                    try:
                        raw = base64.b64decode(b64)
                    except Exception as e:
                        logger.warning(f"Failed to decode base64 for {name}: {e}")
                        raw = b""

                    res = self.document_intelligence_service.parse_bytes(name, raw)
                    block = self.document_intelligence_service.to_context_block(
                        res, include_header=True, max_chars=max_chars_limit
                    )
                    parts.append(f"{name}\n{block}")

                elif url:
                    res = await self.document_intelligence_service.parse_url(url, filename_hint=name)
                    block = self.document_intelligence_service.to_context_block(
                        res, include_header=True, max_chars=max_chars_limit
                    )
                    parts.append(f"{name} (URL)\n{block}")

                elif file_path:
                    absolute_path = str(Path(file_path).resolve())
                    content = await self._read_file(absolute_path)

                    if content:
                        parts.append(f"📄 **{name}**")
                        if include_full:
                            parts.append(f"```\n{content}\n```")
                        else:
                            if file_summary_length > 0 and len(content) > file_summary_length:
                                parts.append(f"```\n{content[:file_summary_length]}...\n```")
                            else:
                                parts.append(f"```\n{content}\n```")
                    else:
                        parts.append(f"📄 **{name}** (파일을 읽을 수 없음)")
                else:
                    parts.append(f"{name} (내용 없음)")

            except Exception as e:
                logger.error(f"파일 처리 실패 {att}: {e}")
                continue

        return parts

    async def _process_folders_stateless(self, folders_config: list[dict], include_full: bool) -> list[str]:
        """
        폴더 처리 - DB에 저장된 내용 우선 사용
        """
        parts = []

        for folder_cfg in folders_config:
            try:
                folder_path = Path(folder_cfg.get("folder_path", ""))
                if not folder_path.exists() or not folder_path.is_dir():
                    logger.warning(f"폴더를 찾을 수 없음: {folder_path}")
                    continue

                absolute_folder_path = folder_path.resolve()

                recursive = folder_cfg.get("recursive", True)
                file_extensions = set(folder_cfg.get("file_extensions", self.TEXT_EXTENSIONS))
                exclude_patterns = set(folder_cfg.get("exclude_patterns", [])) | self.DEFAULT_EXCLUDE_PATTERNS
                max_files = folder_cfg.get("max_files", 50)
                max_file_size = self._parse_size(folder_cfg.get("max_file_size", "1MB"))

                files = await self._scan_folder(
                    absolute_folder_path, recursive, file_extensions, exclude_patterns, max_files, max_file_size
                )

                folder_context = []
                folder_context.append(f"### 📄 {folder_cfg.get('name', absolute_folder_path.name)}")
                folder_context.append(f"파일 수: {len(files)}")
                folder_context.append("")

                if include_full and files:
                    max_file_content_length = folder_cfg.get("max_file_content_length", 0)  # Default 0 = unlimited
                    folder_context.append("📝 **파일 내용:**")
                    folder_context.append("")

                    for file_path in files[:max_files]:
                        stored_content = folder_cfg.get("file_contents", {}).get(file_path)

                        if stored_content:
                            content = stored_content
                        else:
                            content = await self._read_file(file_path)

                        if content:
                            rel_path = Path(file_path).relative_to(absolute_folder_path)
                            folder_context.append(f"#### {rel_path}")
                            folder_context.append("```")

                            if max_file_content_length > 0 and len(content) > max_file_content_length:
                                folder_context.append(content[:max_file_content_length])
                                folder_context.append(f"... ({len(content) - max_file_content_length}자 생략)")
                            else:
                                folder_context.append(content)
                            folder_context.append("```")
                            folder_context.append("")

                parts.append("\n".join(folder_context))

            except Exception as e:
                logger.error(f"폴더 처리 실패 {folder_cfg}: {e}")
                continue

        return parts

    async def _scan_folder(
        self,
        folder_path: Path,
        recursive: bool,
        file_extensions: set[str],
        exclude_patterns: set[str],
        max_files: int,
        max_file_size: int,
    ) -> list[str]:
        """폴더를 스캔하여 파일 목록 반환 (비동기 - 이벤트 루프 블로킹 방지)"""

        def _sync_scan() -> list[str]:
            """동기 폴더 스캔 (to_thread에서 실행)"""
            files = []
            exclude_suffixes = [p[1:] for p in exclude_patterns if p.startswith("*")]
            exclude_exact = {p for p in exclude_patterns if not p.startswith("*")}

            def should_exclude_fast(path: Path) -> bool:
                parts_set = set(path.parts)
                if parts_set & exclude_exact:
                    return True

                for part in path.parts:
                    for suffix in exclude_suffixes:
                        if part.endswith(suffix):
                            return True
                return False

            pattern = "**/*" if recursive else "*"

            try:
                all_paths = list(folder_path.glob(pattern))
            except Exception as e:
                logger.warning(f"Failed to glob {folder_path}: {e}")
                return []

            for file_path in all_paths:
                if len(files) >= max_files:
                    break
                if not file_path.is_file():
                    continue
                if file_extensions and file_path.suffix not in file_extensions:
                    continue
                if should_exclude_fast(file_path):
                    continue

                if max_file_size < float("inf"):
                    try:
                        if file_path.stat().st_size > max_file_size:
                            continue
                    except (OSError, PermissionError) as e:
                        logger.debug(f"Cannot access file {file_path}: {e}")
                        continue

                files.append(str(file_path))

            return sorted(files)

        return await asyncio.to_thread(_sync_scan)

    async def _read_file(self, file_path: str) -> str | None:
        """실시간 파일 읽기 (비동기 - 이벤트 루프 블로킹 방지)"""
        resolved_path = Path(file_path).resolve()

        def _sync_read_text() -> str | None:
            """동기 텍스트 파일 읽기 (to_thread에서 실행)"""
            try:
                if not resolved_path.exists():
                    logger.warning(f"[ProjectFilter] File not found: {resolved_path}")
                    return None

                mtime = resolved_path.stat().st_mtime
                mtime_str = datetime.fromtimestamp(mtime).isoformat()
                logger.info(f"[ProjectFilter] Reading file: {resolved_path} modified at: {mtime_str}")

                with open(resolved_path, encoding="utf-8", errors="ignore", buffering=1) as f:
                    return f.read()
            except Exception as e:
                logger.error(f"파일 읽기 실패 {resolved_path}: {e}")
                return None

        try:
            if resolved_path.suffix in self.TEXT_EXTENSIONS:
                return await asyncio.to_thread(_sync_read_text)
            else:
                # 바이너리 파일은 파서 사용 (이미 비동기 처리)
                return await self.file_parser.parse_file(str(resolved_path))
        except Exception as e:
            logger.error(f"파일 읽기 실패 {resolved_path}: {e}")
            return None

    def _parse_size(self, size_str: str) -> int:
        """크기 문자열을 바이트로 변환"""
        if isinstance(size_str, list):
            size_str = size_str[0] if size_str else "1MB"
        elif not isinstance(size_str, str):
            size_str = "1MB"

        size_str = size_str.upper().strip()
        units = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3}

        for unit, multiplier in units.items():
            if size_str.endswith(unit):
                number = float(size_str[: -len(unit)])
                return int(number * multiplier)

        return int(size_str)

    def _truncate_context(self, context: str, max_length: int) -> str:
        """컨텍스트를 최대 길이로 자르기"""
        if len(context) <= max_length:
            return context

        return truncate_text_middle(context, max_chars=max_length)

"""
FileViewportSession - File-based Editor Session

파일 기반 에디터 세션입니다.
AI가 파일을 열고, 편집하고, 저장할 수 있습니다.

미래 확장 가능:
- LSP 통합 (자동완성, 진단)
- 다중 커서
- Diff 뷰
- Connector Agent 작업 공간

현재 버전은 기본 파일 읽기/쓰기/검색 기능을 제공합니다.
"""

import logging
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ...base import BaseViewportSession, ViewportSessionStatus

logger = logging.getLogger(__name__)

# 언어 감지 맵
LANGUAGE_EXTENSIONS = {
    ".py": "python",
    ".js": "javascript",
    ".ts": "typescript",
    ".jsx": "javascriptreact",
    ".tsx": "typescriptreact",
    ".json": "json",
    ".md": "markdown",
    ".html": "html",
    ".css": "css",
    ".scss": "scss",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".xml": "xml",
    ".sql": "sql",
    ".sh": "shell",
    ".bash": "shell",
    ".ps1": "powershell",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".c": "c",
    ".cpp": "cpp",
    ".h": "c",
    ".hpp": "cpp",
    ".rb": "ruby",
    ".php": "php",
    ".swift": "swift",
    ".kt": "kotlin",
    ".r": "r",
    ".R": "r",
    ".toml": "toml",
    ".ini": "ini",
    ".env": "dotenv",
    ".gitignore": "gitignore",
    ".dockerfile": "dockerfile",
}


class FileViewportSession(BaseViewportSession):
    """
    파일 기반 에디터 세션.

    주요 기능:
    1. 파일 열기/저장
    2. 콘텐츠 조회/수정
    3. 검색/치환
    4. 커서/선택 영역 관리

    설계 원칙:
    - 상태는 서버에서 관리
    - 프론트엔드는 순수 렌더러
    - AI 제어 가능
    """

    slot_type = "file"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        # 에디터 상태
        self._file_path: str | None = None
        self._content: str = ""
        self._original_content: str = ""  # 변경 감지용
        self._language: str = "plaintext"
        self._readonly: bool = self.config.get("readonly", False)

        # 커서/선택 상태
        self._cursor_line: int = 1
        self._cursor_column: int = 1
        self._selection_start: dict[str, int] | None = None
        self._selection_end: dict[str, int] | None = None

        # 메타데이터
        self._encoding: str = "utf-8"
        self._line_count: int = 0
        self._file_size: int = 0
        self._file_size: int = 0
        self._is_modified: bool = False

    async def start(self) -> None:
        """세션 시작 - 초기 파일 열기"""
        initial_file = self.config.get("file_path")

        if initial_file:
            await self._open_file(initial_file)

        self._running = True
        self.status = ViewportSessionStatus.RUNNING

        # 초기 상태 설정
        self.update_state(
            file_path=self._file_path,
            language=self._language,
            readonly=self._readonly,
            cursor={"line": self._cursor_line, "column": self._cursor_column},
            is_modified=self._is_modified,
            line_count=self._line_count,
        )

        logger.info(f"File editor session started: {self.session_id}")

    async def stop(self) -> None:
        """세션 종료"""
        self._running = False
        self.status = ViewportSessionStatus.STOPPED

        # 변경사항 경고 (저장하지 않음 - 명시적 저장 필요)
        if self._is_modified:
            logger.warning(f"File session {self.session_id} closed with unsaved changes")

        logger.info(f"File editor session stopped: {self.session_id}")

    async def stream_updates(self) -> AsyncIterator[dict[str, Any]]:
        """
        에디터 상태 스트리밍.

        실시간 변경은 없지만, 초기 상태와 연결 유지 이벤트를 전송합니다.
        실제 변경은 action을 통해 발생하고, 결과가 즉시 반환됩니다.
        """
        import asyncio

        # 초기 상태 전송
        yield {
            "type": "file_state",
            "timestamp": datetime.now(UTC).isoformat(),
            "file_path": self._file_path,
            "content": self._content,
            "language": self._language,
            "readonly": self._readonly,
            "cursor": {"line": self._cursor_line, "column": self._cursor_column},
            "selection": self._get_selection_dict(),
            "is_modified": self._is_modified,
            "line_count": self._line_count,
            "file_size": self._file_size,
        }

        # Keepalive 루프
        while self._running:
            await asyncio.sleep(30)  # 30초마다
            if self._running:
                yield {
                    "type": "keepalive",
                    "timestamp": datetime.now(UTC).isoformat(),
                }

    async def handle_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """파일 에디터 액션 처리"""
        try:
            if action == "open_file":
                return await self._action_open_file(params)

            elif action == "save_file":
                return await self._action_save_file(params)

            elif action == "get_content":
                return await self._action_get_content()

            elif action == "set_content":
                return await self._action_set_content(params)

            elif action == "goto_line":
                return await self._action_goto_line(params)

            elif action == "find":
                return await self._action_find(params)

            elif action == "replace":
                return await self._action_replace(params)

            elif action == "get_selection":
                return await self._action_get_selection()

            elif action == "set_selection":
                return await self._action_set_selection(params)

            elif action == "get_line":
                return await self._action_get_line(params)

            elif action == "insert_text":
                return await self._action_insert_text(params)

            else:
                return {"success": False, "error": f"Unknown action: {action}"}

        except Exception as e:
            logger.error(f"File editor action '{action}' failed: {e}")
            return {"success": False, "error": str(e)}

    # ==================== Internal Methods ====================

    async def _open_file(self, file_path: str) -> dict[str, Any]:
        """파일 열기 내부 로직"""
        path = Path(file_path)

        if not path.exists():
            raise FileNotFoundError(f"File not found: {file_path}")

        if not path.is_file():
            raise ValueError(f"Not a file: {file_path}")

        # 파일 크기 제한 (10MB)
        file_size = path.stat().st_size
        if file_size > 10 * 1024 * 1024:
            raise ValueError(f"File too large: {file_size} bytes (max 10MB)")

        # 파일 읽기
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            # UTF-8 실패 시 latin-1 시도
            content = path.read_text(encoding="latin-1")
            self._encoding = "latin-1"

        # 상태 업데이트
        self._file_path = str(path.absolute())

        self._content = content
        self._original_content = content
        self._language = self._detect_language(path)
        self._line_count = content.count("\n") + 1
        self._file_size = file_size
        self._is_modified = False
        self._cursor_line = 1
        self._cursor_column = 1
        self._selection_start = None
        self._selection_end = None

        self.update_state(
            file_path=self._file_path,
            language=self._language,
            is_modified=False,
            line_count=self._line_count,
        )

        return {
            "file_path": self._file_path,
            "language": self._language,
            "line_count": self._line_count,
            "file_size": self._file_size,
        }

    def _detect_language(self, path: Path) -> str:
        """파일 확장자로 언어 감지"""
        if self.config.get("language", "auto") != "auto":
            return self.config.get("language")

        suffix = path.suffix.lower()

        # 특수 파일명 처리
        if path.name.lower() == "dockerfile":
            return "dockerfile"
        if path.name.lower() == "makefile":
            return "makefile"

        return LANGUAGE_EXTENSIONS.get(suffix, "plaintext")

    def _get_selection_dict(self) -> dict[str, Any] | None:
        """선택 영역 딕셔너리 반환"""
        if self._selection_start and self._selection_end:
            return {
                "start": self._selection_start,
                "end": self._selection_end,
            }
        return None

    def _get_lines(self) -> list[str]:
        """콘텐츠를 줄 단위로 분리"""
        return self._content.split("\n")

    # ==================== Action Handlers ====================

    async def _action_open_file(self, params: dict[str, Any]) -> dict[str, Any]:
        """파일 열기 액션"""
        file_path = params.get("file_path")
        if not file_path:
            return {"success": False, "error": "file_path is required"}

        self._readonly = params.get("readonly", self._readonly)

        result = await self._open_file(file_path)
        return {"success": True, **result}

    async def _action_save_file(self, params: dict[str, Any]) -> dict[str, Any]:
        """파일 저장 액션"""
        if self._readonly:
            return {"success": False, "error": "File is read-only"}

        # 다른 경로로 저장 가능
        save_path = params.get("file_path", self._file_path)
        if not save_path:
            return {"success": False, "error": "No file path specified"}

        path = Path(save_path)

        # 디렉토리 존재 확인
        if not path.parent.exists():
            return {"success": False, "error": f"Directory does not exist: {path.parent}"}

        # 파일 저장
        path.write_text(self._content, encoding=self._encoding)

        # 상태 업데이트
        self._file_path = str(path.absolute())
        self._original_content = self._content
        self._is_modified = False

        self.update_state(
            file_path=self._file_path,
            is_modified=False,
        )

        logger.info(f"File saved: {self._file_path}")

        return {
            "success": True,
            "file_path": self._file_path,
            "bytes_written": len(self._content.encode(self._encoding)),
        }

    async def _action_get_content(self) -> dict[str, Any]:
        """현재 콘텐츠 조회"""
        return {
            "success": True,
            "content": self._content,
            "line_count": self._line_count,
            "is_modified": self._is_modified,
        }

    async def _action_set_content(self, params: dict[str, Any]) -> dict[str, Any]:
        """콘텐츠 설정"""
        if self._readonly:
            return {"success": False, "error": "File is read-only"}

        content = params.get("content", "")
        self._content = content
        self._line_count = content.count("\n") + 1
        self._is_modified = content != self._original_content

        self.update_state(
            is_modified=self._is_modified,
            line_count=self._line_count,
        )

        return {
            "success": True,
            "line_count": self._line_count,
            "is_modified": self._is_modified,
        }

    async def _action_goto_line(self, params: dict[str, Any]) -> dict[str, Any]:
        """특정 줄로 이동"""
        line = params.get("line", 1)
        column = params.get("column", 1)

        # 범위 검증
        line = max(1, min(line, self._line_count))
        lines = self._get_lines()
        if line <= len(lines):
            max_col = len(lines[line - 1]) + 1
            column = max(1, min(column, max_col))

        self._cursor_line = line
        self._cursor_column = column

        # 해당 줄 콘텐츠도 반환
        line_content = lines[line - 1] if line <= len(lines) else ""

        return {
            "success": True,
            "cursor": {"line": self._cursor_line, "column": self._cursor_column},
            "line_content": line_content,
        }

    async def _action_find(self, params: dict[str, Any]) -> dict[str, Any]:
        """텍스트 검색"""
        query = params.get("query", "")
        if not query:
            return {"success": False, "error": "query is required"}

        case_sensitive = params.get("case_sensitive", False)
        use_regex = params.get("regex", False)

        matches = []
        lines = self._get_lines()

        if use_regex:
            try:
                flags = 0 if case_sensitive else re.IGNORECASE
                pattern = re.compile(query, flags)
            except re.error as e:
                return {"success": False, "error": f"Invalid regex: {e}"}

            for i, line in enumerate(lines):
                for match in pattern.finditer(line):
                    matches.append(
                        {
                            "line": i + 1,
                            "start_column": match.start() + 1,
                            "end_column": match.end() + 1,
                            "text": match.group(),
                        }
                    )
        else:
            search_query = query if case_sensitive else query.lower()

            for i, line in enumerate(lines):
                search_line = line if case_sensitive else line.lower()
                start = 0
                while True:
                    idx = search_line.find(search_query, start)
                    if idx == -1:
                        break
                    matches.append(
                        {
                            "line": i + 1,
                            "start_column": idx + 1,
                            "end_column": idx + len(query) + 1,
                            "text": line[idx : idx + len(query)],
                        }
                    )
                    start = idx + 1

        return {
            "success": True,
            "matches": matches,
            "count": len(matches),
        }

    async def _action_replace(self, params: dict[str, Any]) -> dict[str, Any]:
        """텍스트 치환"""
        if self._readonly:
            return {"success": False, "error": "File is read-only"}

        find_text = params.get("find", "")
        replace_text = params.get("replace", "")
        replace_all = params.get("all", False)

        if not find_text:
            return {"success": False, "error": "find text is required"}

        if replace_all:
            new_content = self._content.replace(find_text, replace_text)
            count = self._content.count(find_text)
        else:
            # 첫 번째만 치환
            new_content = self._content.replace(find_text, replace_text, 1)
            count = 1 if find_text in self._content else 0

        if count > 0:
            self._content = new_content
            self._line_count = new_content.count("\n") + 1
            self._is_modified = new_content != self._original_content

            self.update_state(
                is_modified=self._is_modified,
                line_count=self._line_count,
            )

        return {
            "success": True,
            "replacements": count,
            "is_modified": self._is_modified,
        }

    async def _action_get_selection(self) -> dict[str, Any]:
        """선택 영역 조회"""
        if not self._selection_start or not self._selection_end:
            return {"success": True, "selection": None, "text": ""}

        # 선택된 텍스트 추출
        lines = self._get_lines()
        start_line = self._selection_start["line"] - 1
        end_line = self._selection_end["line"] - 1
        start_col = self._selection_start["column"] - 1
        end_col = self._selection_end["column"] - 1

        if start_line == end_line:
            selected_text = lines[start_line][start_col:end_col]
        else:
            selected_lines = []
            selected_lines.append(lines[start_line][start_col:])
            for i in range(start_line + 1, end_line):
                selected_lines.append(lines[i])
            selected_lines.append(lines[end_line][:end_col])
            selected_text = "\n".join(selected_lines)

        return {
            "success": True,
            "selection": self._get_selection_dict(),
            "text": selected_text,
        }

    async def _action_set_selection(self, params: dict[str, Any]) -> dict[str, Any]:
        """선택 영역 설정"""
        self._selection_start = {
            "line": params.get("start_line", 1),
            "column": params.get("start_col", 1),
        }
        self._selection_end = {
            "line": params.get("end_line", 1),
            "column": params.get("end_col", 1),
        }

        return {
            "success": True,
            "selection": self._get_selection_dict(),
        }

    async def _action_get_line(self, params: dict[str, Any]) -> dict[str, Any]:
        """특정 줄 조회"""
        line_num = params.get("line", 1)
        lines = self._get_lines()

        if line_num < 1 or line_num > len(lines):
            return {"success": False, "error": f"Line {line_num} out of range"}

        return {
            "success": True,
            "line": line_num,
            "content": lines[line_num - 1],
            "length": len(lines[line_num - 1]),
        }

    async def _action_insert_text(self, params: dict[str, Any]) -> dict[str, Any]:
        """텍스트 삽입"""
        if self._readonly:
            return {"success": False, "error": "File is read-only"}

        text = params.get("text", "")
        line = params.get("line", self._cursor_line)
        column = params.get("column", self._cursor_column)

        lines = self._get_lines()

        if line < 1 or line > len(lines):
            return {"success": False, "error": f"Line {line} out of range"}

        # 삽입
        current_line = lines[line - 1]
        col_idx = min(column - 1, len(current_line))
        new_line = current_line[:col_idx] + text + current_line[col_idx:]
        lines[line - 1] = new_line

        self._content = "\n".join(lines)
        self._line_count = len(lines)
        self._is_modified = True

        # 커서 이동
        if "\n" in text:
            new_lines = text.split("\n")
            self._cursor_line = line + len(new_lines) - 1
            self._cursor_column = len(new_lines[-1]) + 1
        else:
            self._cursor_column = col_idx + len(text) + 1

        self.update_state(
            is_modified=True,
            line_count=self._line_count,
        )

        return {
            "success": True,
            "cursor": {"line": self._cursor_line, "column": self._cursor_column},
        }

    def get_state_snapshot(self) -> dict[str, Any]:
        """현재 상태 스냅샷"""
        snapshot = super().get_state_snapshot()
        snapshot["file_info"] = {
            "file_path": self._file_path,
            "language": self._language,
            "readonly": self._readonly,
            "encoding": self._encoding,
            "line_count": self._line_count,
            "file_size": self._file_size,
            "is_modified": self._is_modified,
            "cursor": {"line": self._cursor_line, "column": self._cursor_column},
            "selection": self._get_selection_dict(),
        }
        return snapshot

    # =========================================================================
    # Binding AI Integration (Optional Interface Domain; Layer outside core stack)
    # Reference: docs/BINDING_AI_ARCHITECTURE.md
    # =========================================================================

    def get_binding_context(self) -> dict[str, Any]:
        """
        Binding AI용 Context 생성.

        File Viewport는 다음 정보를 제공합니다:
        - 파일 경로, 언어
        - 현재 콘텐츠 (또는 일부)
        - 커서 위치, 선택 영역
        - 커서 주변 컨텍스트 (이어쓰기용)

        Returns:
            dict: BindingContext 생성에 필요한 데이터
        """
        context = super().get_binding_context()

        # 파일 정보
        context["state"]["file_path"] = self._file_path
        context["state"]["language"] = self._language
        context["state"]["line_count"] = self._line_count
        context["state"]["is_modified"] = self._is_modified
        context["state"]["readonly"] = self._readonly

        # 커서/선택 정보
        context["state"]["cursor"] = {
            "line": self._cursor_line,
            "column": self._cursor_column,
        }
        context["state"]["selection"] = self._get_selection_dict()

        # 선택된 텍스트가 있으면 포함
        if self._selection_start and self._selection_end:
            lines = self._get_lines()
            start_line = self._selection_start["line"] - 1
            end_line = self._selection_end["line"] - 1
            start_col = self._selection_start["column"] - 1
            end_col = self._selection_end["column"] - 1

            if start_line == end_line:
                selected_text = lines[start_line][start_col:end_col]
            else:
                selected_lines = []
                selected_lines.append(lines[start_line][start_col:])
                for i in range(start_line + 1, end_line):
                    if i < len(lines):
                        selected_lines.append(lines[i])
                if end_line < len(lines):
                    selected_lines.append(lines[end_line][:end_col])
                selected_text = "\n".join(selected_lines)

            context["state"]["selected_text"] = selected_text

        # 커서 주변 컨텍스트 (이어쓰기용 - 커서 앞 50줄, 뒤 10줄)
        lines = self._get_lines()
        cursor_line_idx = self._cursor_line - 1

        before_start = max(0, cursor_line_idx - 50)
        after_end = min(len(lines), cursor_line_idx + 10)

        context["state"]["context_before"] = "\n".join(lines[before_start:cursor_line_idx])
        context["state"]["context_after"] = "\n".join(lines[cursor_line_idx:after_end])
        context["state"]["current_line"] = lines[cursor_line_idx] if cursor_line_idx < len(lines) else ""

        # 포커스 요소: 에디터 자체
        context["focus_element"] = {
            "element_id": "file_editor",
            "element_type": "monaco-editor",
            "current_value": context["state"].get("current_line", ""),
            "placeholder": f"Line {self._cursor_line}, Col {self._cursor_column}",
            "attributes": {
                "language": self._language,
                "file_path": self._file_path,
            },
        }

        # 파일은 스크린샷 불필요
        context["screenshot_base64"] = None

        return context

    def apply_binding_output(self, payload: Any, payload_type: str = "text") -> bool:
        """
        Binding AI 결과를 File Editor에 적용.

        커서 위치에 텍스트를 삽입합니다.

        Args:
            payload: AI가 생성한 텍스트
            payload_type: 값 타입

        Returns:
            bool: 적용 성공 여부
        """
        if self._readonly:
            logger.warning("[FileBinding] Cannot apply output: file is read-only")
            return False

        try:
            if payload_type in ("text", "code"):
                # 커서 위치에 텍스트 삽입
                if isinstance(payload, str):
                    text = payload
                elif isinstance(payload, (bytes, bytearray, memoryview)):
                    text = bytes(payload).decode("utf-8", errors="replace")
                else:
                    logger.warning(
                        "[FileBinding] Unsupported payload type for text insertion: %s",
                        type(payload).__name__,
                    )
                    return False

                lines = self._get_lines()
                line_idx = self._cursor_line - 1
                col_idx = self._cursor_column - 1

                if line_idx >= len(lines):
                    line_idx = len(lines) - 1

                current_line = lines[line_idx] if line_idx < len(lines) else ""
                col_idx = min(col_idx, len(current_line))

                # 삽입
                new_line = current_line[:col_idx] + text + current_line[col_idx:]
                lines[line_idx] = new_line

                self._content = "\n".join(lines)
                self._line_count = len(lines)
                self._is_modified = True

                # 커서 이동
                if "\n" in text:
                    new_lines = text.split("\n")
                    self._cursor_line = line_idx + len(new_lines)
                    self._cursor_column = len(new_lines[-1]) + 1
                else:
                    self._cursor_column = col_idx + len(text) + 1

                self.update_state(
                    is_modified=True,
                    line_count=self._line_count,
                )

                logger.info(f"[FileBinding] Applied text payload: {len(text)} chars at line {line_idx + 1}")
                return True

            elif payload_type == "json":
                # JSON은 포맷팅하여 삽입
                import json

                text = json.dumps(payload, ensure_ascii=False, indent=2)
                return self.apply_binding_output(text, "text")

            else:
                logger.warning(f"Unsupported payload type for file editor: {payload_type}")
                return False

        except Exception as e:
            logger.error(f"Failed to apply binding output: {e}")
            return False

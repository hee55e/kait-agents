# 파일명: tools/handlers/ai_builder/workspace_manager/handler.py
"""
Workspace Manager Handler

AI가 워크스페이스 필터의 포커스 경로를 자율적으로 관리할 수 있게 하는 핸들러.
디렉토리 스캔, 포커스 경로 추가/제거/조회 기능 제공.

[Critical Fix] 아키텍처 정렬:
- ContextFilter 테이블이 아닌 ProcessorUnit.config["workspace_filter"]를 직접 조작
- WorkspaceFilter.apply()가 참조하는 것과 동일한 데이터 소스 사용

설계 원칙:
- AI가 "필요한 파일을 찾아서 컨텍스트에 추가"하는 자율성 확보
- UI와 동일한 인터페이스로 일관된 사용자 경험 제공

[v1.2.0] 기본 동작 개선:
- processor_id 생략 시 → 현재 실행 중인 프로세서 사용 (get_current_processor)
- get_workspace_info에 list_all 옵션 추가
"""

import fnmatch
import json
import logging
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy.orm.attributes import flag_modified

from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.tools.handlers.base import BaseHandler, HandlerContext
from kait_os_main.tools.handlers.common.coercion import coerce_bool, coerce_int
from kait_os_main.tools.tool_context import get_current_processor

logger = logging.getLogger(__name__)


class WorkspaceManagerHandler(BaseHandler):
    """
    워크스페이스 필터 관리 핸들러

    지원 액션:
    - scan_files: 디렉토리 스캔하여 파일 트리 반환
    - update_focus_paths: 포커스 경로 추가/제거/설정
    - get_workspace_info: 현재 워크스페이스 필터 정보 조회
    - set_root_path: 워크스페이스 루트 경로 설정

    [중요] 모든 설정 변경은 ProcessorUnit.config["workspace_filter"]에 직접 반영됨
    """

    PROVIDER_TYPES: set[str] = {"workspace_manager"}
    CATEGORY: str = "context"
    REQUIRED_EXTRAS: set[str] = set()

    # 보안: 스캔에서 제외할 패턴
    DEFAULT_FILE_EXTENSIONS = [
        ".py",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".md",
        ".txt",
        ".json",
    ]

    DEFAULT_EXCLUDE_PATTERNS = [
        "node_modules",
        "__pycache__",
        ".git",
        ".svn",
        ".hg",
        "dist",
        "build",
        ".venv",
        "venv",
        ".env",
        ".idea",
        ".vscode",
        ".vs",
        "*.pyc",
        "*.pyo",
        "*.egg-info",
        ".DS_Store",
        "Thumbs.db",
    ]

    # 보안: 최대 스캔 깊이 및 파일 수 제한
    MAX_SCAN_DEPTH = 10
    MAX_SCAN_FILES = 1000
    SUPPORTED_ACTIONS: set[str] = {
        "scan_files",
        "add_focus_paths",
        "remove_focus_paths",
        "update_focus_paths",
        "get_workspace_info",
        "set_root_path",
    }

    @classmethod
    def _normalize_action_name(cls, value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        candidate = value.strip()
        if not candidate:
            return None
        if candidate in cls.SUPPORTED_ACTIONS:
            return candidate
        if candidate.startswith("workspace_"):
            alias = candidate[len("workspace_") :]
            if alias in cls.SUPPORTED_ACTIONS:
                return alias
        return None

    def _resolve_action(self, args: dict[str, Any], manual: dict[str, Any]) -> str | None:
        manual_action = self._normalize_action_name((manual or {}).get("name"))
        requested_action = self._normalize_action_name((args or {}).get("action"))

        if manual_action and requested_action and manual_action != requested_action:
            logger.info(
                "[WorkspaceManager] action mismatch detected: manual=%s requested=%s -> manual 우선",
                manual_action,
                requested_action,
            )

        return manual_action or requested_action

    async def execute(
        self, provider: dict[str, Any], args: dict[str, Any], manual: dict[str, Any], context: HandlerContext
    ) -> str:
        """워크스페이스 관리 명령 실행"""
        action = self._resolve_action(args, manual)

        if not action:
            return json.dumps(
                {
                    "success": False,
                    "error": "action을 해석할 수 없습니다. 도구 이름(add_focus_paths 등)으로 자동 설정되며, 필요 시 action을 명시하세요.",
                },
                ensure_ascii=False,
            )

        try:
            if action == "scan_files":
                return await self._scan_files(args, context)
            elif action == "add_focus_paths":
                return await self._add_focus_paths(args, context)
            elif action == "remove_focus_paths":
                return await self._remove_focus_paths(args, context)
            elif action == "update_focus_paths":
                return await self._update_focus_paths(args, context)
            elif action == "get_workspace_info":
                return await self._get_workspace_info(args, context)
            elif action == "set_root_path":
                return await self._set_root_path(args, context)
            else:
                return json.dumps({"success": False, "error": f"알 수 없는 action: {action}"}, ensure_ascii=False)
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)

    async def _get_processor(
        self,
        processor_id_str: str | None,
        context: HandlerContext,
        allow_current: bool = True,
        *,
        require_db_model: bool = False,
    ):
        """
        ProcessorUnit 조회 헬퍼

        Args:
            processor_id_str: 프로세서 ID (None이면 현재 프로세서 사용)
            context: 핸들러 컨텍스트
            allow_current: processor_id 없을 때 현재 프로세서 사용 여부
            require_db_model: True면 DB에서 ORM 모델을 재조회하여 반환

        Returns:
            (processor, error_message) 튜플
        """
        from kait_os_main.crud.ai import get_processor_unit

        db = context.db
        current_processor = get_current_processor() if allow_current else None
        resolved_processor_id: UUID | None = None

        if processor_id_str:
            try:
                resolved_processor_id = UUID(processor_id_str)
            except ValueError:
                return None, f"유효하지 않은 processor_id: {processor_id_str}"
        elif current_processor is not None:
            resolved_processor_id = coerce_uuid(getattr(current_processor, "processor_id", None))
            if require_db_model and resolved_processor_id is None:
                return None, "현재 프로세서의 processor_id를 찾을 수 없습니다."
        elif allow_current:
            return None, "processor_id가 필요합니다. (현재 프로세서 컨텍스트를 찾을 수 없음)"
        else:
            return None, "processor_id가 필요합니다."

        if resolved_processor_id is not None and db is not None:
            processor = await get_processor_unit(db, resolved_processor_id)
            if not processor:
                return None, f"프로세서를 찾을 수 없습니다: {resolved_processor_id}"
            return processor, None

        if require_db_model:
            return None, "데이터베이스 연결이 필요합니다."

        # read-only 경로에서는 current processor snapshot을 fallback 허용
        if current_processor is not None:
            if resolved_processor_id is None:
                return current_processor, None
            current_id = coerce_uuid(getattr(current_processor, "processor_id", None))
            if current_id == resolved_processor_id:
                return current_processor, None

        if resolved_processor_id is not None:
            return None, "데이터베이스 연결이 필요합니다."
        return None, "processor_id가 필요합니다. (현재 프로세서 컨텍스트를 찾을 수 없음)"

    def _ensure_workspace_config(self, processor) -> dict[str, Any]:
        """
        ProcessorUnit.config["workspace_filter"]를 canonical 구조로 보장

        Returns:
            workspace_filter config dict (mutable reference)
        """
        if not isinstance(getattr(processor, "config", None), dict):
            processor.config = {}

        workspace_cfg = self._resolve_workspace_config(processor.config.get("workspace_filter"))
        processor.config["workspace_filter"] = workspace_cfg
        return workspace_cfg

    def _resolve_workspace_config(self, workspace_cfg: Any) -> dict[str, Any]:
        """workspace_filter canonical 키만 해석하여 실행 가능한 설정으로 변환."""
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

        max_file_size_value = scan_opts.get("max_file_size")
        if max_file_size_value in (None, ""):
            max_file_size_value = "500KB"

        return {
            "enabled": coerce_bool(cfg.get("enabled"), default=True),
            "root_path": root_path_value,
            "focus": self._normalize_string_list(cfg.get("focus"), default=[]),
            "display_options": {
                "show_directory_structure": coerce_bool(
                    display_opts.get("show_directory_structure"),
                    default=False,
                ),
                "directory_structure_max_lines": coerce_int(
                    display_opts.get("directory_structure_max_lines"),
                    default=100,
                    minimum=0,
                ),
                "show_active_files": coerce_bool(display_opts.get("show_active_files"), default=False),
            },
            "content_options": {
                "include_full_content": coerce_bool(content_opts.get("include_full_content"), default=True),
                "max_total_length": coerce_int(content_opts.get("max_total_length"), default=300000, minimum=0),
                "focus_file_summary_length": coerce_int(
                    content_opts.get("focus_file_summary_length"),
                    default=0,
                    minimum=0,
                ),
                "max_focus_file_chars": coerce_int(
                    content_opts.get("max_focus_file_chars"),
                    default=0,
                    minimum=0,
                ),
            },
            "scan_options": {
                "max_depth": coerce_int(scan_opts.get("max_depth"), default=3, minimum=1),
                "file_extensions": self._normalize_string_list(
                    scan_opts.get("file_extensions"),
                    default=self.DEFAULT_FILE_EXTENSIONS,
                ),
                "exclude_patterns": self._normalize_string_list(
                    scan_opts.get("exclude_patterns"),
                    default=self.DEFAULT_EXCLUDE_PATTERNS,
                ),
                "max_files": coerce_int(scan_opts.get("max_files"), default=100, minimum=1),
                "max_file_size": max_file_size_value,
            },
        }

    @staticmethod
    def _normalize_string_list(value: Any, *, default: list[str]) -> list[str]:
        if not isinstance(value, (list, tuple, set)):
            return [item for item in default if isinstance(item, str) and item]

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

    async def _safe_commit(self, db) -> bool:
        """
        변경사항을 부모 트랜잭션에 위임

        LLM 도구 호출 시 세션은 상위 컨텍스트(request handler)가 관리합니다.
        여기서는 커밋하지 않고 flag_modified만 호출하면 됩니다.
        변경사항은 요청 완료 시 자동으로 커밋됩니다.

        Note:
            - 같은 세션 내에서 메모리상의 변경은 즉시 보임
            - 실제 DB 커밋은 request lifecycle이 처리
            - 이전에 commit()을 시도했으나 트랜잭션 충돌 발생
        """
        # 커밋하지 않음 - 부모 트랜잭션이 처리
        # flag_modified()가 이미 호출되었으므로 변경사항은 추적됨
        logger.debug("[WorkspaceManager] Changes marked, will be committed by parent transaction")
        return True

    async def _scan_files(self, args: dict[str, Any], context: HandlerContext) -> str:
        """디렉토리 스캔하여 파일 트리 반환"""
        root_path = args.get("root_path")
        if not root_path:
            return json.dumps({"success": False, "error": "root_path가 필요합니다."}, ensure_ascii=False)

        root = Path(root_path)
        if not root.exists():
            return json.dumps({"success": False, "error": f"경로가 존재하지 않습니다: {root_path}"}, ensure_ascii=False)

        if not root.is_dir():
            return json.dumps({"success": False, "error": f"디렉토리가 아닙니다: {root_path}"}, ensure_ascii=False)

        pattern = args.get("pattern", "*")
        max_depth = min(args.get("max_depth", 3), self.MAX_SCAN_DEPTH)
        exclude_patterns = args.get("exclude_patterns", self.DEFAULT_EXCLUDE_PATTERNS)

        files: list[dict[str, Any]] = []
        directories: list[str] = []
        tree_lines: list[str] = [f"📁 {root.name}/"]

        file_count = 0

        def should_exclude(name: str) -> bool:
            for pat in exclude_patterns:
                if fnmatch.fnmatch(name, pat):
                    return True
            return False

        def scan_directory(current_path: Path, depth: int, prefix: str = ""):
            nonlocal file_count

            if depth > max_depth or file_count >= self.MAX_SCAN_FILES:
                return

            try:
                items = sorted(current_path.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
            except PermissionError:
                return

            visible_items = [item for item in items if not should_exclude(item.name)]

            for i, item in enumerate(visible_items):
                is_last = i == len(visible_items) - 1
                connector = "└── " if is_last else "├── "
                extension = "    " if is_last else "│   "

                rel_path = item.relative_to(root).as_posix()

                if item.is_dir():
                    directories.append(rel_path)
                    tree_lines.append(f"{prefix}{connector}📁 {item.name}/")
                    scan_directory(item, depth + 1, prefix + extension)
                else:
                    if fnmatch.fnmatch(item.name, pattern):
                        file_count += 1
                        if file_count > self.MAX_SCAN_FILES:
                            tree_lines.append(f"{prefix}... (파일 수 제한 초과)")
                            return

                        try:
                            size = item.stat().st_size
                        except OSError:
                            size = 0

                        files.append({"path": rel_path, "name": item.name, "size": size, "extension": item.suffix})
                        tree_lines.append(f"{prefix}{connector}📄 {item.name}")

        scan_directory(root, 0)

        return json.dumps(
            {
                "success": True,
                "root_path": str(root),
                "files": files,
                "directories": directories,
                "tree": "\n".join(tree_lines),
                "total_files": len(files),
                "total_directories": len(directories),
            },
            ensure_ascii=False,
            indent=2,
        )

    async def _add_focus_paths(self, args: dict[str, Any], context: HandlerContext) -> str:
        """
        포커스에 파일 추가 (단순화된 인터페이스)

        기존 update_focus_paths의 add 동작을 더 명확한 피드백과 함께 제공
        """
        processor_id_str = args.get("processor_id")
        paths = args.get("paths", [])

        processor, error = await self._get_processor(processor_id_str, context, require_db_model=True)
        if error:
            return json.dumps({"success": False, "error": error}, ensure_ascii=False)

        if not paths:
            return json.dumps({"success": False, "error": "paths가 필요합니다."}, ensure_ascii=False)

        # workspace_filter 설정 가져오기 (없으면 초기화)
        workspace_cfg = self._ensure_workspace_config(processor)
        current_focus = list(workspace_cfg.get("focus", []))

        # 추가/건너뛴 파일 추적
        added = []
        skipped = []

        for path in paths:
            if path not in current_focus:
                current_focus.append(path)
                added.append(path)
            else:
                skipped.append(path)

        # focus 업데이트
        workspace_cfg["focus"] = current_focus

        # SQLAlchemy에 JSONB 변경 알림
        flag_modified(processor, "config")

        # 안전한 커밋 (세션 충돌 방지)
        db = context.db
        await self._safe_commit(db)

        return json.dumps(
            {
                "success": True,
                "processor_id": str(processor.processor_id),
                "added": added,
                "skipped": skipped,
                "updated_focus": current_focus,
                "message": f"포커스에 {len(added)}개 파일 추가됨"
                + (f" ({len(skipped)}개는 이미 존재)" if skipped else ""),
            },
            ensure_ascii=False,
            indent=2,
        )

    async def _remove_focus_paths(self, args: dict[str, Any], context: HandlerContext) -> str:
        """
        포커스에서 파일 제거 (단순화된 인터페이스)

        기존 update_focus_paths의 remove 동작을 더 명확한 피드백과 함께 제공
        """
        processor_id_str = args.get("processor_id")
        paths = args.get("paths", [])

        processor, error = await self._get_processor(processor_id_str, context, require_db_model=True)
        if error:
            return json.dumps({"success": False, "error": error}, ensure_ascii=False)

        if not paths:
            return json.dumps({"success": False, "error": "paths가 필요합니다."}, ensure_ascii=False)

        # workspace_filter 설정 가져오기 (없으면 초기화)
        workspace_cfg = self._ensure_workspace_config(processor)
        current_focus = list(workspace_cfg.get("focus", []))

        # 제거된/찾지 못한 파일 추적
        removed = []
        not_found = []

        for path in paths:
            if path in current_focus:
                current_focus.remove(path)
                removed.append(path)
            else:
                not_found.append(path)

        # focus 업데이트
        workspace_cfg["focus"] = current_focus

        # SQLAlchemy에 JSONB 변경 알림
        flag_modified(processor, "config")

        # 안전한 커밋 (세션 충돌 방지)
        db = context.db
        await self._safe_commit(db)

        return json.dumps(
            {
                "success": True,
                "processor_id": str(processor.processor_id),
                "removed": removed,
                "not_found": not_found,
                "updated_focus": current_focus,
                "message": f"포커스에서 {len(removed)}개 파일 제거됨"
                + (f" ({len(not_found)}개는 존재하지 않음)" if not_found else ""),
            },
            ensure_ascii=False,
            indent=2,
        )

    async def _update_focus_paths(self, args: dict[str, Any], context: HandlerContext) -> str:
        """
        포커스 경로 추가/제거/설정

        [Critical] ProcessorUnit.config["workspace_filter"]["focus"]를 직접 수정
        """
        processor_id_str = args.get("processor_id")
        operation = args.get("operation", "add")
        paths = args.get("paths", [])

        processor, error = await self._get_processor(processor_id_str, context, require_db_model=True)
        if error:
            return json.dumps({"success": False, "error": error}, ensure_ascii=False)

        if not paths and operation != "set":
            return json.dumps({"success": False, "error": "paths가 필요합니다."}, ensure_ascii=False)

        # workspace_filter 설정 가져오기 (없으면 초기화)
        workspace_cfg = self._ensure_workspace_config(processor)
        current_focus = list(workspace_cfg.get("focus", []))

        # operation에 따라 focus 수정
        if operation == "add":
            for path in paths:
                if path not in current_focus:
                    current_focus.append(path)
        elif operation == "remove":
            current_focus = [p for p in current_focus if p not in paths]
        elif operation == "set":
            current_focus = list(paths)
        else:
            return json.dumps(
                {
                    "success": False,
                    "error": f"알 수 없는 operation: {operation}. 'add', 'remove', 'set' 중 하나를 사용하세요.",
                },
                ensure_ascii=False,
            )

        # focus 업데이트
        workspace_cfg["focus"] = current_focus

        # SQLAlchemy에 JSONB 변경 알림
        flag_modified(processor, "config")

        # 안전한 커밋 (세션 충돌 방지)
        db = context.db
        await self._safe_commit(db)

        return json.dumps(
            {
                "success": True,
                "processor_id": str(processor.processor_id),
                "operation": operation,
                "updated_focus": current_focus,
                "message": f"포커스 경로가 성공적으로 업데이트되었습니다. ({operation}: {len(paths)}개)",
            },
            ensure_ascii=False,
            indent=2,
        )

    async def _get_workspace_info(self, args: dict[str, Any], context: HandlerContext) -> str:
        """
        현재 워크스페이스 필터 정보 조회

        [Critical] ProcessorUnit.config["workspace_filter"]에서 직접 읽기

        동작:
        - processor_id 지정 → 해당 프로세서 정보 반환
        - processor_id 없음 + list_all=false (기본) → 현재 프로세서 정보 반환
        - processor_id 없음 + list_all=true → 모든 워크스페이스 프로세서 목록 반환
        """
        processor_id_str = args.get("processor_id")
        list_all = args.get("list_all", False)

        # list_all=true인 경우: 사용자의 모든 프로세서 조회
        if list_all and not processor_id_str:
            from kait_os_main.crud.ai import list_processor_units

            db = context.db
            if not db:
                return json.dumps({"success": False, "error": "데이터베이스 연결이 필요합니다."}, ensure_ascii=False)

            user_id = UUID(context.user_id) if context.user_id else None
            if not user_id:
                return json.dumps({"success": False, "error": "사용자 ID가 필요합니다."}, ensure_ascii=False)

            processors = await list_processor_units(db, user_id)

            # workspace_filter가 설정된 프로세서만 필터링
            workspace_processors = []
            for p in processors:
                config = getattr(p, "config", {}) or {}
                workspace_cfg = self._resolve_workspace_config(config.get("workspace_filter"))

                # workspace_filter 설정이 있고 root_path가 있는 경우만
                if workspace_cfg and workspace_cfg.get("root_path"):
                    workspace_processors.append(
                        {
                            "processor_id": str(p.processor_id),
                            "processor_name": p.name,
                            "root_path": workspace_cfg.get("root_path", ""),
                            "focus_count": len(workspace_cfg.get("focus", [])),
                            "enabled": workspace_cfg.get("enabled", True),
                        }
                    )

            return json.dumps(
                {"success": True, "processors": workspace_processors, "total": len(workspace_processors)},
                ensure_ascii=False,
                indent=2,
            )

        # 단일 프로세서 조회 (processor_id 있거나 현재 프로세서)
        processor, error = await self._get_processor(processor_id_str, context)
        if error:
            return json.dumps({"success": False, "error": error}, ensure_ascii=False)

        config = getattr(processor, "config", {}) or {}
        workspace_cfg = self._resolve_workspace_config(config.get("workspace_filter"))

        return json.dumps(
            {
                "success": True,
                "processor_id": str(processor.processor_id),
                "processor_name": processor.name,
                "is_current": not processor_id_str,  # 현재 프로세서 여부
                "workspace_filter": {
                    "enabled": workspace_cfg.get("enabled", True),
                    "root_path": workspace_cfg.get("root_path", ""),
                    "focus": workspace_cfg.get("focus", []),
                    "focus_count": len(workspace_cfg.get("focus", [])),
                    "display_options": workspace_cfg.get("display_options", {}),
                    "content_options": workspace_cfg.get("content_options", {}),
                    "scan_options": workspace_cfg.get("scan_options", {}),
                },
            },
            ensure_ascii=False,
            indent=2,
        )

    async def _set_root_path(self, args: dict[str, Any], context: HandlerContext) -> str:
        """
        워크스페이스 루트 경로 설정

        [Critical] ProcessorUnit.config["workspace_filter"]["root_path"]를 직접 수정
        """
        processor_id_str = args.get("processor_id")
        root_path = args.get("root_path")

        processor, error = await self._get_processor(processor_id_str, context, require_db_model=True)
        if error:
            return json.dumps({"success": False, "error": error}, ensure_ascii=False)

        if not root_path:
            return json.dumps({"success": False, "error": "root_path가 필요합니다."}, ensure_ascii=False)

        # 경로 유효성 검사
        root = Path(root_path)
        if not root.exists():
            return json.dumps({"success": False, "error": f"경로가 존재하지 않습니다: {root_path}"}, ensure_ascii=False)

        if not root.is_dir():
            return json.dumps({"success": False, "error": f"디렉토리가 아닙니다: {root_path}"}, ensure_ascii=False)

        # workspace_filter 설정 가져오기 (없으면 초기화)
        workspace_cfg = self._ensure_workspace_config(processor)

        # root_path 업데이트
        workspace_cfg["root_path"] = str(root.resolve())

        # SQLAlchemy에 JSONB 변경 알림
        flag_modified(processor, "config")

        # 안전한 커밋 (세션 충돌 방지)
        db = context.db
        await self._safe_commit(db)

        return json.dumps(
            {
                "success": True,
                "processor_id": str(processor.processor_id),
                "root_path": str(root.resolve()),
                "message": f"루트 경로가 '{root.resolve()}'로 설정되었습니다.",
            },
            ensure_ascii=False,
            indent=2,
        )

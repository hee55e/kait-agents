"""
Filesystem Handler Package

파일시스템 작업을 위한 UTCP 도구 핸들러 패키지.
사용자별 권한 기반으로 파일/디렉토리 접근을 제어합니다.

Operation groups:
    - reading: 파일 읽기 작업 (10 functions)
    - writing: 파일 쓰기 작업 (4 functions)
    - management: 파일 관리 작업 (4 functions)
    - search: 검색/패턴매칭 작업 (4 functions)
    - unified action surfaces: orchestrator-friendly wrappers (2 functions)
    - linting: 파일 문법 검증/자동 수정
    - repomap: 코드 구조 맵 생성
"""

# Reading operations (10)
# Management operations (4)
from .management.copy import copy_file
from .management.delete import delete_file
from .management.export_attachment import export_attachment_to_workspace
from .management.move import move_file
from .discovery import discovery
from .file_ops import file_ops
from .linting import validate_and_fix
from .refactor import bulk_edit_files
from .reading.code import view_code_item, view_file_outline
from .reading.directory import (
    directory_tree,
    get_file_info,
    list_allowed_directories,
    list_directory,
)
from .reading.file_batch import read_media_file, read_multiple_files
from .reading.file_read import read_file

# Search operations (4)
from .search.public import glob_files, grep, search_files
from .repomap import generate_repomap_tool
from .snapshot import workspace_snapshot
from .transactions.patch import patch_tx

# Writing operations (4)
from .writing.batch_edit import batch_edit_files
from .writing.directory import create_directory
from .writing.edit import edit_file
from .writing.write import write_file

__all__ = [
    # Reading (10)
    "list_directory",
    "list_allowed_directories",
    "read_file",
    "read_multiple_files",
    "read_media_file",
    "get_file_info",
    "directory_tree",
    "view_file_outline",
    "view_code_item",
    # Writing (4)
    "write_file",
    "edit_file",
    "batch_edit_files",
    "create_directory",
    # Management (4)
    "move_file",
    "copy_file",
    "delete_file",
    "export_attachment_to_workspace",
    "discovery",
    "file_ops",
    # Search (4)
    "search_files",
    "grep",
    "glob_files",
    # Analysis/Lint
    "validate_and_fix",
    "generate_repomap_tool",
    "patch_tx",
    "bulk_edit_files",
    "workspace_snapshot",
]

from __future__ import annotations

import re
from typing import Any

from kait_os_main.core.filesystem.exclude_policy import (
    DEFAULT_BROAD_DISCOVERY_EXCLUDED_DIRS,
    DEFAULT_BROAD_DISCOVERY_EXCLUDED_GLOBS,
)

PATH_TOKEN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"([A-Za-z]:[\\/][^\s\"'<>|]+)"),
    re.compile(r"(?<![A-Za-z0-9])(\/[^\s\"'<>|]+)"),
    re.compile(r"(?<![A-Za-z0-9])((?!https?:\/\/)[\w.\-~]+(?:[\\/][\w.\-~]+)+)"),
)
RG_LINE_PATTERN = re.compile(r"^(.+?):(\d+):(.*)$")

DEFAULT_EXCLUDED_DIRS: tuple[str, ...] = DEFAULT_BROAD_DISCOVERY_EXCLUDED_DIRS
DEFAULT_CONTEXT_DOTFILE_PREFIXES: tuple[str, ...] = (
    ".env",
)
DEFAULT_CONTEXT_DOTFILE_ALLOWLIST: tuple[str, ...] = (
    ".gitignore",
    ".dockerignore",
    ".editorconfig",
    ".npmrc",
    ".nvmrc",
    ".python-version",
    ".tool-versions",
)
DEFAULT_EXCLUDED_FILE_NAMES: tuple[str, ...] = (
    ".ds_store",
    "thumbs.db",
)
DEFAULT_EXCLUDED_FILE_SUFFIXES: tuple[str, ...] = (
    ".pyc",
    ".pyo",
    ".log",
    ".tmp",
    ".temp",
    ".swp",
    ".swo",
)
QUERY_SEARCH_EXCLUDED_GLOBS: tuple[str, ...] = DEFAULT_BROAD_DISCOVERY_EXCLUDED_GLOBS

WRITE_ACTIONS = {"overwrite", "copy", "mkdir", "delete", "rmtree"}
GIT_AB_PATTERN = re.compile(r"\+(\d+)\s+-(\d+)")
GIT_QUERY_KEYWORDS = (
    "git",
    "branch",
    "commit",
    "merge",
    "rebase",
    "cherry-pick",
    "stash",
    "checkout",
    "pull",
    "push",
    "tag",
    "diff",
    "reset",
    "amend",
)
SEARCH_STOPWORDS = {
    "the",
    "and",
    "for",
    "with",
    "from",
    "that",
    "this",
    "what",
    "when",
    "where",
    "which",
    "please",
    "show",
    "find",
    "search",
    "look",
    "into",
    "about",
    "then",
    "than",
    "is",
    "are",
    "to",
    "in",
    "of",
    "on",
    "a",
    "an",
    "가",
    "을",
    "를",
    "이",
    "에서",
    "으로",
    "하는",
    "해주세요",
    "해줘",
    "해",
    "좀",
    "관련",
    "부분",
    "내용",
    "기준",
    "확인",
}
SEARCH_INTENT_KEYWORDS = (
    "search",
    "grep",
    "find",
    "where",
    "which",
    "lookup",
    "찾아",
    "검색",
    "어디",
    "정의",
    "사용처",
    "참조",
    "포함",
)

RECENT_FILES_CACHE: dict[tuple[Any, ...], tuple[float, list[dict[str, Any]]]] = {}
GIT_CONTEXT_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
QUERY_SEARCH_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
TOOL_META_CACHE: dict[str, tuple[float, tuple[str, str]]] = {}

FS_ACTION_BY_TOOL: dict[str, str] = {
    "create_directory": "overwrite",
    "copy_file": "overwrite",
    "discovery": "read",
    "move_file": "overwrite",
    "write_file": "overwrite",
    "edit_file": "overwrite",
    "file_ops": "overwrite",
    "delete_file": "delete",
}
FS_TOOL_KEYWORDS: tuple[str, ...] = (
    "filesystem",
    "file",
    "directory",
    "dir",
    "path",
    "tree",
    "search",
    "grep",
    "glob",
    "repo",
)

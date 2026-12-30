#!/usr/bin/env python3
"""
KAIT DOCS Hub Contract Validator

검증 항목:
1) 루트/도메인 README 허브 존재
2) README.md가 디렉토리로 남아 있지 않음
3) stale 경로 및 active code reference 검증
4) active 문서 + root AGENTS의 local Markdown 링크/fragment와 깨진 표 검증 (offline)
"""

from __future__ import annotations

import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.token import Token

_DISALLOWED_PATTERNS = (
    "kait_os_main/kait_studio/",
    "docs/KAIT_ARCHITECTURE",
    "docs/architecture/2026/",
    "docs/SECURITY_AND_CONFIGURATION.md",
    "docs/HANDLER_REGISTRY_ARCHITECTURE.md",
)
_CODE_PATH_PREFIXES = (
    "kait_os_main/",
    "kait_studio/",
    "kait_core/",
    "kait_core_desktop/",
)

_GENERATED_CODE_PATH_PREFIXES = (
    "kait_os_main/venv",
    "kait_studio/node_modules",
    "kait_studio/dist",
    "kait_studio/twa/app",
)
_GLOB_CHARS = set("*?[]{")
_PLACEHOLDER_PATTERN = re.compile(r"<[^>]+>")
_ACTIVE_DOC_EXCLUDE_PARTS = (
    "_archive",
    "지시사항 모음/결과",
    "99. 운영일지/",
)
# Vendored third-party source snapshots are byte-pinned copies of upstream
# repositories (INVENTORY.json per-file sha256). Their relative links and table
# markup are upstream artifacts, not local repository navigation.
_VENDORED_SOURCE_SNAPSHOT_MARKERS = (
    "KAIT DOCS/VIDEO/",
    "/sources/",
)


def _is_active_doc(rel_path: str) -> bool:
    if any(part in rel_path for part in _ACTIVE_DOC_EXCLUDE_PARTS):
        return False
    return not all(marker in rel_path for marker in _VENDORED_SOURCE_SNAPSHOT_MARKERS)


def _should_verify_code_references(rel_path: str, source: str) -> bool:
    """Return whether inline code refs in this doc mean current files.

    The hub gate must keep active owner/current-state docs honest without
    treating non-owner implementation specs, draft specs, or operation receipts
    as current-code authorities. Those docs may contain future targets,
    examples, historical snippets, or receipt evidence.
    """
    if not _is_active_doc(rel_path):
        return False

    header = "\n".join(source.splitlines()[:50]).casefold()
    if "문서 타입:" in header and "implementation" in header and "non-owner" in header:
        return False
    if "status: initial draft" in header or "상태: draft" in header:
        return False
    return True


def _strip_source_location_suffix(value: str) -> str:
    return re.sub(r":\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*(?::.*)?$", "", value)


def _is_generated_code_reference(value: str) -> bool:
    normalized = value.replace("\\", "/").rstrip("/")
    return any(normalized == prefix or normalized.startswith(f"{prefix}/") for prefix in _GENERATED_CODE_PATH_PREFIXES)


def _code_reference_exists(repo_root: Path, raw_value: str) -> bool:
    value = _strip_source_location_suffix(raw_value.split("::", 1)[0].strip())
    if not value:
        return True
    if _PLACEHOLDER_PATTERN.search(value):
        return True

    normalized = value.replace("\\", "/")
    if _is_generated_code_reference(normalized):
        return True
    if any(char in normalized for char in _GLOB_CHARS):
        return any(repo_root.glob(normalized))

    return repo_root.joinpath(*normalized.split("/")).exists()


def _iter_missing_code_references(repo_root: Path, docs_root: Path) -> list[str]:
    missing: list[str] = []
    for md in docs_root.rglob("*.md"):
        if not md.is_file():
            continue
        rel_path = md.relative_to(repo_root).as_posix()
        if not _is_active_doc(rel_path):
            continue
        source = md.read_text(encoding="utf-8")
        if not _should_verify_code_references(rel_path, source):
            continue
        for raw_value in re.findall(r"`([^`]+)`", source):
            if not raw_value.startswith(_CODE_PATH_PREFIXES):
                continue
            if not _code_reference_exists(repo_root, raw_value):
                missing.append(f"{rel_path}::{raw_value}")
    return missing


class _ExplicitAnchors(HTMLParser):
    """Collect rendered HTML IDs, not tags inside Markdown code examples."""

    def __init__(self) -> None:
        super().__init__()
        self.anchors: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for key, value in attrs:
            if value and (key == "id" or (tag == "a" and key == "name")):
                self.anchors.add(value)


def _document_fragments(tokens: list[Token]) -> set[str]:
    explicit = _ExplicitAnchors()
    headings: set[str] = set()
    for index, token in enumerate(tokens):
        for item in (token, *(token.children or [])):
            if item.type in {"html_block", "html_inline"}:
                explicit.feed(item.content)
        if token.type != "heading_open" or index + 1 >= len(tokens):
            continue
        inline = tokens[index + 1]
        text = "".join(
            child.content for child in inline.children or [] if child.type in {"text", "code_inline", "image"}
        )
        base = re.sub(r"[^\w\- ]", "", text.lower()).replace(" ", "-")
        slug, suffix = base, 0
        while slug in headings:
            suffix += 1
            slug = f"{base}-{suffix}"
        headings.add(slug)
    return headings | explicit.anchors


def _table_errors(tokens: list[Token], source: str) -> list[tuple[int, str]]:
    lines = source.splitlines()
    errors: list[tuple[int, str]] = []
    table_lines: set[int] = set()
    row_levels: dict[int, int] = {}
    for position, token in enumerate(tokens):
        if token.type in {"blockquote_open", "blockquote_close", "list_item_open", "list_item_close"}:
            # Equal nesting depth does not make sibling containers one table.
            row_levels.clear()
        if token.type == "table_open" and token.map:
            table_lines.update(range(*token.map))
            row_levels.update((line, token.level) for line in range(*token.map))
        if token.type == "paragraph_open" and token.map:
            start = token.map[0]
            previous = start - 1
            # Parser content strips quote/list prefixes; require a real same-level
            # table (or its already detached continuation), not arbitrary pipe prose.
            while previous >= 0 and not lines[previous].strip(" \t>"):
                previous -= 1
            inline = tokens[position + 1]
            if inline.content.startswith("|") and row_levels.get(previous) == token.level:
                errors.append((start + 1, "Detached Markdown table row"))
                row_levels.update((line, token.level) for line in range(*token.map))
    inline_parser = MarkdownIt("commonmark")
    for index in sorted(table_lines):
        # Parse the unsplit row so multi-backtick spans and literal backticks
        # obey Markdown rules; GFM still splits pipes inside these code spans.
        for span in inline_parser.parseInline(lines[index])[0].children or []:
            if span.type == "code_inline" and re.search(r"(?<!\\)\|", span.content):
                errors.append((index + 1, "Unescaped pipe in Markdown table code span"))
                break
    return errors


def validate_document_navigation(repo_root: Path, docs_root: Path) -> list[str]:
    """Offline rendered-link/table checks; never fetch URLs or scan generated trees.

    Markdown code examples are excluded by the parser. Absolute/URI links are
    external delivery surfaces, not repository-relative navigation. Sources in
    historical excluded folders remain outside the active-doc contract.
    """
    parser = MarkdownIt("commonmark").enable("table")
    sources = sorted(
        path
        for path in docs_root.rglob("*.md")
        if path.is_file() and _is_active_doc(path.relative_to(repo_root).as_posix())
    )
    agents = repo_root / "AGENTS.md"
    if agents.is_file():
        sources.append(agents)
    parsed: dict[Path, list[Token]] = {}
    errors: list[str] = []
    for path in sources:
        relative = path.relative_to(repo_root).as_posix()
        source = path.read_text(encoding="utf-8-sig")
        resolved = path.resolve()
        if resolved not in parsed:
            parsed[resolved] = parser.parse(source)
        tokens = parsed[resolved]
        errors.extend(f"{relative}:{line}: {error}" for line, error in _table_errors(tokens, source))
        for token in tokens:
            for child in token.children or []:
                attribute = "href" if child.type == "link_open" else "src" if child.type == "image" else None
                if attribute is None:
                    continue
                href = child.attrGet(attribute) or ""
                try:
                    url = urlsplit(href)
                except ValueError:
                    errors.append(f"{relative}: Invalid Markdown link: {href}")
                    continue
                if url.scheme or url.netloc or url.path.startswith("/") or url.fragment.startswith("kait-reveal:"):
                    continue
                target = (path.parent / unquote(url.path)).resolve() if url.path else path.resolve()
                if not target.is_relative_to(repo_root.resolve()):
                    errors.append(f"{relative}: Local link outside repository: {href}")
                    continue
                if not target.exists():
                    errors.append(f"{relative}: Broken Markdown link: {href}")
                    continue
                if url.fragment and target.is_file() and target.suffix.lower() == ".md":
                    if target not in parsed:
                        parsed[target] = parser.parse(target.read_text(encoding="utf-8-sig"))
                    if unquote(url.fragment) not in _document_fragments(parsed[target]):
                        errors.append(f"{relative}: Broken Markdown fragment: {href}")
    return errors


def main() -> int:
    repo_root = Path(__file__).resolve().parents[2]
    docs_root = repo_root / "KAIT DOCS"
    required_hubs = (
        docs_root / "README.md",
        docs_root / "1. 시작하기" / "README.md",
        docs_root / "2. DASHBOARD" / "README.md",
        docs_root / "2. DASHBOARD" / "Primary AI" / "README.md",
        docs_root / "2.1. KAIT_STUDIO" / "README.md",
        docs_root / "2.1. KAIT_STUDIO" / "IDE" / "README.md",
        docs_root / "2.1. KAIT_STUDIO" / "2. 컨텍스트 필터" / "README.md",
        docs_root / "3. 다이렉트" / "README.md",
        docs_root / "4. 핸들러" / "README.md",
        docs_root / "라이브러리" / "README.md",
        docs_root / "외부 연동 API" / "README.md",
        docs_root / "지시사항 모음" / "README.md",
        docs_root / "_archive" / "README.md",
    )

    errors: list[str] = []

    for hub in required_hubs:
        if not hub.exists():
            errors.append(f"Missing hub README: {hub.relative_to(repo_root)}")
        elif not hub.is_file():
            errors.append(f"Hub path is not a file: {hub.relative_to(repo_root)}")

    bad_readme_dirs = sorted(
        p.relative_to(repo_root) for p in docs_root.rglob("*") if p.is_dir() and p.name == "README.md"
    )
    if bad_readme_dirs:
        errors.extend(f"README directory is forbidden: {path}" for path in bad_readme_dirs)

    for md in docs_root.rglob("*.md"):
        if not md.is_file():
            continue
        source = md.read_text(encoding="utf-8")
        for pattern in _DISALLOWED_PATTERNS:
            if pattern in source:
                errors.append(f"Stale path pattern '{pattern}' found in {md.relative_to(repo_root)}")

    errors.extend(
        f"Broken active code reference: {reference}"
        for reference in _iter_missing_code_references(repo_root, docs_root)
    )

    errors.extend(validate_document_navigation(repo_root, docs_root))

    if errors:
        print("KAIT DOCS hub contract: FAILED")
        for error in errors:
            print(f"- {error}")
        return 1

    print("KAIT DOCS hub contract: OK")
    print(f"- Required hubs: {len(required_hubs)}")
    print(f"- Disallowed patterns blocked: {len(_DISALLOWED_PATTERNS)}")
    print("- Active code references verified")
    print("- Local Markdown links/fragments and tables verified (including root AGENTS)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

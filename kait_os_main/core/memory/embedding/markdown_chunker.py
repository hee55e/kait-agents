"""
Markdown Chunker - 마크다운을 의미 단위 블록으로 분할

베스트 프랙티스 적용:
1. Anthropic Contextual Retrieval: 각 청크에 문맥 주입
2. 마크다운 구조 인식: 헤더 기반 분할
3. 위키링크/태그 추출: 그래프 관계 활용

참고:
- https://www.anthropic.com/news/contextual-retrieval
- https://www.firecrawl.dev/blog/best-chunking-strategies-rag-2025
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

# 위키링크와 태그 패턴
_WIKILINK_PATTERN = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]")
_TAG_PATTERN = re.compile(r"(?<!\w)#([a-zA-Z가-힣][a-zA-Z0-9가-힣_-]*)(?!\w)")

# 마크다운 헤더 패턴 (정규식 기반 폴백)
_HEADER_PATTERN = re.compile(r"^(#{1,6})\s+(.+)$", re.MULTILINE)


@dataclass(frozen=True)
class ChunkOptions:
    """청킹 옵션"""

    max_header_depth: int = 3  # 컨텍스트에 포함할 최대 헤더 깊이
    include_root_header: bool = True  # 루트 헤더 포함 여부
    include_code_blocks: bool = True  # 코드 블록 청킹 여부
    min_chunk_size: int = 50  # 최소 청크 크기 (문자)
    max_chunk_size: int = 1500  # 최대 청크 크기 (문자)
    overlap_size: int = 100  # 오버랩 크기 (큰 청크 분할 시)


@dataclass
class EmbeddingBlock:
    """임베딩용 블록"""

    anchor_id: str  # 고유 ID (hash)
    text_for_embedding: str  # 임베딩용 텍스트 (컨텍스트 주입됨)
    raw_text: str  # 원본 텍스트
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "anchor_id": self.anchor_id,
            "text_for_embedding": self.text_for_embedding,
            "raw_text": self.raw_text,
            "metadata": self.metadata,
        }


def chunk_markdown(
    markdown_text: str,
    *,
    document_name: str,
    options: ChunkOptions | None = None,
) -> list[EmbeddingBlock]:
    """
    마크다운 텍스트를 임베딩용 블록으로 분할

    Anthropic Contextual Retrieval 스타일:
    - 각 블록에 헤더 경로(문맥) 주입
    - 예: "문서:메타인지 > 섹션:핵심원칙 > 내용: 실제 텍스트"

    Args:
        markdown_text: 마크다운 텍스트
        document_name: 문서 이름 (루트 컨텍스트)
        options: 청킹 옵션

    Returns:
        EmbeddingBlock 리스트
    """
    options = options or ChunkOptions()

    if not markdown_text or not markdown_text.strip():
        return []

    # markdown-it 사용 시도, 실패하면 정규식 폴백
    try:
        from markdown_it import MarkdownIt

        return _chunk_with_markdown_it(markdown_text, document_name, options)
    except ImportError:
        logger.debug("markdown-it not available, using regex fallback")
        return _chunk_with_regex(markdown_text, document_name, options)


def _chunk_with_markdown_it(
    markdown_text: str,
    document_name: str,
    options: ChunkOptions,
) -> list[EmbeddingBlock]:
    """markdown-it 라이브러리를 사용한 정교한 파싱"""
    from markdown_it import MarkdownIt

    md = MarkdownIt("commonmark")
    tokens = md.parse(markdown_text)

    header_stack: list[tuple[int, str]] = []
    local_counters: dict[tuple[str, ...], int] = {}
    blocks: list[EmbeddingBlock] = []

    i = 0
    while i < len(tokens):
        token = tokens[i]

        # 헤더 처리
        if token.type == "heading_open":
            level = _parse_heading_level_token(token)
            title = ""
            if i + 1 < len(tokens) and tokens[i + 1].type == "inline":
                title = _inline_to_text(tokens[i + 1]).strip()

            # 헤더 스택 관리 (같거나 높은 레벨이면 pop)
            while header_stack and header_stack[-1][0] >= level:
                header_stack.pop()
            header_stack.append((level, title))
            i += 1
            continue

        # 단락 처리
        if token.type == "paragraph_open":
            raw_text = _next_inline_text(tokens, i)
            if raw_text and len(raw_text) >= options.min_chunk_size:
                _append_block(
                    blocks,
                    local_counters=local_counters,
                    document_name=document_name,
                    header_stack=header_stack,
                    raw_text=raw_text,
                    block_type="paragraph",
                    options=options,
                )
            i += 1
            continue

        # 코드 블록 처리
        if token.type == "fence" and options.include_code_blocks:
            raw_text = (token.content or "").rstrip("\n")
            if raw_text.strip() and len(raw_text) >= options.min_chunk_size:
                _append_block(
                    blocks,
                    local_counters=local_counters,
                    document_name=document_name,
                    header_stack=header_stack,
                    raw_text=raw_text,
                    block_type="code",
                    options=options,
                )
            i += 1
            continue

        # 리스트 아이템 처리
        if token.type == "list_item_open":
            # 리스트 아이템 내용 추출
            list_content = []
            j = i + 1
            while j < len(tokens) and tokens[j].type != "list_item_close":
                if tokens[j].type == "inline":
                    list_content.append(_inline_to_text(tokens[j]).strip())
                j += 1

            if list_content:
                raw_text = "\n".join(list_content)
                if len(raw_text) >= options.min_chunk_size:
                    _append_block(
                        blocks,
                        local_counters=local_counters,
                        document_name=document_name,
                        header_stack=header_stack,
                        raw_text=raw_text,
                        block_type="list",
                        options=options,
                    )
            i = j + 1
            continue

        i += 1

    # 블록이 없으면 전체를 하나의 블록으로
    if not blocks and markdown_text.strip():
        blocks.append(_create_single_block(markdown_text, document_name, options))

    return blocks


def _chunk_with_regex(
    markdown_text: str,
    document_name: str,
    options: ChunkOptions,
) -> list[EmbeddingBlock]:
    """정규식 기반 폴백 청킹"""
    blocks: list[EmbeddingBlock] = []
    local_counters: dict[tuple[str, ...], int] = {}
    header_stack: list[tuple[int, str]] = []

    lines = markdown_text.split("\n")
    current_content: list[str] = []

    for line in lines:
        # 헤더 감지
        header_match = _HEADER_PATTERN.match(line)
        if header_match:
            # 이전 콘텐츠 저장
            if current_content:
                raw_text = "\n".join(current_content).strip()
                if raw_text and len(raw_text) >= options.min_chunk_size:
                    _append_block(
                        blocks,
                        local_counters=local_counters,
                        document_name=document_name,
                        header_stack=header_stack,
                        raw_text=raw_text,
                        block_type="paragraph",
                        options=options,
                    )
                current_content = []

            # 헤더 스택 업데이트
            level = len(header_match.group(1))
            title = header_match.group(2).strip()

            while header_stack and header_stack[-1][0] >= level:
                header_stack.pop()
            header_stack.append((level, title))
        else:
            current_content.append(line)

    # 마지막 콘텐츠 저장
    if current_content:
        raw_text = "\n".join(current_content).strip()
        if raw_text and len(raw_text) >= options.min_chunk_size:
            _append_block(
                blocks,
                local_counters=local_counters,
                document_name=document_name,
                header_stack=header_stack,
                raw_text=raw_text,
                block_type="paragraph",
                options=options,
            )

    # 블록이 없으면 전체를 하나의 블록으로
    if not blocks and markdown_text.strip():
        blocks.append(_create_single_block(markdown_text, document_name, options))

    return blocks


def _create_single_block(
    markdown_text: str,
    document_name: str,
    options: ChunkOptions,
) -> EmbeddingBlock:
    """단일 블록 생성 (폴백)"""
    raw_text = markdown_text.strip()
    text_for_embedding = inject_context(raw_text, document_name, [])
    anchor_id = compute_anchor_id(document_name, [], 0)

    return EmbeddingBlock(
        anchor_id=anchor_id,
        text_for_embedding=text_for_embedding,
        raw_text=raw_text,
        metadata={
            "document_name": document_name,
            "header_path": [],
            "depth": 0,
            "block_index": 0,
            "block_type": "full",
            "tags": extract_tags(raw_text),
            "links_to": extract_wikilinks(raw_text),
        },
    )


def _append_block(
    blocks: list[EmbeddingBlock],
    *,
    local_counters: dict[tuple[str, ...], int],
    document_name: str,
    header_stack: list[tuple[int, str]],
    raw_text: str,
    block_type: str,
    options: ChunkOptions,
) -> None:
    """블록을 리스트에 추가"""
    header_titles = [title for _, title in header_stack if title]
    header_key = tuple(header_titles)
    local_index = local_counters.get(header_key, 0)
    local_counters[header_key] = local_index + 1

    block_index = len(blocks)
    anchor_id = compute_anchor_id(document_name, header_titles, local_index)

    # 컨텍스트 주입
    text_for_embedding = inject_context(
        raw_text,
        document_name,
        header_titles,
        max_depth=options.max_header_depth,
        include_root=options.include_root_header,
    )

    # 큰 블록 분할
    if len(raw_text) > options.max_chunk_size:
        sub_blocks = _split_large_block(
            raw_text=raw_text,
            document_name=document_name,
            header_titles=header_titles,
            base_block_index=block_index,
            local_index=local_index,
            block_type=block_type,
            options=options,
        )
        blocks.extend(sub_blocks)
    else:
        blocks.append(
            EmbeddingBlock(
                anchor_id=anchor_id,
                text_for_embedding=text_for_embedding,
                raw_text=raw_text,
                metadata={
                    "document_name": document_name,
                    "header_path": header_titles,
                    "depth": len(header_titles),
                    "block_index": block_index,
                    "local_index": local_index,
                    "block_type": block_type,
                    "tags": extract_tags(raw_text),
                    "links_to": extract_wikilinks(raw_text),
                },
            )
        )


def _split_large_block(
    raw_text: str,
    document_name: str,
    header_titles: list[str],
    base_block_index: int,
    local_index: int,
    block_type: str,
    options: ChunkOptions,
) -> list[EmbeddingBlock]:
    """큰 블록을 여러 개로 분할 (오버랩 적용)"""
    blocks = []
    max_size = options.max_chunk_size
    overlap = options.overlap_size

    # 문장 단위로 분할 시도
    sentences = re.split(r"(?<=[.!?])\s+", raw_text)

    current_chunk = []
    current_size = 0
    chunk_index = 0

    for sentence in sentences:
        sentence_size = len(sentence)

        if current_size + sentence_size > max_size and current_chunk:
            # 현재 청크 저장
            chunk_text = " ".join(current_chunk)
            anchor_id = compute_anchor_id(
                document_name, header_titles, local_index * 100 + chunk_index, namespace="chunk"
            )
            text_for_embedding = inject_context(
                chunk_text,
                document_name,
                header_titles,
                max_depth=options.max_header_depth,
                include_root=options.include_root_header,
            )

            blocks.append(
                EmbeddingBlock(
                    anchor_id=anchor_id,
                    text_for_embedding=text_for_embedding,
                    raw_text=chunk_text,
                    metadata={
                        "document_name": document_name,
                        "header_path": header_titles,
                        "depth": len(header_titles),
                        "block_index": base_block_index,
                        "chunk_index": chunk_index,
                        "local_index": local_index,
                        "block_type": block_type,
                        "is_continuation": chunk_index > 0,
                        "tags": extract_tags(chunk_text),
                        "links_to": extract_wikilinks(chunk_text),
                    },
                )
            )

            # 오버랩 적용: 마지막 몇 문장 유지
            overlap_sentences = []
            overlap_size = 0
            for s in reversed(current_chunk):
                if overlap_size + len(s) > overlap:
                    break
                overlap_sentences.insert(0, s)
                overlap_size += len(s)

            current_chunk = overlap_sentences
            current_size = overlap_size
            chunk_index += 1

        current_chunk.append(sentence)
        current_size += sentence_size

    # 마지막 청크
    if current_chunk:
        chunk_text = " ".join(current_chunk)
        anchor_id = compute_anchor_id(
            document_name, header_titles, local_index * 100 + chunk_index, namespace="chunk"
        )
        text_for_embedding = inject_context(
            chunk_text,
            document_name,
            header_titles,
            max_depth=options.max_header_depth,
            include_root=options.include_root_header,
        )

        blocks.append(
            EmbeddingBlock(
                anchor_id=anchor_id,
                text_for_embedding=text_for_embedding,
                raw_text=chunk_text,
                metadata={
                    "document_name": document_name,
                    "header_path": header_titles,
                    "depth": len(header_titles),
                    "block_index": base_block_index,
                    "chunk_index": chunk_index,
                    "local_index": local_index,
                    "block_type": block_type,
                    "is_continuation": chunk_index > 0,
                    "tags": extract_tags(chunk_text),
                    "links_to": extract_wikilinks(chunk_text),
                },
            )
        )

    return blocks


# === Context Injection ===


def inject_context(
    raw_text: str,
    document_name: str,
    header_titles: list[str],
    *,
    max_depth: int = 3,
    include_root: bool = True,
) -> str:
    """
    Anthropic Contextual Retrieval 스타일 컨텍스트 주입

    결과 예시:
    "문서:메타인지 > 섹션:핵심원칙 > 섹션:자기인식 > 내용: 실제 텍스트"

    이렇게 하면 청크가 독립적으로 의미를 갖게 됨
    """
    parts: list[str] = []

    # 문서 이름 추가
    if document_name:
        parts.append(f"문서:{document_name}")

    # 헤더 경로 추가
    if header_titles:
        trimmed = header_titles[:max_depth]
        if not include_root and trimmed:
            trimmed = trimmed[1:]
        parts.extend([f"섹션:{h}" for h in trimmed])

    if parts:
        prefix = " > ".join(parts)
        return f"{prefix} > 내용: {raw_text}"
    else:
        return raw_text


# === Anchor ID ===


def compute_anchor_id(
    document_name: str,
    header_path: list[str],
    local_index: int,
    *,
    namespace: str = "block",
) -> str:
    """결정론적 앵커 ID 생성.

    namespace는 서로 다른 종류의 블록이 같은 ID 공간을 쓰지 않게 구조적으로 분리한다.
    미분할 블록은 local_index를 그대로 쓰고 분할 청크는 local_index*100+chunk_index를
    썼기 때문에, 청크 인덱스가 미분할 블록의 local_index와 겹치면 같은 anchor_id가
    두 번 생성된다. 그러면 block_id가 중복되어 Chroma upsert가 배치 전체를 거부한다.
    실측: 223블록 문서에서 code chunk(local_index=0, chunk_index=1)와
    paragraph(local_index=1)가 같은 ID를 받아 백필이 실패했다.
    """
    basis = f"{document_name}|{' > '.join(header_path)}|{namespace}|{local_index}".encode()
    return hashlib.sha256(basis).hexdigest()[:16]  # 16자로 단축


# === Metadata Extraction ===


def extract_wikilinks(text: str) -> list[str]:
    """[[위키링크]] 추출"""
    if not text:
        return []
    found = _WIKILINK_PATTERN.findall(text)
    seen = set()
    out = []
    for item in found:
        name = (item or "").strip()
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return out


def extract_tags(text: str) -> list[str]:
    """#태그 추출"""
    if not text:
        return []
    found = _TAG_PATTERN.findall(text)
    seen = set()
    out = []
    for item in found:
        tag = (item or "").strip().lower()
        if tag and tag not in seen:
            seen.add(tag)
            out.append(tag)
    return out


# === Helper Functions for markdown-it ===


def _parse_heading_level_token(token) -> int:
    """토큰에서 헤더 레벨 추출"""
    if not token.tag or not token.tag.startswith("h"):
        return 0
    try:
        return int(token.tag[1:])
    except Exception:
        return 0


def _next_inline_text(tokens: list, paragraph_open_index: int) -> str:
    """다음 인라인 텍스트 추출"""
    if paragraph_open_index + 1 >= len(tokens):
        return ""
    inline = tokens[paragraph_open_index + 1]
    if inline.type != "inline":
        return ""
    return _inline_to_text(inline).strip()


def _inline_to_text(inline) -> str:
    """인라인 토큰을 텍스트로 변환"""
    if not inline.children:
        return inline.content or ""

    parts = []
    for child in inline.children:
        if child.type in {"text", "code_inline"}:
            parts.append(child.content or "")
        elif child.type in {"softbreak", "hardbreak"}:
            parts.append("\n")
        elif child.children:
            parts.append(_inline_to_text(child))
        elif child.content and child.type not in {"link_open", "link_close"}:
            parts.append(child.content)

    return "".join(parts)

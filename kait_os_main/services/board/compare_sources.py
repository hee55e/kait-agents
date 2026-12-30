"""Resolve the narrow, transactional source scope of Native Board compare pins."""
from __future__ import annotations

import hashlib
import json
import re
from uuid import UUID

from markdown_it import MarkdownIt
from sqlalchemy import select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.board.contracts import BoardDomainError
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.db_models.user import User
from kait_os_main.schemas.board import BoardComparePinRequest

_MARKDOWN = MarkdownIt("commonmark")
_PORTFOLIO_REF = re.compile(r"/api/v1/ai/instances/([a-f0-9-]{36})/portfolio/assets/([a-f0-9-]{36})")
_RASTER_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}


def _source_missing() -> BoardDomainError:
    return BoardDomainError("BOARD_COMPARE_SOURCE_UNAVAILABLE", "Compare source is not available", status_code=404)


def _source_store_unavailable() -> BoardDomainError:
    return BoardDomainError(
        "BOARD_COMPARE_SOURCE_STORE_UNAVAILABLE", "Portfolio asset storage is not available", status_code=503
    )


def _invalid_block() -> BoardDomainError:
    return BoardDomainError("BOARD_COMPARE_BLOCK_MISMATCH", "Selected compare block or ordered image pair does not match", status_code=422)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"Non-JSON constant: {value}")


def _persisted_markdown(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [part.get("text") for part in content if isinstance(part, dict) and part.get("type") == "text"]
        if len(parts) == 1 and isinstance(parts[0], str):
            return parts[0]
    # Never synthesize a fence by joining unrelated persisted content parts.
    raise _invalid_block()


def _compare_block(text: str, request: BoardComparePinRequest) -> tuple[str, tuple[str, str]]:
    if len(text) > 1_000_000:
        raise _invalid_block()
    fences = [token for token in _MARKDOWN.parse(text) if (
        token.type == "fence" and token.level == 0 and token.info == "kait-media" and token.markup == "```"
    )]
    if request.block_index >= len(fences):
        raise _invalid_block()
    fence = fences[request.block_index]
    # CommonMark also emits an unclosed fence. Only an explicit complete block is evidence.
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    start, end = fence.map
    if lines[start].strip() != "```kait-media" or lines[end - 1].strip() != "```" or len(fence.content) > 32_000:
        raise _invalid_block()
    try:
        block = json.loads(fence.content, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise _invalid_block() from exc
    if not isinstance(block, dict) or type(block.get("version")) is not int or block["version"] != 2 or block.get("layout") != "compare":
        raise _invalid_block()
    items = block.get("items")
    if not isinstance(items, list) or len(items) != 2 or any(not isinstance(item, dict) for item in items):
        raise _invalid_block()
    if tuple(item.get("image") for item in items) != request.source_refs:
        raise _invalid_block()
    left, right = (item.get("label") for item in items)
    if not all(isinstance(label, str) and label.strip() and len(label) <= 200 and "\x00" not in label
               for label in (left, right)):
        raise _invalid_block()
    try:
        left.encode("utf-8")
        right.encode("utf-8")
        digest = hashlib.sha256(fence.content.encode("utf-8")).hexdigest()
    except UnicodeError as exc:
        raise _invalid_block() from exc
    return digest, (left, right)


async def resolve_compare_sources(db: AsyncSession, *, user_id: UUID, request: BoardComparePinRequest) -> dict:
    # These locks live through the Board write/receipt commit. Lock account then AI,
    # matching Portfolio's write order. SQLite does not honor SELECT FOR UPDATE.
    if db.get_bind().dialect.name == "sqlite":
        await db.execute(update(User).where(User.user_id == user_id, User.is_active.is_(True)).values(
            is_active=User.is_active
        ).execution_options(synchronize_session=False))
    active_user = await db.scalar(select(User.user_id).where(
        User.user_id == user_id, User.is_active.is_(True)
    ).with_for_update(read=True))
    if active_user is None:
        raise _source_missing()

    # Session is the personal-chat ownership SSOT; both the session and the actual
    # message must agree with the authenticated account and with the bound AI.
    source_ai = await db.scalar(select(ChatSession.ai_instance_id).where(
        ChatSession.session_id == request.session_id, ChatSession.user_id == user_id
    ))
    if source_ai is None:
        raise _source_missing()
    owned_ai = await db.scalar(select(AIInstance.ai_instance_id).where(
        AIInstance.ai_instance_id == source_ai, AIInstance.user_id == user_id
    ).with_for_update(read=True))
    locked_session = await db.scalar(select(ChatSession.session_id).where(
        ChatSession.session_id == request.session_id, ChatSession.user_id == user_id,
        ChatSession.ai_instance_id == source_ai,
    ).with_for_update(read=True))
    if owned_ai is None or locked_session is None:
        raise _source_missing()
    message = (await db.execute(select(ChatMessage.content).where(
        ChatMessage.message_id == request.message_id, ChatMessage.session_id == request.session_id,
        ChatMessage.user_id == user_id, ChatMessage.ai_instance_id == source_ai,
        ChatMessage.sender_type.in_(("user", "ai")),
    ).with_for_update(read=True))).one_or_none()
    if message is None:
        raise _source_missing()
    block_sha256, labels = _compare_block(_persisted_markdown(message.content), request)

    asset_ids = []
    for ref in request.source_refs:
        match = _PORTFOLIO_REF.fullmatch(ref)
        try:
            ai_id, asset_id = (UUID(value) for value in match.groups()) if match else (None, None)
        except ValueError as exc:
            raise _source_missing() from exc
        if not match or str(ai_id) != match[1] or str(asset_id) != match[2]:
            raise BoardDomainError("BOARD_COMPARE_REF_UNSUPPORTED", "Compare pins require canonical private Portfolio image refs", status_code=422)
        if ai_id != source_ai:
            raise _source_missing()
        asset_ids.append(asset_id)

    # Do not make Board startup depend on Portfolio. This specific source adapter
    # requires Portfolio code and its migration before it can accept requests.
    try:
        from kait_os_main.db_models.portfolio import PortfolioAsset
    except ModuleNotFoundError as exc:
        if exc.name != "kait_os_main.db_models.portfolio":
            raise
        raise _source_store_unavailable() from exc
    try:
        rows = (await db.execute(select(
            PortfolioAsset.id, PortfolioAsset.mime_type, PortfolioAsset.byte_size, PortfolioAsset.sha256, PortfolioAsset.body
        ).where(
            PortfolioAsset.id.in_(asset_ids), PortfolioAsset.user_id == user_id, PortfolioAsset.ai_instance_id == source_ai,
            PortfolioAsset.mime_type.in_(_RASTER_TYPES),
        ).order_by(PortfolioAsset.id).with_for_update(read=True))).all()
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == "42P01" or "no such table: ai_portfolio_assets" in str(exc.orig):
            raise _source_store_unavailable() from exc
        raise
    assets = {row.id: row for row in rows}
    if len(assets) != 2:
        raise _source_missing()
    items = []
    for asset_id, ref, label in zip(asset_ids, request.source_refs, labels, strict=True):
        asset = assets[asset_id]
        if len(asset.body) != asset.byte_size or hashlib.sha256(asset.body).hexdigest() != asset.sha256:
            raise BoardDomainError("BOARD_COMPARE_ASSET_VERSION_INVALID", "Managed asset bytes do not match their recorded version", status_code=409)
        items.append({"asset_id": str(asset_id), "ref": ref, "version": f"sha256:{asset.sha256}",
                      "media_type": asset.mime_type, "label": label})
    return {"session_id": str(request.session_id), "message_id": str(request.message_id),
            "ai_instance_id": str(source_ai), "block_index": request.block_index,
            "block_sha256": block_sha256, "items": items}

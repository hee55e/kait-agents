"""Translate a Tool Gate call into one self-only Commons operation. Never accept an actor in params."""

from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from kait_os_main.contracts.execution_status import ExecutionStatusValues
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.execution_state import ExecutionState
from kait_os_main.schemas.commons import READS, Command
from kait_os_main.services.commons import access, service
from kait_os_main.services.system.config_provider import get_commons_policy_for_action, load_commons_config


def _error(code):
    return {"success": False, "status": "error", "error": {"code": code, "message": f"Commons: {code}"}}


async def _actor(ctx, db):
    try:
        account = UUID(str(ctx.get("user_id")))
        ai = UUID(str(ctx.get("ai_instance_id") or ctx.get("current_ai_id")))
        sid = UUID(str(ctx.get("session_id")))
        xid = UUID(str(ctx.get("execution_id")))
        user = ctx.get("user")
        owner = user.get("user_id") if isinstance(user, dict) else getattr(user, "user_id", None)
        if any(
            UUID(str(v)) != account for v in (owner, ctx.get("owner_user_id"), ctx.get("account_id")) if v is not None
        ):
            raise ValueError()
        if any(UUID(str(ctx[k])) != ai for k in ("current_ai_id", "ai_instance_id") if ctx.get(k)):
            raise ValueError()
    except (ValueError, TypeError, AttributeError) as exc:
        raise access.CommonsError("context_required", 403) from exc
    stmt = (
        select(ExecutionState.execution_id)
        .join(ChatSession, ChatSession.session_id == ExecutionState.session_id)
        .where(
            ExecutionState.execution_id == xid,
            ExecutionState.user_id == account,
            ExecutionState.ai_instance_id == ai,
            ExecutionState.status == ExecutionStatusValues.RUNNING,
            ChatSession.session_id == sid,
            ChatSession.ai_instance_id == ai,
            ChatSession.user_id == account,
        )
    )
    if not await db.scalar(stmt):
        raise access.CommonsError("context_required", 403)
    return await access.identity(db, account, ai), stmt


async def commons(params=None, context=None):
    ctx = context or {}
    db = ctx.get("db")
    if db is None or ctx.get("subagent_worker") or ctx.get("subagent_current_turn"):
        return _error("context_required")
    try:
        cmd = Command.model_validate(params)
    except ValidationError:
        return _error("invalid_command")
    write = cmd.action not in READS
    try:
        actor, running = await _actor(ctx, db)
        policy = await load_commons_config(ctx)
        # Tool Gate owns ASK / exact approval; a denied or disabled call is never admitted here either.
        if get_commons_policy_for_action(policy, cmd.action) == "deny":
            raise access.CommonsError("policy_denied", 403)
        if not write:
            cmd.options.limit = min(cmd.options.limit, policy.max_items)
        result = await service.execute(db, actor, cmd)
        # Recheck the original execution/session after the room wait and codec work.
        # A concurrent terminal transition either wins (rollback) or waits for commit.
        if not await db.scalar(running.with_for_update(read=True) if write else running):
            raise access.CommonsError("context_required", 403)
        if write:
            await db.commit()
        return {"success": True, "status": "ok", "action": cmd.action, "untrusted_content": True, **result}
    except access.CommonsError as exc:
        if write:
            await db.rollback()
        return _error(exc.code)
    except IntegrityError:
        await db.rollback()
        return _error("conflict")
    except BaseException:
        if write:
            await db.rollback()
        raise

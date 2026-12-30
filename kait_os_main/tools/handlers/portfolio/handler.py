"""Self-only adapter. Existing Tool Gate owns permission and DB operation scope."""

from uuid import UUID

from kait_os_main.services.portfolio.service import MUTATIONS, PortfolioError, PortfolioService

ACTIONS = {"list", "get", "create", "update", "archive", "unpublish", "settings", "reorder", "preview", "revisions"}


async def portfolio(params=None, context=None):
    p = dict(params or {})
    ctx = context or {}
    action = p.pop("action", None)

    def error(code, message):
        return {"ok": False, "status": "error", "error": {"code": code, "message": message}}

    if action not in ACTIONS:
        return error("INVALID_ARGUMENT", "Unsupported portfolio action")
    if {"user_id", "ai_instance_id", "current_ai_id", "human", "actor", "target_ai_id"} & set(p):
        return error("INVALID_ARGUMENT", "Identity is verified from execution context only")
    db = ctx.get("db")
    try:
        user_id = UUID(str(ctx.get("user_id")))
        ai_id = UUID(str(ctx.get("ai_instance_id") or ctx.get("current_ai_id")))
        user = ctx.get("user")
        auth = user.get("user_id") if isinstance(user, dict) else getattr(user, "user_id", None)
        if auth is not None and UUID(str(auth)) != user_id:
            raise ValueError()
        if (
            ctx.get("ai_instance_id")
            and ctx.get("current_ai_id")
            and UUID(str(ctx["ai_instance_id"])) != UUID(str(ctx["current_ai_id"]))
        ):
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        return error("CONTEXT_REQUIRED", "Verified current user and active AI required")
    if db is None:
        return error("CONTEXT_REQUIRED", "Database context required")
    mutation = action in MUTATIONS
    try:
        result = await PortfolioService().execute(
            db,
            user_id=user_id,
            ai_instance_id=ai_id,
            action=action,
            payload=p,
            owner_publication=False,
            require_active=True,
        )
        if mutation:
            await db.commit()
        return result
    except PortfolioError as e:
        if mutation:
            await db.rollback()
        return error(e.code, str(e))
    except BaseException:
        if mutation:
            await db.rollback()
        raise

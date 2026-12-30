"""Read explicitly shared current-account profile fields."""

from uuid import UUID

from sqlalchemy import select

from kait_os_main.core.context.profile_field_screening import is_credential_bearing_text
from kait_os_main.db_models.user import User
from kait_os_main.schemas.profile_image import reconcile_profile_image_output
from kait_os_main.services.system.config_provider.runtime.native_connectors import (
    USER_PROFILE_FIELDS,
    load_user_connector_config,
)


def _error(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}


async def user_profile(params=None, context=None) -> dict:
    params = {} if params is None else params
    context = context or {}
    if not isinstance(params, dict) or params.keys() - {"action", "fields"} or params.get("action", "read") != "read":
        return _error("INVALID_ARGUMENT", "Only read of the current account is supported.")
    requested = params.get("fields", USER_PROFILE_FIELDS)
    if (
        not isinstance(requested, (list, tuple))
        or not 1 <= len(requested) <= len(USER_PROFILE_FIELDS)
        or any(not isinstance(name, str) or name not in USER_PROFILE_FIELDS for name in requested)
        or len(set(requested)) != len(requested)
    ):
        return _error("INVALID_ARGUMENT", "Select distinct supported profile fields.")
    db = context.get("db")
    auth = context.get("user")
    auth_id = auth.get("user_id") if isinstance(auth, dict) else getattr(auth, "user_id", None)
    try:
        user_id = UUID(str(context.get("user_id")))
        if auth_id is not None and UUID(str(auth_id)) != user_id:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        return _error("CONTEXT_REQUIRED", "A verified current account is required.")
    try:
        config = await load_user_connector_config(db, user_id)
    except Exception:
        return _error("POLICY_UNAVAILABLE", "The current account sharing policy could not be checked.")
    # Tool Gate owns processor binding and Ask. Do not trust old policy snapshots for projection.
    if not config.enabled or config.dangerous_actions.get("read") == "deny":
        return _error("ACCESS_DENIED", "User profile access is disabled.")
    if config.dangerous_actions.get("read") == "ask":
        from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService

        if not ApprovalPolicyService().is_active_exact_action_approved("user_profile", params, context):
            return _error("APPROVAL_REQUIRED", "Current sharing policy requires approval for this read.")
    allowed = [name for name in requested if getattr(config, f"share_{name}")]
    withheld = [name for name in requested if name not in allowed]
    profile = {}
    unavailable = []
    if allowed:
        field_columns = {
            "display_name": (User.full_name, User.username) if config.share_username else (User.full_name,),
            "username": (User.username,),
            "description": (User.description,),
            "profile_image_url": (User.profile_image_url, User.profile_image_urls),
        }
        columns = list(dict.fromkeys(column for name in allowed for column in field_columns[name]))
        result = await db.execute(select(*columns).where(User.user_id == user_id, User.is_active.is_(True)))
        row = result.mappings().one_or_none()
        if row is None:
            return _error("PROFILE_UNAVAILABLE", "The current account profile is unavailable.")
        for name in allowed:
            if name == "display_name":
                candidates = (row["full_name"], row.get("username") if config.share_username else None)
                display = next((v for v in candidates if v and not is_credential_bearing_text(v)), None)
                if display is None and any(candidates):
                    unavailable.append(name)
                else:
                    profile[name] = display
            elif name == "profile_image_url":
                primary, _gallery = reconcile_profile_image_output(row[name], row["profile_image_urls"])
                if primary and (primary.startswith("data:") or is_credential_bearing_text(primary)):
                    unavailable.append(name)
                else:
                    profile[name] = primary
            else:
                value = row[name]
                # Free-form profile text: a credential-bearing value is withheld
                # whole rather than masked, and never echoed back.
                if isinstance(value, str) and is_credential_bearing_text(value):
                    unavailable.append(name)
                    continue
                profile[name] = value
    return {"ok": True, "profile": profile, "withheld_fields": withheld, "unavailable_fields": unavailable}

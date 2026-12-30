from __future__ import annotations

from typing import Any

from kait_os_main.core.common.asset_scope import normalize_scope_id

from .contracts import AssetContractError


def _context_scope(context: dict[str, Any] | None) -> tuple[str | None, str | None]:
    if not isinstance(context, dict):
        return None, None
    owner_user_id = normalize_scope_id(
        context.get("user_id")
        or context.get("owner_user_id")
        or context.get("current_user_id")
        or context.get("account_id")
    )
    owner_ai_instance_id = normalize_scope_id(
        context.get("ai_instance_id")
        or context.get("owner_ai_instance_id")
        or context.get("current_ai_id")
    )
    return owner_user_id, owner_ai_instance_id


def assert_asset_owner_access_allowed(
    *,
    canonical_url: str,
    asset_metadata: dict[str, Any] | None,
    context: dict[str, Any] | None,
    require_owner: bool = False,
) -> None:
    """Fail closed for scoped runtime assets when issuing external delivery access.

    The signed URL remains a bearer access artifact; the owner gate is enforced
    before a token or absolute delivery URL is minted. User ownership is the
    hard security boundary. AI scope is a sub-scope: it is enforced only when
    the caller context declares a current AI scope.
    """

    metadata = asset_metadata if isinstance(asset_metadata, dict) else {}
    asset_user_id = normalize_scope_id(metadata.get("owner_user_id"))
    asset_ai_id = normalize_scope_id(metadata.get("owner_ai_instance_id"))
    asset_created_by_ai_id = normalize_scope_id(metadata.get("created_by_ai_instance_id"))

    if require_owner and not asset_user_id:
        raise AssetContractError(
            "Asset ownership is unverified", error_code="asset_owner_forbidden", status_code=403,
        )

    # Legacy/unscoped or non-runtime file references have no durable owner yet.
    # They are handled by separate backfill/legacy policy instead of pretending
    # a user boundary exists here.
    if not asset_user_id and not asset_ai_id and not asset_created_by_ai_id:
        return

    context_user_id, context_ai_id = _context_scope(context)
    if not context_user_id:
        raise AssetContractError(
            "Scoped asset delivery requires an owner user context",
            error_code="asset_owner_context_required",
            detail={"canonical_url": canonical_url},
            status_code=403,
        )

    if asset_user_id and asset_user_id != context_user_id:
        raise AssetContractError(
            "Asset does not belong to the current user",
            error_code="asset_owner_forbidden",
            detail={
                "canonical_url": canonical_url,
                "owner_user_id": asset_user_id,
                "current_user_id": context_user_id,
            },
            status_code=403,
        )

    if context_ai_id:
        ai_candidates = {value for value in (asset_ai_id, asset_created_by_ai_id) if value}
        if ai_candidates and context_ai_id not in ai_candidates:
            raise AssetContractError(
                "Asset does not belong to the current AI scope",
                error_code="asset_ai_scope_forbidden",
                detail={
                    "canonical_url": canonical_url,
                    "owner_ai_instance_id": asset_ai_id,
                    "created_by_ai_instance_id": asset_created_by_ai_id,
                    "current_ai_instance_id": context_ai_id,
                },
                status_code=403,
            )


__all__ = ["assert_asset_owner_access_allowed"]

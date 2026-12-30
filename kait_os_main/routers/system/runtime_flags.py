# 파일명: routers/system/runtime_flags.py

from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from kait_os_main.core.common.env_flags import is_truthy_env_var, is_truthy_env_value
from kait_os_main.core.permissions.capability_profile import get_active_capability_profile
from kait_os_main.db_models.user import User
from kait_os_main.services.llm.managed_custom_connection import (
    hosted_custom_connection_allowlist_configured,
    loopback_custom_connection_available,
)
from kait_os_main.services.oauth.flows.openai_siwc import availability as siwc_availability
from kait_os_main.services.system import app_paths
from kait_os_main.services.system.authn import get_current_active_user


router = APIRouter(prefix="/system")


class RuntimeFlagsResponse(BaseModel):
    profile: str
    local_unrestricted_sandbox: bool
    persisted: bool | None = None
    loopback_custom_connection_available: bool = False
    hosted_custom_connection_allowlist_configured: bool = False
    openai_siwc_available: bool = False


class RuntimeFlagsUpdate(BaseModel):
    local_unrestricted_sandbox: bool


def _resolve_env_path() -> Path | None:
    env_path = app_paths.get_package_root().parent / ".env"
    if not env_path.exists():
        env_path = app_paths.get_package_root() / ".env"
    return env_path if env_path.exists() else None


def _read_env_flag(key: str) -> tuple[bool | None, bool]:
    env_path = _resolve_env_path()
    if not env_path:
        return None, False

    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith(f"{key}="):
                value = line.split("=", 1)[1].strip().lower()
                return is_truthy_env_value(value), True
    except Exception:
        return None, False

    return None, False


def _write_env_flag(key: str, value: bool) -> bool:
    env_path = _resolve_env_path()
    if not env_path:
        return False

    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
        found = False
        updated_lines: list[str] = []

        for raw_line in lines:
            line = raw_line.strip()
            if line.startswith(f"{key}="):
                updated_lines.append(f"{key}={'true' if value else 'false'}")
                found = True
            else:
                updated_lines.append(raw_line)

        if not found:
            if updated_lines and updated_lines[-1].strip() != "":
                updated_lines.append("")
            updated_lines.append(f"{key}={'true' if value else 'false'}")

        env_path.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
        return True
    except Exception:
        return False


@router.get("/runtime-flags", response_model=RuntimeFlagsResponse)
async def get_runtime_flags(current_user: User = Depends(get_current_active_user)):
    profile = get_active_capability_profile()
    env_value = is_truthy_env_var("KAIT_LOCAL_UNRESTRICTED_SANDBOX", default="false")
    _, persisted = _read_env_flag("KAIT_LOCAL_UNRESTRICTED_SANDBOX")
    return RuntimeFlagsResponse(
        profile=profile.name,
        local_unrestricted_sandbox=env_value,
        persisted=persisted,
        loopback_custom_connection_available=loopback_custom_connection_available(),
        hosted_custom_connection_allowlist_configured=hosted_custom_connection_allowlist_configured(),
        openai_siwc_available=siwc_availability() is None,
    )


@router.put("/runtime-flags", response_model=RuntimeFlagsResponse)
async def update_runtime_flags(
    payload: RuntimeFlagsUpdate,
    current_user: User = Depends(get_current_active_user),
):
    profile = get_active_capability_profile()
    if profile.name != "client_local":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="로컬 환경(client_local)에서만 변경할 수 있습니다.",
        )

    value = bool(payload.local_unrestricted_sandbox)
    os.environ["KAIT_LOCAL_UNRESTRICTED_SANDBOX"] = "true" if value else "false"
    persisted = _write_env_flag("KAIT_LOCAL_UNRESTRICTED_SANDBOX", value)

    return RuntimeFlagsResponse(
        profile=profile.name,
        local_unrestricted_sandbox=value,
        persisted=persisted,
        loopback_custom_connection_available=loopback_custom_connection_available(),
        hosted_custom_connection_allowlist_configured=hosted_custom_connection_allowlist_configured(),
        openai_siwc_available=siwc_availability() is None,
    )

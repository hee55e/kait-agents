from __future__ import annotations

import asyncio
import platform
from typing import Any

import httpx

GEMINI_CLI_VERSION = "0.31.0"
GEMINI_CLI_API_CLIENT_HEADER = "google-genai-sdk/1.41.0 gl-node/v22.19.0"


def _gemini_cli_platform() -> str:
    system = (platform.system() or "").strip().lower()
    if system == "windows":
        return "win32"
    return system or "unknown"


def _gemini_cli_arch() -> str:
    machine = (platform.machine() or "").strip().lower()
    if machine in {"amd64", "x86_64"}:
        return "x64"
    if machine in {"386", "i386", "i686", "x86"}:
        return "x86"
    return machine or "unknown"


def gemini_cli_user_agent(model: str | None = None) -> str:
    model_name = (model or "").strip() or "unknown"
    return f"GeminiCLI/{GEMINI_CLI_VERSION}/{model_name} ({_gemini_cli_platform()}; {_gemini_cli_arch()})"


def build_gemini_cli_headers(access_token: str | None = None, *, model: str | None = None) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": gemini_cli_user_agent(model),
        "X-Goog-Api-Client": GEMINI_CLI_API_CLIENT_HEADER,
    }
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    return headers


def is_vpc_sc_affected(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    error = payload.get("error")
    if not isinstance(error, dict):
        return False
    details = error.get("details")
    if not isinstance(details, list):
        return False
    for item in details:
        if isinstance(item, dict) and item.get("reason") == "SECURITY_POLICY_VIOLATED":
            return True
    return False


def get_default_tier(allowed_tiers: list[dict[str, Any]] | None, *, legacy_tier_id: str) -> dict[str, Any]:
    if not allowed_tiers:
        return {"id": legacy_tier_id}
    for tier in allowed_tiers:
        if isinstance(tier, dict) and tier.get("isDefault"):
            return tier
    return {"id": legacy_tier_id}


async def poll_operation(
    operation_name: str,
    headers: dict[str, str],
    *,
    endpoint: str,
    max_attempts: int = 24,
    interval_seconds: float = 5.0,
    timeout_seconds: float = 15.0,
) -> dict[str, Any]:
    for _ in range(max_attempts):
        await asyncio.sleep(interval_seconds)
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{endpoint}/v1internal/{operation_name}",
                    headers=headers,
                    timeout=timeout_seconds,
                )
            if not response.is_success:
                continue
            data = response.json()
            if data.get("done"):
                return data
        except Exception:
            continue
    raise RuntimeError("Operation polling timeout")

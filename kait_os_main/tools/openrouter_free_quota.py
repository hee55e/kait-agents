"""Report the OpenRouter free-model daily budget for the current account.

The free tier is a hard daily request cap (50/day below $10 lifetime credit,
1000/day at or above it), not a per-turn cap: one agent task can spend several
requests. Without a cheap way to read the remaining budget, free-tier operation
is blind -- a single verification run can consume a meaningful slice of the day.

Read-only. Prints counts only; never prints the API key.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import urllib.error
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)

KEY_URL = "https://openrouter.ai/api/v1/key"
DEFAULT_ENV_KEY = "OPENROUTER_API_KEY"
DEFAULT_PROVIDER = "openrouter"


def resolve_api_key(provider: str, env_key: str) -> str | None:
    """Resolve the key through the canonical path, then the process env.

    ``user_executor_configs`` holds one row per execution identity, and only the
    owner's row carries the credential. Picking an arbitrary row resolves nothing
    and looks like a missing key, so every row is probed and the first that
    actually yields a key wins.
    """
    import os

    try:
        from kait_os_main.core.runtime.api_key_manager import APIKeyManager

        resolved = APIKeyManager.resolve_env_var_name(provider, None) or env_key
        for user_id in _candidate_user_ids():
            key = APIKeyManager._get_user_env_api_key_sync(user_id, provider, resolved)
            if key:
                return key
    except Exception as exc:  # noqa: BLE001 - the env fallback below is authoritative
        logger.debug("[openrouter-quota] key manager lookup skipped: %s", exc)

    return os.environ.get(env_key) or None


def _candidate_user_ids() -> list[str]:
    """Owner first, then the remaining execution identities."""
    import os

    explicit = os.environ.get("KAIT_USER_ID")
    if explicit:
        return [explicit]

    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from kait_os_main.core.runtime.api_key_manager import APIKeyManager
    from kait_os_main.db_models.user_executor_config import UserExecutorConfig

    engine = APIKeyManager._get_sync_engine()
    with Session(engine) as session:
        rows = session.execute(select(UserExecutorConfig.user_id)).scalars().all()
    return [str(row) for row in rows]


def fetch_key_status(api_key: str, timeout: float = 30.0) -> dict[str, Any]:
    request = urllib.request.Request(
        KEY_URL, headers={"Authorization": f"Bearer {api_key}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"GET /api/v1/key failed: HTTP {exc.code} {body}") from exc
    return payload.get("data") or {}


def summarize(status: dict[str, Any]) -> dict[str, Any]:
    daily = status.get("free_model_daily_requests") or {}
    used = daily.get("used")
    limit = daily.get("limit")
    remaining = daily.get("remaining")
    if remaining is None and isinstance(used, int) and isinstance(limit, int):
        remaining = limit - used

    return {
        "is_free_tier": status.get("is_free_tier"),
        "credit_limit": status.get("limit"),
        "credit_usage": status.get("usage"),
        "free_used": used,
        "free_limit": limit,
        "free_remaining": remaining,
        "exhausted": bool(isinstance(remaining, int) and remaining <= 0),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", default=DEFAULT_PROVIDER)
    parser.add_argument("--env-key", default=DEFAULT_ENV_KEY)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument(
        "--json", action="store_true", help="emit machine-readable output"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 when the free daily budget is exhausted",
    )
    args = parser.parse_args(argv)

    key = resolve_api_key(args.provider, args.env_key)
    if not key:
        print(f"no API key resolved for provider '{args.provider}'", file=sys.stderr)
        return 2

    try:
        summary = summarize(fetch_key_status(key, timeout=args.timeout))
    except Exception as exc:
        print(f"quota probe failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(
            f"free daily requests: {summary['free_used']}/{summary['free_limit']} used"
            f" ({summary['free_remaining']} remaining)"
        )
        print(
            f"credit: {summary['credit_usage']}/{summary['credit_limit']}"
            f" | free_tier: {summary['is_free_tier']}"
        )
        if summary["exhausted"]:
            print("EXHAUSTED: free daily budget is spent; paid fallback would be billed.")

    if args.check and summary["exhausted"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

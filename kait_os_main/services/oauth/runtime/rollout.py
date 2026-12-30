"""Operational rollout controls for the OAuth multi-account runtime.

These environment gates are deliberately read at call time so operators can
stage or roll back the routing surfaces without moving token lifecycle
ownership out of ProviderOAuthService.
"""

from __future__ import annotations

from dataclasses import dataclass
import os

from kait_os_main.core.common.env_flags import is_truthy_env_value


@dataclass(frozen=True, slots=True)
class OAuthMultiAccountRollout:
    automatic_selection_enabled: bool
    safe_failover_enabled: bool
    operational_insights_enabled: bool

    def as_dict(self) -> dict[str, bool]:
        return {
            "automatic_selection_enabled": self.automatic_selection_enabled,
            "safe_failover_enabled": self.safe_failover_enabled,
            "operational_insights_enabled": self.operational_insights_enabled,
        }


def get_oauth_multi_account_rollout() -> OAuthMultiAccountRollout:
    return OAuthMultiAccountRollout(
        automatic_selection_enabled=is_truthy_env_value(
            os.getenv("KAIT_OAUTH_MULTI_ACCOUNT_AUTOMATIC_SELECTION"),
            default="true",
        ),
        safe_failover_enabled=is_truthy_env_value(
            os.getenv("KAIT_OAUTH_MULTI_ACCOUNT_SAFE_FAILOVER"),
            default="true",
        ),
        operational_insights_enabled=is_truthy_env_value(
            os.getenv("KAIT_OAUTH_MULTI_ACCOUNT_INSIGHTS"),
            default="true",
        ),
    )


__all__ = ["OAuthMultiAccountRollout", "get_oauth_multi_account_rollout"]

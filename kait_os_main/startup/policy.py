from __future__ import annotations
# Contract proof: kait_os_main/tests/test_startup_mode_policy_contract.py guards startup_mode skip matrix and minimal-mode messenger/plugin-watch behavior.

from collections.abc import Mapping
from dataclasses import dataclass
import os

from kait_os_main.core.common.env_flags import is_truthy_env_var
from kait_os_main.core.config import config


STARTUP_CRITICAL_CHECKS = frozenset({"context_builder", "database_schema_bootstrap"})
STARTUP_MODE_FULL = "full"
STARTUP_MODE_MINIMAL = "minimal"
STARTUP_MODE_CHOICES = frozenset({STARTUP_MODE_FULL, STARTUP_MODE_MINIMAL})

STARTUP_MODE_SKIP_MATRIX: dict[str, dict[str, object]] = {
    STARTUP_MODE_FULL: {
        "skip": [],
        "defer": ["trigger_system", "token_refresh_scheduler", "runtime_plugin_watch_service"],
        "never_skip": ["context_builder", "database_schema_bootstrap", "tool_system", "startup_policy"],
    },
    STARTUP_MODE_MINIMAL: {
        "skip": ["messenger_polling", "runtime_plugin_watch_service"],
        "defer": ["trigger_system", "token_refresh_scheduler"],
        "never_skip": ["context_builder", "database_schema_bootstrap", "tool_system", "startup_policy"],
    },
}


@dataclass(frozen=True, slots=True)
class StartupPolicy:
    """Unified startup policy snapshot for cross-module reuse."""

    allow_broken_startup: bool
    allow_degraded_startup: bool
    dev_mode: bool
    startup_mode: str
    startup_mode_skip_matrix: dict[str, object]
    runtime_plugin_watch_enabled: bool
    messenger_polling_startup_enabled: bool
    enable_security_middleware: bool
    enable_validation_middleware: bool
    security_rate_limit_per_minute: int
    include_startup_status_in_health: bool
    deferred_startup_grace_seconds: float


def build_startup_policy() -> StartupPolicy:
    """Build a full startup policy snapshot from environment/config."""
    allow_degraded_startup = is_startup_degraded_allowed()
    startup_mode = resolve_startup_mode()
    return StartupPolicy(
        allow_broken_startup=is_broken_startup_allowed(),
        allow_degraded_startup=allow_degraded_startup,
        dev_mode=is_dev_mode(),
        startup_mode=startup_mode,
        startup_mode_skip_matrix=get_startup_mode_skip_matrix(startup_mode),
        runtime_plugin_watch_enabled=is_runtime_plugin_watch_enabled(startup_mode=startup_mode),
        messenger_polling_startup_enabled=is_messenger_polling_startup_enabled(startup_mode=startup_mode),
        enable_security_middleware=config.ENABLE_SECURITY_MIDDLEWARE,
        enable_validation_middleware=config.ENABLE_VALIDATION_MIDDLEWARE,
        security_rate_limit_per_minute=config.RATE_LIMIT_PER_MINUTE,
        include_startup_status_in_health=should_include_startup_status_in_health(),
        deferred_startup_grace_seconds=resolve_deferred_startup_grace_seconds(),
    )


def is_startup_degraded_allowed() -> bool:
    """Legacy policy gate for critical startup checks."""
    return is_truthy_env_var("KAIT_ALLOW_DEGRADED_STARTUP", default="false")


def is_broken_startup_allowed() -> bool:
    """Legacy policy gate for optional router bootstrap failures."""
    return is_truthy_env_var("KAIT_ALLOW_BROKEN_STARTUP", default="false")


def is_startup_recovery_allowed() -> bool:
    """Legacy compatibility alias for environments that used a single recovery gate."""
    return is_broken_startup_allowed()


def is_dev_mode() -> bool:
    """Legacy DEV_MODE gate used during local startup."""
    return is_truthy_env_var("DEV_MODE", default="false")


def resolve_startup_mode() -> str:
    """Resolve the startup-mode contract. Unknown values fail safe to full mode."""
    raw_mode = os.getenv("KAIT_STARTUP_MODE", STARTUP_MODE_FULL).strip().lower()
    return raw_mode if raw_mode in STARTUP_MODE_CHOICES else STARTUP_MODE_FULL


def resolve_deferred_startup_grace_seconds() -> float:
    """Optional delay for deferred startup work after first-ready.

    Default stays zero to preserve startup/first-request baseline behavior. Operators
    may opt in with KAIT_DEFERRED_STARTUP_GRACE_SECONDS when deferred work is known
    to compete with an immediately following request.
    """
    raw_value = os.getenv("KAIT_DEFERRED_STARTUP_GRACE_SECONDS", "0.0")
    try:
        value = float(str(raw_value).strip())
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, value)


def get_startup_mode_skip_matrix(startup_mode: str | None = None) -> dict[str, object]:
    mode = startup_mode or resolve_startup_mode()
    matrix = STARTUP_MODE_SKIP_MATRIX.get(mode, STARTUP_MODE_SKIP_MATRIX[STARTUP_MODE_FULL])
    return {key: list(value) for key, value in matrix.items()}


def is_runtime_plugin_watch_enabled(*, startup_mode: str | None = None) -> bool:
    """Gate for runtime plugin watch service bootstrap."""
    mode = startup_mode or resolve_startup_mode()
    if mode == STARTUP_MODE_MINIMAL:
        return False
    return is_truthy_env_var("KAIT_RUNTIME_PLUGIN_WATCH", default="true")


def is_messenger_polling_startup_enabled(*, startup_mode: str | None = None) -> bool:
    """Whether connector messenger polling may resume before first-ready."""
    mode = startup_mode or resolve_startup_mode()
    if mode == STARTUP_MODE_MINIMAL:
        return False
    return is_truthy_env_var("KAIT_RESUME_MESSENGER_POLLING_ON_STARTUP", default="true")


def is_production_environment() -> bool:
    """Whether the application runs in production profile."""
    return config.ENVIRONMENT == "production"


def is_development_environment() -> bool:
    """Whether the application runs in development profile."""
    return config.ENVIRONMENT == "development"


def should_include_startup_status_in_health() -> bool:
    """Whether /health should include startup details in response."""
    return is_truthy_env_var("INCLUDE_STARTUP_STATUS_IN_HEALTH", default="false") or is_development_environment()


def resolve_startup_status_in_health_payload_visibility(startup_policy: object | None = None) -> bool:
    """Resolve whether /health should expose startup checks."""
    if isinstance(startup_policy, dict):
        return bool(
            startup_policy.get(
                "include_startup_status_in_health",
                should_include_startup_status_in_health(),
            )
        )
    return should_include_startup_status_in_health()


def collect_startup_failures_by_severity(
    startup_results: Mapping[str, Mapping[str, object]] | Mapping[str, object] | None,
) -> tuple[list[str], dict[str, list[str]]]:
    """Collect failed startup checks grouped by severity."""
    buckets: dict[str, list[str]] = {
        "critical": [],
        "optional": [],
    }

    if not startup_results:
        return [], buckets

    failed_checks: list[str] = []
    for name, entry in startup_results.items():
        if not isinstance(entry, Mapping):
            continue
        if entry.get("ok") is False:
            failed_checks.append(name)
            target_bucket = "critical" if name in STARTUP_CRITICAL_CHECKS else "optional"
            buckets[target_bucket].append(name)

    return sorted(failed_checks), {key: sorted(values) for key, values in buckets.items()}


def collect_failed_startup_checks(
    startup_results: Mapping[str, Mapping[str, object]] | Mapping[str, object] | None,
) -> list[str]:
    """Collect failed startup check names from a check-result map."""
    failed_checks, _ = collect_startup_failures_by_severity(startup_results)
    return failed_checks


def _build_startup_policy_payload(
    startup_results: Mapping[str, Mapping[str, object]] | Mapping[str, object] | None,
    startup_policy: StartupPolicy | None = None,
) -> dict[str, object]:
    failed_checks, failure_buckets = collect_startup_failures_by_severity(startup_results)
    critical_failures = failure_buckets["critical"]
    policy = startup_policy or build_startup_policy()
    return {
        "ok": not failed_checks,
        "include_startup_status_in_health": policy.include_startup_status_in_health,
        "allow_degraded_startup": policy.allow_degraded_startup,
        "startup_mode": policy.startup_mode,
        "startup_mode_skip_matrix": policy.startup_mode_skip_matrix,
        "critical_checks": sorted(STARTUP_CRITICAL_CHECKS),
        "failed_checks": failed_checks,
        "critical_failures": critical_failures,
        "error_buckets": failure_buckets,
    }


def _enforce_startup_policy(
    app,
    logger,
    startup_policy: StartupPolicy | None = None,
) -> None:
    startup_results = dict(getattr(app.state, "startup_results", {}) or {})
    policy = _build_startup_policy_payload(startup_results, startup_policy=startup_policy)
    app.state.startup_policy = policy

    critical_failures = policy["critical_failures"]
    if critical_failures and not policy["allow_degraded_startup"]:
        raise RuntimeError(
            "Critical startup checks failed: "
            f"{', '.join(critical_failures)}. "
            "Set KAIT_ALLOW_DEGRADED_STARTUP=true only for temporary recovery."
        )

    if critical_failures and policy["allow_degraded_startup"]:
        logger.warning(
            "⚠️ KAIT_ALLOW_DEGRADED_STARTUP=true: continuing with critical startup failures: %s",
            critical_failures,
        )

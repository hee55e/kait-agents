"""Dashboard metrics aggregation service."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from time import perf_counter
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.request_analytics import (
    ANALYTICS_CLIENT_BUCKETS,
    classify_request_analytics_client,
)
from kait_os_main.db_models.api_keys import UserAPIKey
from kait_os_main.db_models.cognitive_architecture import AIInstance, ProcessorUnit
from kait_os_main.db_models.user import User
from kait_os_main.schemas.dashboard_metrics import (
    DashboardActivityMetrics,
    DashboardDailyMetricPoint,
    DashboardDistributionItem,
    DashboardJourneyMetrics,
    DashboardMetricsResponse,
    DashboardResourceMetrics,
    DashboardTopAIMetrics,
    DashboardUsageActivityByClient30d,
    DashboardUsageCacheHealth30d,
    DashboardUsageClientAggregate,
    DashboardUsageClientBucketValue,
    DashboardUsageClientDailyPoint,
    DashboardUsageDataQuality,
    DashboardUsageMetrics,
    DashboardUsageModelCost30d,
    DashboardUsageModelCostItem,
    DashboardUsageTokenPoint,
    DashboardUsageTokenTypeBreakdown,
    DashboardUsageTokenWindowTotals,
    DashboardUsageTotals,
)
from kait_os_main.core.common.message_analytics_projection import (
    ANALYTICS_PROJECTION_RULES_VERSION,
)
from kait_os_main.core.common.token_billing import build_token_billing_payload
from kait_os_main.core.common.token_ledger_pricing_projection import (
    TOKEN_LEDGER_PRICING_RULES_VERSION,
)
from kait_os_main.core.common.token_billing_parts.contracts.constants import _RATE_CARD_VERSION
from kait_os_main.core.common.token_billing_parts.contracts.request_conditions import (
    conditions_proven_across_window,
)
from kait_os_main.core.common.token_billing_parts.core.cost_formatting import _format_usd
from kait_os_main.services.system.dashboard_usage_sql import (
    build_analytics_projection_stale_sql,
    build_bounded_cached_tokens_sql,
    build_conversation_turn_condition_sql,
    build_ledger_model_usage_sql,
    build_ledger_reconciliation_sql,
)
from kait_os_main.services.system.user_env_service import get_user_env_service
from kait_os_main.utils.datetime_utils import get_utc_now

USAGE_WINDOW_DAYS = 30
USAGE_HOURLY_WINDOW_HOURS = 24
CACHE_HEALTHY_RATIO_THRESHOLD = 0.10
# Ledger entries can be written slightly outside the message window they account
# for; anything wider than this stops being a grace period and starts hiding
# outages behind an unbounded ledger sum.
LEDGER_RECONCILIATION_GRACE_DAYS = 2
logger = logging.getLogger(__name__)


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _bind_cutoff(value: datetime, *, dialect: str) -> datetime:
    """Bind a UTC window boundary for the target dialect.

    SQLite stores these columns as naive UTC text, so the bound value must be naive
    to compare correctly. PostgreSQL declares them timestamptz and resolves a NAIVE
    literal against the session TimeZone -- whatever the server happens to be
    configured with (measured on the live database: Asia/Seoul), which silently
    widens every window by the server offset. Aware values remove that dependency.
    """

    if dialect == "sqlite":
        return value.replace(tzinfo=None) if value.tzinfo is not None else value
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _day_window_start(now_utc: datetime, *, days: int) -> datetime:
    """UTC midnight opening a calendar window of `days` days that ends today.

    This is the SAME boundary _build_day_buckets renders, and that identity is the
    point. A rolling `now - days` cutoff reaches back into the `today-days` calendar
    day, whose rows then land in the headline totals while belonging to no rendered
    bucket -- measured on live data: 323,046,037 input tokens, 1,321 ledger rows,
    102 turns and 26 threads counted in the totals but in no chart point.
    """

    start_day = now_utc.date() - timedelta(days=days - 1)
    return datetime.combine(start_day, datetime.min.time(), tzinfo=UTC)


def _hour_window_start(now_utc: datetime, *, hours: int) -> datetime:
    """Top of the hour opening a window of `hours` hours; mirrors _build_hour_buckets."""

    return now_utc.replace(minute=0, second=0, microsecond=0) - timedelta(hours=hours - 1)


def _projection_staleness(usage_rows: dict[str, list[Any]]) -> int:
    """How many rows in this dispatch carried an out-of-date analytics projection.

    Each projected statement reports its own count in the result it returns, so this is
    read from data already fetched rather than from a separate probe — a probe would
    itself be a full pass over the window, which is the cost being avoided.
    """

    stale = 0
    for name in ("turns_total", "reconciliation"):
        for row in usage_rows.get(name) or []:
            stale += int(row.get("stale_projection_rows") or 0)
    for row in usage_rows.get("user_row_facts") or []:
        if str(row.get("fact_kind") or "") == "stale_projection":
            stale += int(row.get("fact_count") or 0)
    return stale


def _sorted_daily_points(counter: dict[date, int]) -> list[DashboardDailyMetricPoint]:
    return [DashboardDailyMetricPoint(date=day.isoformat(), value=counter[day]) for day in sorted(counter)]


def _build_day_buckets(now_utc: datetime, *, days: int) -> list[date]:
    end_day = now_utc.date()
    start_day = end_day - timedelta(days=days - 1)
    return [start_day + timedelta(days=index) for index in range(days)]


def _build_hour_buckets(now_utc: datetime, *, hours: int) -> list[datetime]:
    current_hour = now_utc.replace(minute=0, second=0, microsecond=0)
    first_hour = current_hour - timedelta(hours=hours - 1)
    return [first_hour + timedelta(hours=index) for index in range(hours)]


def _round_daily_average(total: int, *, days: int = USAGE_WINDOW_DAYS) -> float:
    if days <= 0:
        return 0.0
    return round(float(total / days), 2)


def _build_model_cost_30d(rows: list[Any]) -> DashboardUsageModelCost30d:
    """Price the window's per-model ledger aggregates.

    Pricing is delegated to ``build_token_billing_payload`` — the same function
    that prices a single response — so the dashboard total and a per-response
    receipt can never drift apart on cache semantics or rate resolution. Feeding
    it a model's summed tokens is valid precisely because its math is linear in
    each token bucket.

    Unpriced models are counted, never zero-filled: a model with no verified rate
    contributes to ``unpriced_tokens`` and renders "—". Folding it in as 0 would
    report "not measured" as "free".
    """

    items: list[DashboardUsageModelCostItem] = []
    total_cost = 0.0
    priced = estimated = unpriced = 0
    unpriced_tokens = 0
    accuracy_reasons: list[str] = []
    accuracy_statuses: list[str] = []

    for row in rows or []:
        model = (row.get("model") if hasattr(row, "get") else None) or ""
        model = str(model).strip()
        input_tokens = int(row.get("input_tokens") or 0)
        output_tokens = int(row.get("output_tokens") or 0)
        cached_tokens = int(row.get("cached_tokens") or 0)

        cache_creation_tokens = int(row.get("cache_creation_tokens") or 0)
        reasoning_tokens = int(row.get("reasoning_tokens") or 0)
        ledger_rows = int(row.get("ledger_rows") or 0)
        # Per-request pricing-condition partition, believed only for rows stamped
        # under the current rules version (the SQL zeroes everything else and counts
        # it in long_context_stale_rows). Stale tokens price at the base rate and the
        # payload discloses the count — degraded precision is visible, never invented.
        long_context_usage = {
            "input_tokens": int(row.get("long_context_input_tokens") or 0),
            "output_tokens": int(row.get("long_context_output_tokens") or 0),
            "cached_tokens": int(row.get("long_context_cached_tokens") or 0),
            "request_count": int(row.get("long_context_request_count") or 0),
        }
        long_context_stale_rows = int(row.get("long_context_stale_rows") or 0)
        # Per-request surcharges every row in this model's window recorded as absent.
        # A single unstamped row voids the claim, which is why the count travels with
        # the variants instead of being inferred from them.
        window_conditions_at_base = conditions_proven_across_window(
            aggregated_variants=row.get("pricing_conditions_variants"),
            unstamped_rows=int(row.get("pricing_conditions_unstamped_rows") or 0),
        )

        if not model:
            # A ledger row whose usage blob carries no model. Real, but it cannot
            # be priced, and inventing a model for it would be worse than saying so.
            unpriced += 1
            unpriced_tokens += input_tokens + output_tokens
            accuracy_statuses.append("unpriced")
            accuracy_reasons.append("rate_card_unavailable")
            items.append(
                DashboardUsageModelCostItem(
                    model="(unrecorded)",
                    ledger_rows=ledger_rows,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cached_tokens=cached_tokens,
                    reasoning_tokens=reasoning_tokens,

                    cache_creation_tokens=cache_creation_tokens,
                    accuracy_status="unpriced",
                    accuracy_reasons=["rate_card_unavailable"],
                    status="unpriced_model",
                    rate_card_source="none",
                )
            )
            continue

        payload = build_token_billing_payload(
            usage={
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cached_tokens": cached_tokens,
                "cache_creation_tokens": cache_creation_tokens,
            },
            model_name=model,
            scope="window",
            long_context_usage=long_context_usage,
            long_context_unresolved_rows=long_context_stale_rows,
            conditions_proven_at_base=window_conditions_at_base,
        ) or {}

        cost = payload.get("cost_usd")
        status = str(payload.get("status") or "unpriced_model")

        item_accuracy_status = str(payload.get("accuracy_status") or "unpriced")
        item_accuracy_reasons = [str(reason) for reason in payload.get("accuracy_reasons") or []]
        accuracy_statuses.append(item_accuracy_status)
        accuracy_reasons.extend(item_accuracy_reasons)
        if isinstance(cost, (int, float)):
            total_cost += float(cost)
            priced += 1
            if status != "final":
                estimated += 1
        else:
            unpriced += 1
            unpriced_tokens += input_tokens + output_tokens

        items.append(
            DashboardUsageModelCostItem(
                model=model,
                provider=payload.get("provider"),
                ledger_rows=ledger_rows,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_tokens=cached_tokens,
                reasoning_tokens=reasoning_tokens,

                cache_creation_tokens=cache_creation_tokens,
                accuracy_status=item_accuracy_status,
                accuracy_reasons=item_accuracy_reasons,
                pricing_conditions=dict(payload.get("pricing_conditions") or {}),
                rate_card_provenance=payload.get("rate_card_provenance"),
                cost_usd=float(cost) if isinstance(cost, (int, float)) else None,
                display_cost_usd=payload.get("display_cost_usd"),
                status=status,
                rate_card_source=str(payload.get("rate_card_source") or "none"),
            )
        )

    items.sort(key=lambda item: (item.cost_usd or 0.0, item.input_tokens), reverse=True)

    unique_accuracy_reasons = list(dict.fromkeys(accuracy_reasons))
    if not items:
        accuracy_status = "no_usage"
    elif unpriced and priced:
        accuracy_status = "partial"
    elif unpriced:
        accuracy_status = "unpriced"
    elif "unverified_override" in accuracy_statuses:
        accuracy_status = "unverified_override"
    elif any(status != "exact" for status in accuracy_statuses):
        accuracy_status = "conditional_estimate"
    else:
        accuracy_status = "exact"

    notes: list[str] = []
    if unpriced:
        notes.append(
            f"{unpriced} model(s) have no verified rate in card {_RATE_CARD_VERSION}; "
            f"their {unpriced_tokens:,} token(s) are excluded from the total rather than counted as zero."
        )
    if "aggregate_lost_request_pricing_conditions" in unique_accuracy_reasons:
        notes.append(
            "Request-level pricing conditions are not preserved in the 30-day aggregate; "
            "calculated amounts remain conditional estimates."
        )
    elif estimated:
        notes.append(
            f"{estimated} model(s) use conditional, family, or unverified pricing — treat as an estimate."
        )

    return DashboardUsageModelCost30d(
        rate_card_version=_RATE_CARD_VERSION,
        items=items,
        total_cost_usd=round(total_cost, 6),
        display_total_cost_usd=_format_usd(total_cost) if priced else None,
        priced_models=priced,
        estimated_models=estimated,
        unpriced_models=unpriced,
        unpriced_tokens=unpriced_tokens,
        notes=notes,

        accuracy_status=accuracy_status,
        accuracy_reasons=unique_accuracy_reasons,
    )


def _client_bucket_from_metadata(metadata: Any) -> str:
    bucket = classify_request_analytics_client(metadata if isinstance(metadata, dict) else None)
    return bucket if bucket in ANALYTICS_CLIENT_BUCKETS else "unknown"


def _serialize_client_bucket_values(counter: dict[str, int] | Counter[str]) -> list[DashboardUsageClientBucketValue]:
    return [
        DashboardUsageClientBucketValue(client=bucket, value=int(counter.get(bucket, 0)))
        for bucket in ANALYTICS_CLIENT_BUCKETS
    ]


def _empty_client_counter() -> dict[str, int]:
    return {bucket: 0 for bucket in ANALYTICS_CLIENT_BUCKETS}


def _build_day_bucket_sql(*, dialect: str, column: str) -> str:
    if dialect == "sqlite":
        return f"date({column})"
    return f"to_char(({column} AT TIME ZONE 'UTC')::date, 'YYYY-MM-DD')"


def _build_hour_bucket_sql(*, dialect: str, column: str) -> str:
    if dialect == "sqlite":
        return f"strftime('%Y-%m-%dT%H:00:00Z', {column})"
    return f"to_char(date_trunc('hour', {column} AT TIME ZONE 'UTC'), 'YYYY-MM-DD\"T\"HH24:00:00\"Z\"')"


def _build_cache_metric_reported_sql(*, column: str, dialect: str = "postgresql") -> str:
    """Did the provider report a cache field at all (regardless of its value)?

    Structural key lookup, not a substring scan of the serialized blob. The previous
    `CAST(... AS TEXT) LIKE '%cached_tokens%'` form would also match the literal text
    appearing anywhere inside the payload (echoed prompts, nested provider debug
    dumps), and reading the whole blob cost 15.1 s per dashboard load on the live
    database. Verified against live data: this predicate returns the identical row
    count (52,923 of 52,995) that the substring scan did.
    """

    if dialect == "sqlite":
        return " OR ".join(
            f"json_extract({column}, '$.{path}cached_tokens') IS NOT NULL"
            for path in ("", "totals.", "usage.")
        )
    return " OR ".join(
        [f"{column} ? 'cached_tokens'"]
        + [f"{column} -> '{parent}' ? 'cached_tokens'" for parent in ("totals", "usage")]
    )


def _build_ledger_turn_key_sql(*, dialect: str, alias: str = "tl") -> str:
    if dialect == "sqlite":
        return (
            f"(CAST({alias}.session_id AS TEXT) || ':' || "
            f"COALESCE(CAST({alias}.turn_index AS TEXT), CAST({alias}.message_id AS TEXT), "
            f"CAST({alias}.ledger_id AS TEXT)))"
        )
    return (
        f"concat({alias}.session_id::text, ':', "
        f"COALESCE({alias}.turn_index::text, {alias}.message_id::text, {alias}.ledger_id::text))"
    )


def _build_client_bucket_case_sql(*, dialect: str, column: str) -> str:
    if dialect == "sqlite":
        analytics_client = (
            f"lower(COALESCE(json_extract({column}, '$.analytics_client'), "
            f"json_extract({column}, '$.client'), json_extract({column}, '$.runtime_client'), ''))"
        )
        request_source = f"lower(COALESCE(json_extract({column}, '$.request_source'), json_extract({column}, '$.source'), ''))"
        request_platform = f"lower(COALESCE(json_extract({column}, '$.request_platform'), json_extract({column}, '$.platform'), ''))"
    else:
        analytics_client = (
            f"lower(COALESCE({column} ->> 'analytics_client', "
            f"{column} ->> 'client', {column} ->> 'runtime_client', ''))"
        )
        request_source = f"lower(COALESCE({column} ->> 'request_source', {column} ->> 'source', ''))"
        request_platform = f"lower(COALESCE({column} ->> 'request_platform', {column} ->> 'platform', ''))"
    metadata_text = f"CAST({column} AS TEXT)"
    return f"""
    CASE
      WHEN {analytics_client} IN ('desktop', 'cli', 'extension', 'cloud', 'automation', 'unknown') THEN {analytics_client}
      WHEN {analytics_client} IN ('app', 'desktop_app', 'electron', 'native_desktop') THEN 'desktop'
      WHEN {analytics_client} IN ('browser', 'cloud_web', 'studio_web', 'web') THEN 'cloud'
      WHEN {metadata_text} LIKE '%\"delegation\"%' THEN 'automation'
      WHEN {request_source} IN ('agent_delegate_tool', 'automation', 'api', 'cron', 'messenger_bridge', 'scheduler', 'service', 'trigger', 'trigger_input', 'webhook', 'worker') THEN 'automation'
      WHEN {request_source} IN ('cli', 'terminal') OR {request_source} LIKE '%cli%' THEN 'cli'
      WHEN {request_source} IN ('browser_extension', 'chrome_extension', 'extension', 'vscode_extension') OR {request_source} LIKE '%extension%' THEN 'extension'
      WHEN {request_source} IN ('desktop', 'electron') THEN 'desktop'
      WHEN {request_platform} = 'desktop' THEN 'desktop'
      WHEN {request_platform} = 'web' THEN 'cloud'
      WHEN {request_platform} = 'cli' THEN 'cli'
      WHEN {request_platform} = 'extension' THEN 'extension'
      ELSE 'unknown'
    END
    """.strip()


def _token_usage_has_cache_metric(token_usage: Any) -> bool:
    if not isinstance(token_usage, dict):
        return False
    if "cached_tokens" in token_usage:
        return True
    totals = token_usage.get("totals")
    if isinstance(totals, dict) and "cached_tokens" in totals:
        return True
    usage = token_usage.get("usage")
    if isinstance(usage, dict) and "cached_tokens" in usage:
        return True
    iterations = token_usage.get("iterations")
    if isinstance(iterations, list):
        for item in iterations:
            if _token_usage_has_cache_metric(item):
                return True
    return False


def _metadata_has_token_usage(metadata: Any) -> bool:
    return isinstance(metadata, dict) and isinstance(metadata.get("token_usage"), dict)


class DashboardMetricsService:
    """사용자 대시보드 집계 지표를 생성한다."""

    async def collect_metrics(
        self,
        db: AsyncSession,
        current_user: User,
        *,
        include_usage: bool = False,
        include_usage_details: bool = False,
    ) -> DashboardMetricsResponse:
        started_at = perf_counter()
        now_utc = get_utc_now().astimezone(UTC)
        user_id = current_user.user_id

        phase_started_at = perf_counter()
        (
            ai_instances_total,
            processors_total,
            processor_type_distribution,
        ) = await self._collect_ai_resources(db, user_id)
        ai_resources_ms = (perf_counter() - phase_started_at) * 1000.0

        phase_started_at = perf_counter()
        api_keys_total, api_keys_active, api_key_total_usage = await self._collect_api_key_resources(db, user_id)
        api_keys_ms = (perf_counter() - phase_started_at) * 1000.0

        phase_started_at = perf_counter()
        env_variables_total, env_secrets_total, env_plain_total = await self._collect_env_resources(db, user_id)
        env_ms = (perf_counter() - phase_started_at) * 1000.0

        # The activity and usage blocks share no state, and each is dominated by full
        # table passes, so running them one after the other made the request cost their
        # sum. Each gets its own session because one AsyncSession cannot serve two
        # concurrent operations; SQLite keeps the request session and stays sequential.
        phase_started_at = perf_counter()
        engine = db.bind
        can_parallelize = engine is not None and engine.dialect.name != "sqlite"

        async def collect_usage(session: AsyncSession) -> DashboardUsageMetrics:
            if not include_usage:
                return self._build_empty_usage_metrics()
            return await self._collect_usage_metrics(
                session,
                user_id,
                now_utc,
                include_details=include_usage_details,
            )

        if can_parallelize:
            async with AsyncSession(bind=engine, expire_on_commit=False) as activity_session:
                activity_metrics, usage_metrics = await asyncio.gather(
                    self._collect_activity_metrics(activity_session, user_id, now_utc),
                    collect_usage(db),
                )
        else:
            activity_metrics = await self._collect_activity_metrics(db, user_id, now_utc)
            usage_metrics = await collect_usage(db)
        # One timing for both, because they overlap — reporting them separately would
        # imply a serial cost that no longer exists.
        activity_and_usage_ms = (perf_counter() - phase_started_at) * 1000.0

        phase_started_at = perf_counter()
        journey_metrics = self._build_journey_metrics(current_user, now_utc)
        journey_ms = (perf_counter() - phase_started_at) * 1000.0

        response = DashboardMetricsResponse(
            generated_at=now_utc,
            journey=journey_metrics,
            activity=activity_metrics,
            resources=DashboardResourceMetrics(
                ai_instances_total=ai_instances_total,
                processors_total=processors_total,
                processor_type_distribution=processor_type_distribution,
                api_keys_total=api_keys_total,
                api_keys_active=api_keys_active,
                api_key_total_usage=api_key_total_usage,
                env_variables_total=env_variables_total,
                env_secrets_total=env_secrets_total,
                env_plain_total=env_plain_total,
            ),
            usage=usage_metrics,
        )
        total_ms = (perf_counter() - started_at) * 1000.0
        logger.info(
            "[DashboardMetrics] collect_metrics_complete user_id=%s include_usage=%s include_usage_details=%s ai_resources_ms=%.2f api_keys_ms=%.2f env_ms=%.2f activity_and_usage_ms=%.2f journey_ms=%.2f total_ms=%.2f messages_30d=%s turns_30d=%s",
            user_id,
            include_usage,
            include_usage_details,
            ai_resources_ms,
            api_keys_ms,
            env_ms,
            activity_and_usage_ms,
            journey_ms,
            total_ms,
            activity_metrics.messages_30d,
            usage_metrics.totals.turns_30d,
        )
        return response

    async def _collect_ai_resources(
        self,
        db: AsyncSession,
        user_id: UUID,
    ) -> tuple[int, int, list[DashboardDistributionItem]]:
        ai_count_stmt = select(func.count(AIInstance.ai_instance_id)).where(AIInstance.user_id == user_id)
        processor_count_stmt = select(func.count(ProcessorUnit.processor_id)).where(ProcessorUnit.user_id == user_id)
        processor_dist_stmt = (
            select(ProcessorUnit.processor_type, func.count(ProcessorUnit.processor_id))
            .where(ProcessorUnit.user_id == user_id)
            .group_by(ProcessorUnit.processor_type)
        )

        ai_instances_total = await self._scalar_int(db, ai_count_stmt)
        processors_total = await self._scalar_int(db, processor_count_stmt)
        processor_dist_rows = (await db.execute(processor_dist_stmt)).all()

        processor_distribution = [
            DashboardDistributionItem(label=(row[0] or "unknown"), count=int(row[1] or 0))
            for row in processor_dist_rows
        ]
        processor_distribution.sort(key=lambda item: (-item.count, item.label))
        return ai_instances_total, processors_total, processor_distribution

    async def _collect_api_key_resources(self, db: AsyncSession, user_id: UUID) -> tuple[int, int, int]:
        key_rows = (
            await db.execute(
                select(UserAPIKey.is_active, UserAPIKey.usage_count).where(UserAPIKey.user_id == user_id)
            )
        ).all()

        api_keys_total = len(key_rows)
        api_keys_active = sum(1 for is_active, _ in key_rows if is_active)
        api_key_total_usage = sum(int(usage_count or 0) for _, usage_count in key_rows)
        return api_keys_total, api_keys_active, api_key_total_usage

    async def _collect_env_resources(self, db: AsyncSession, user_id: UUID) -> tuple[int, int, int]:
        env_service = get_user_env_service()
        env_payload = await env_service.list_env(db=db, user_id=user_id, include_secrets=False)
        variables = env_payload.get("variables") or []

        env_variables_total = len(variables)
        env_secrets_total = sum(1 for item in variables if bool(item.get("is_secret")))
        env_plain_total = env_variables_total - env_secrets_total
        return env_variables_total, env_secrets_total, env_plain_total

    async def _collect_activity_metrics(
        self,
        db: AsyncSession,
        user_id: UUID,
        now_utc: datetime,
    ) -> DashboardActivityMetrics:
        started_at = perf_counter()
        ai_name_rows = (
            await db.execute(select(AIInstance.ai_instance_id, AIInstance.name).where(AIInstance.user_id == user_id))
        ).all()
        ai_name_map: dict[str, str] = {str(ai_id): name for ai_id, name in ai_name_rows if ai_id is not None}

        dialect = db.bind.dialect.name if db.bind is not None else "sqlite"
        bound_user_id = str(user_id) if dialect == "sqlite" else user_id
        day_bucket_sql = _build_day_bucket_sql(dialect=dialect, column="cm.timestamp")
        # Every window is a UTC calendar window ending today, so a "30d" count and a
        # 30-bucket chart describe the same rows. Bound per dialect so PostgreSQL does
        # not resolve the boundary against the server's local TimeZone.
        start_14_day = (now_utc - timedelta(days=13)).date()
        cutoff_30_db = _bind_cutoff(_day_window_start(now_utc, days=30), dialect=dialect)
        cutoff_7_db = _bind_cutoff(_day_window_start(now_utc, days=7), dialect=dialect)
        cutoff_14_db = _bind_cutoff(_day_window_start(now_utc, days=14), dialect=dialect)
        params = {
            "user_id": bound_user_id,
            "cutoff_30": cutoff_30_db,
            "cutoff_7": cutoff_7_db,
            "cutoff_14": cutoff_14_db,
        }

        # ONE pass for every scalar over the 30d message window. These were five
        # separate statements (messages, processing time, sessions_30d, sessions_7d,
        # active_days) that each re-scanned the same rows: measured on live data at
        # 624 + 1,056 + 1,712 + ~1,000 ms against 2,653 ms for the merged pass.
        # The two GROUP BYs cannot fold in, so they run concurrently instead.
        merged_sql = f"""
            SELECT COUNT(*) AS messages_30d,
                   COALESCE(SUM(CASE WHEN cm.timestamp >= :cutoff_7 THEN 1 ELSE 0 END), 0) AS messages_7d,
                   COUNT(DISTINCT cm.session_id) AS sessions_30d,
                   COUNT(DISTINCT CASE WHEN cm.timestamp >= :cutoff_7 THEN cm.session_id END) AS sessions_7d,
                   COUNT(DISTINCT {day_bucket_sql}) AS active_days_30d,
                   AVG(
                       CASE
                           WHEN cm.sender_type IN ('assistant', 'ai')
                            AND cm.processing_time_ms IS NOT NULL
                            AND cm.processing_time_ms >= 0
                           THEN cm.processing_time_ms
                       END
                   ) AS avg_processing_time_ms_30d,
                   COUNT(
                       CASE
                           WHEN cm.sender_type IN ('assistant', 'ai')
                            AND cm.processing_time_ms IS NOT NULL
                            AND cm.processing_time_ms >= 0
                           THEN 1
                       END
                   ) AS processing_time_sample_rows_30d
            FROM chat_messages cm
            WHERE cm.user_id = :user_id
              AND cm.timestamp >= :cutoff_30
        """
        daily_messages_sql = f"""
            SELECT {day_bucket_sql} AS bucket_day,
                   COUNT(*) AS message_count
            FROM chat_messages cm
            WHERE cm.user_id = :user_id
              AND cm.timestamp >= :cutoff_14
            GROUP BY 1
        """
        ai_activity_sql = """
            SELECT cm.ai_instance_id AS ai_instance_id,
                   COUNT(*) AS message_count,
                   COUNT(DISTINCT cm.session_id) AS session_count
            FROM chat_messages cm
            WHERE cm.user_id = :user_id
              AND cm.timestamp >= :cutoff_30
              AND cm.ai_instance_id IS NOT NULL
            GROUP BY cm.ai_instance_id
        """
        gathered = await self._gather_rows(
            db,
            [
                ("merged", merged_sql, params),
                ("daily_messages", daily_messages_sql, params),
                ("ai_activity", ai_activity_sql, params),
            ],
        )

        merged_row = gathered["merged"][0] if gathered["merged"] else {}
        messages_30d = int(merged_row.get("messages_30d") or 0)
        messages_7d = int(merged_row.get("messages_7d") or 0)
        sessions_30d = int(merged_row.get("sessions_30d") or 0)
        sessions_7d = int(merged_row.get("sessions_7d") or 0)
        active_days_30d = int(merged_row.get("active_days_30d") or 0)
        # Scoped to model responses on purpose: `tool` rows also carry a
        # processing_time_ms (measured: 2 rows averaging 1,499,661 ms) and mixing a tool
        # runtime into a response-time average distorts it without adding signal. The
        # sample size travels with the value so no caller can present a mean over a
        # handful of rows as a whole-window measurement.
        avg_processing_time_raw = merged_row.get("avg_processing_time_ms_30d")
        avg_processing_time_ms_30d = (
            int(round(float(avg_processing_time_raw))) if avg_processing_time_raw is not None else None
        )
        processing_time_sample_rows_30d = int(merged_row.get("processing_time_sample_rows_30d") or 0)

        daily_messages_counter: dict[date, int] = {
            (start_14_day + timedelta(days=offset)): 0 for offset in range(14)
        }
        for row in gathered["daily_messages"]:
            bucket_day_raw = row.get("bucket_day")
            if not bucket_day_raw:
                continue
            bucket_day = date.fromisoformat(str(bucket_day_raw))
            if bucket_day in daily_messages_counter:
                daily_messages_counter[bucket_day] = int(row.get("message_count") or 0)

        ai_activity_rows = gathered["ai_activity"]
        top_ais: list[DashboardTopAIMetrics] = []
        ranked_ai_rows = sorted(
            ai_activity_rows,
            key=lambda row: (-int(row.get("message_count") or 0), str(row.get("ai_instance_id") or "")),
        )
        for row in ranked_ai_rows:
            raw_ai_id = row.get("ai_instance_id")
            if raw_ai_id is None:
                continue
            ai_id = raw_ai_id if isinstance(raw_ai_id, UUID) else UUID(str(raw_ai_id))
            message_count = int(row.get("message_count") or 0)
            session_count = int(row.get("session_count") or 0)
            share_ratio = float(message_count / messages_30d) if messages_30d > 0 else 0.0
            top_ais.append(
                DashboardTopAIMetrics(
                    ai_instance_id=ai_id,
                    name=ai_name_map.get(str(ai_id), "Unknown AI"),
                    message_count=message_count,
                    session_count=session_count,
                    share_ratio=share_ratio,
                )
            )
        top_ai = top_ais[0] if top_ais else None

        result = DashboardActivityMetrics(
            messages_7d=messages_7d,
            messages_30d=messages_30d,
            sessions_7d=sessions_7d,
            sessions_30d=sessions_30d,
            active_days_30d=active_days_30d,
            avg_processing_time_ms_30d=avg_processing_time_ms_30d,
            processing_time_sample_rows_30d=processing_time_sample_rows_30d,
            daily_messages_14d=_sorted_daily_points(daily_messages_counter),
            top_ai=top_ai,
            top_ais=top_ais,
        )
        total_ms = (perf_counter() - started_at) * 1000.0
        logger.info(
            "[DashboardMetrics] activity_metrics_complete user_id=%s total_ms=%.2f messages_30d=%s sessions_30d=%s active_days_30d=%s top_ai_count=%s",
            user_id,
            total_ms,
            result.messages_30d,
            result.sessions_30d,
            result.active_days_30d,
            len(result.top_ais),
        )
        return result

    async def _collect_usage_metrics(
        self,
        db: AsyncSession,
        user_id: UUID,
        now_utc: datetime,
        *,
        include_details: bool = True,
    ) -> DashboardUsageMetrics:
        started_at = perf_counter()
        day_buckets = _build_day_buckets(now_utc, days=USAGE_WINDOW_DAYS)
        hour_buckets = _build_hour_buckets(now_utc, hours=USAGE_HOURLY_WINDOW_HOURS)
        dialect = db.bind.dialect.name if db.bind is not None else "sqlite"
        bound_user_id = str(user_id) if dialect == "sqlite" else user_id
        # Row filters open exactly where the first rendered bucket opens, so every
        # headline total equals the sum of its own chart instead of exceeding it by
        # the partial day a rolling cutoff drags in.
        cutoff_30_db = _bind_cutoff(_day_window_start(now_utc, days=USAGE_WINDOW_DAYS), dialect=dialect)
        params_30d = {
            "user_id": bound_user_id,
            "cutoff": cutoff_30_db,
            "rules_version": ANALYTICS_PROJECTION_RULES_VERSION,
        }
        cutoff_24_db = _bind_cutoff(
            _hour_window_start(now_utc, hours=USAGE_HOURLY_WINDOW_HOURS), dialect=dialect
        )
        params_24h = {
            "user_id": bound_user_id,
            "cutoff": cutoff_24_db,
            "rules_version": ANALYTICS_PROJECTION_RULES_VERSION,
        }
        turn_day_bucket_sql = _build_day_bucket_sql(dialect=dialect, column="cm.timestamp")
        thread_day_bucket_sql = _build_day_bucket_sql(dialect=dialect, column="cs.created_at")
        token_day_bucket_sql = _build_day_bucket_sql(dialect=dialect, column="tl.created_at")
        token_hour_bucket_sql = _build_hour_bucket_sql(dialect=dialect, column="tl.created_at")
        client_bucket_case_sql = _build_client_bucket_case_sql(dialect=dialect, column="cm.message_metadata")
        cache_metric_reported_sql = _build_cache_metric_reported_sql(
            column="tl.token_usage", dialect=dialect
        )
        ledger_turn_key_sql = _build_ledger_turn_key_sql(dialect=dialect, alias="tl")
        bounded_cached_tokens_sql = build_bounded_cached_tokens_sql(dialect=dialect, alias="tl")
        ledger_reconciliation_projected_sql = build_ledger_reconciliation_sql(
            dialect=dialect, column="cm.message_metadata", use_projection=True
        )
        ledger_reconciliation_derived_sql = build_ledger_reconciliation_sql(
            dialect=dialect, column="cm.message_metadata", use_projection=False
        )
        # `sender_type='user'` is protocol shape, not authorship: the runtime persists
        # compaction context, worker results, and continuation wakes on the same role.
        # Turn counts and client attribution both use only genuinely requested rows.
        turn_condition_sql = build_conversation_turn_condition_sql(
            dialect=dialect, column="cm.message_metadata"
        )
        threads_total_sql = "SELECT COUNT(*) AS value FROM chat_sessions cs WHERE cs.user_id = :user_id"
        threads_30d_sql = (
            "SELECT COUNT(*) AS value FROM chat_sessions cs "
            "WHERE cs.user_id = :user_id AND cs.created_at >= :cutoff"
        )
        stale_projection_sql = build_analytics_projection_stale_sql(dialect=dialect, alias="cm")
        # Reads the materialized classification and counts rows whose projection was
        # written under other rules IN THE SAME PASS, so a stale row can never be
        # believed: a non-zero `stale_projection_rows` discards this answer and the
        # derived form below is used instead. Deriving unconditionally re-detoasted every
        # user row's metadata on every load — measured 2,132 ms against 3.4 ms here.
        turns_total_projected_sql = f"""
            SELECT COALESCE(SUM(CASE WHEN cm.is_conversation_turn THEN 1 ELSE 0 END), 0) AS value,
                   COALESCE(SUM({stale_projection_sql}), 0) AS stale_projection_rows
            FROM chat_messages cm
            WHERE cm.user_id = :user_id
              AND cm.sender_type = 'user'
        """
        turns_total_derived_sql = f"""
            SELECT COUNT(*) AS value, 0 AS stale_projection_rows
            FROM chat_messages cm
            WHERE cm.user_id = :user_id
              AND cm.sender_type = 'user'
              AND {turn_condition_sql}
        """

        # MATERIALIZED forces PostgreSQL to evaluate the jsonb predicates once even
        # though three branches reference the CTE; SQLite has no such hint.
        classified_cte = "classified AS" if dialect == "sqlite" else "classified AS MATERIALIZED"
        session_id_text = (
            "CAST(session_id AS TEXT)" if dialect == "sqlite" else "session_id::text"
        )

        # ---- one concurrent dispatch for every independent aggregate ----------
        # Each of these is a full pass over a large table; awaiting them one at a time
        # made the usage block cost their SUM. They share no state, so they are issued
        # together and the block now costs roughly the slowest one.
        def _build_user_row_facts_sql(*, projected: bool) -> str:
            """The window's user-row facts, from the projection or from metadata.

            Same shape either way, plus a `stale_projection` fact so the caller learns in
            the SAME result whether the projected values may be trusted. Derived costs a
            full TOAST decompress per row (measured 2,487 ms); projected reads small
            columns out of a covering index (5.6 ms).
            """

            if projected:
                is_turn_expr = "CASE WHEN cm.is_conversation_turn THEN 1 ELSE 0 END"
                client_expr = "COALESCE(cm.analytics_client, 'unknown')"
            else:
                is_turn_expr = f"CASE WHEN {turn_condition_sql} THEN 1 ELSE 0 END"
                client_expr = client_bucket_case_sql
            return f"""
            WITH {classified_cte} (
                SELECT
                    cm.session_id AS session_id,
                    {turn_day_bucket_sql} AS bucket_day,
                    {client_expr} AS client_bucket,
                    {is_turn_expr} AS is_turn,
                    {stale_projection_sql} AS stale_projection,
                    cm.timestamp AS row_timestamp,
                    COALESCE(cm.message_order, 0) AS row_order
                FROM chat_messages cm
                WHERE cm.user_id = :user_id
                  AND cm.sender_type = 'user'
                  AND cm.timestamp >= :cutoff
            ),
            first_known_client AS (
                SELECT session_id,
                       client_bucket,
                       ROW_NUMBER() OVER (
                           PARTITION BY session_id
                           ORDER BY row_timestamp ASC, row_order ASC
                       ) AS rn
                FROM classified
                WHERE is_turn = 1
                  AND client_bucket <> 'unknown'
            )
            SELECT 'turn_day' AS fact_kind,
                   bucket_day AS key_a,
                   client_bucket AS key_b,
                   COUNT(*) AS fact_count
            FROM classified
            WHERE is_turn = 1
            GROUP BY 1, 2, 3
            UNION ALL
            SELECT 'runtime_authored', '', '', COUNT(*)
            FROM classified
            WHERE is_turn = 0
            UNION ALL
            SELECT 'stale_projection', '', '', COALESCE(SUM(stale_projection), 0)
            FROM classified
            UNION ALL
            SELECT 'session_client', {session_id_text}, client_bucket, 1
            FROM first_known_client
            WHERE rn = 1
            UNION ALL
            SELECT 'session_turn', {session_id_text}, '', COUNT(*)
            FROM classified
            WHERE is_turn = 1
            GROUP BY session_id
            """

        thread_rows_sql = f"""
            SELECT {thread_day_bucket_sql} AS bucket_day,
                   {"CAST(cs.session_id AS TEXT)" if dialect == "sqlite" else "cs.session_id::text"} AS session_key
            FROM chat_sessions cs
            WHERE cs.user_id = :user_id
              AND cs.created_at >= :cutoff
            """
        cache_summary_row_sql = f"""
            SELECT COUNT(*) AS ledger_rows_30d,
                   COALESCE(SUM(tl.input_tokens), 0) AS cache_input_tokens,
                   COALESCE(SUM(tl.output_tokens), 0) AS window_output_tokens,
                   COALESCE(SUM(tl.reasoning_tokens), 0) AS window_reasoning_tokens,
                   COALESCE(SUM({bounded_cached_tokens_sql}), 0) AS cache_cached_tokens,
                   COUNT(DISTINCT CASE WHEN {bounded_cached_tokens_sql} > 0 THEN {ledger_turn_key_sql} END) AS cached_turns,
                   COALESCE(SUM(CASE WHEN {bounded_cached_tokens_sql} > 0 THEN 1 ELSE 0 END), 0) AS cached_positive_rows
            FROM token_ledger tl
            WHERE tl.user_id = :user_id
              AND tl.created_at >= :cutoff
            """
        daily_token_rows_sql = f"""
            SELECT {token_day_bucket_sql} AS bucket_day,
                   COALESCE(SUM(tl.input_tokens), 0) AS input_tokens,
                   COALESCE(SUM(tl.output_tokens), 0) AS output_tokens,
                   COALESCE(SUM({bounded_cached_tokens_sql}), 0) AS cached_tokens,
                   COALESCE(SUM(tl.reasoning_tokens), 0) AS reasoning_tokens
            FROM token_ledger tl
            WHERE tl.user_id = :user_id
              AND tl.created_at >= :cutoff
            GROUP BY 1
            """
        hourly_token_rows_sql = f"""
            SELECT {token_hour_bucket_sql} AS bucket_hour,
                   COALESCE(SUM(tl.input_tokens), 0) AS input_tokens,
                   COALESCE(SUM(tl.output_tokens), 0) AS output_tokens,
                   COALESCE(SUM({bounded_cached_tokens_sql}), 0) AS cached_tokens,
                   COALESCE(SUM(tl.reasoning_tokens), 0) AS reasoning_tokens
            FROM token_ledger tl
            WHERE tl.user_id = :user_id
              AND tl.created_at >= :cutoff
            GROUP BY 1
            """

        _usage_jobs: list[tuple[str, str, dict[str, Any]]] = [
            ("threads_total", threads_total_sql, params_30d),
            ("threads_30d", threads_30d_sql, params_30d),
            ("turns_total", turns_total_projected_sql, params_30d),
            ("user_row_facts", _build_user_row_facts_sql(projected=True), params_30d),
            ("thread_rows", thread_rows_sql, params_30d),
            ("cache_summary_row", cache_summary_row_sql, params_30d),
        ]
        if include_details:
            # Ledger grace window: an entry written shortly before the message window
            # can still legitimately account for a message inside it. Unbounded
            # (all-time) would inflate the ledger side without limit and mask a real
            # recording outage.
            reconciliation_params = {
                **params_30d,
                "ledger_cutoff": _bind_cutoff(
                    _day_window_start(
                        now_utc, days=USAGE_WINDOW_DAYS + LEDGER_RECONCILIATION_GRACE_DAYS
                    ),
                    dialect=dialect,
                ),
            }
            _usage_jobs.extend(
                [
                    ("reconciliation", ledger_reconciliation_projected_sql, reconciliation_params),
                    ("daily_token_rows", daily_token_rows_sql, params_30d),
                    ("hourly_token_rows", hourly_token_rows_sql, params_24h),
                    (
                        "ledger_model_rows",
                        build_ledger_model_usage_sql(dialect=dialect),
                        {
                            **params_30d,
                            "pricing_rules_version": TOKEN_LEDGER_PRICING_RULES_VERSION,
                        },
                    ),
                ]
            )
        _usage_rows = await self._gather_rows(db, _usage_jobs)

        # The projection is a cache of a derivation, so it is only used when it proves
        # itself current. Each projected statement returns the number of rows whose
        # projection was written under other rules; any of them being non-zero means the
        # backfill has not caught up (or the vocabulary just changed) and the affected
        # answers are re-derived from metadata. Correctness therefore never depends on
        # backfill completeness — only speed does.
        stale_projection_rows = _projection_staleness(_usage_rows)
        if stale_projection_rows > 0:
            logger.info(
                "[DashboardMetrics] analytics_projection_stale user_id=%s stale_rows=%s "
                "rules_version=%s falling_back_to_metadata_derivation=true",
                user_id,
                stale_projection_rows,
                ANALYTICS_PROJECTION_RULES_VERSION,
            )
            _fallback_jobs: list[tuple[str, str, dict[str, Any]]] = [
                ("turns_total", turns_total_derived_sql, params_30d),
                ("user_row_facts", _build_user_row_facts_sql(projected=False), params_30d),
            ]
            if include_details:
                _fallback_jobs.append(
                    ("reconciliation", ledger_reconciliation_derived_sql, reconciliation_params)
                )
            _usage_rows.update(await self._gather_rows(db, _fallback_jobs))

        # Ledger-side projection staleness, read from the model rows already fetched:
        # rows the pricing layer had to price at the base rate because their stored
        # partition was not stamped under current rules. (The fallback refetch above
        # does not touch ledger_model_rows, so this is stable either way.)
        pricing_projection_stale_rows_30d = sum(
            int(row.get("long_context_stale_rows") or 0)
            for row in (_usage_rows.get("ledger_model_rows") or [])
        )

        def _scalar_from(rows: list[Any]) -> int:
            if not rows:
                return 0
            row = rows[0]
            value = row.get("value") if hasattr(row, "get") else None
            if value is None and hasattr(row, "values"):
                values = list(row.values())
                value = values[0] if values else None
            return int(value or 0)

        threads_total = _scalar_from(_usage_rows["threads_total"])
        threads_30d = _scalar_from(_usage_rows["threads_30d"])
        turns_total = _scalar_from(_usage_rows["turns_total"])

        # One pass over the window's user rows produces the turn count, the daily
        # turn buckets, the runtime-authored exclusion count, and each session's
        # first identified client. These were four separate statements, and every one
        # of them re-evaluated the same jsonb predicates over the same rows —
        # chat_messages carries ~13.5 GB of TOAST for message_metadata, so each pass
        # paid a full detoast (measured: 2.2 s + 2.0 s + 1.1 s + 1.1 s).
        # Deriving turns_30d from this scan also makes it structurally equal to the
        # sum of its own chart rather than equal by coincidence.
        user_row_facts = _usage_rows["user_row_facts"]

        daily_turns_counter: dict[date, Counter[str]] = {
            bucket_day: Counter(_empty_client_counter()) for bucket_day in day_buckets
        }
        turn_totals_by_client: Counter[str] = Counter(_empty_client_counter())
        session_client_map: dict[str, str] = {}
        sessions_with_turns: set[str] = set()
        turns_30d = 0
        runtime_authored_rows_30d = 0
        for row in user_row_facts:
            fact_kind = str(row.get("fact_kind") or "")
            fact_count = int(row.get("fact_count") or 0)
            if fact_kind == "runtime_authored":
                runtime_authored_rows_30d += fact_count
                continue
            if fact_kind == "session_client":
                session_key = str(row.get("key_a") or "")
                if session_key:
                    session_client_map[session_key] = str(row.get("key_b") or "unknown")
                continue
            if fact_kind == "stale_projection":
                # Consumed by _projection_staleness before this loop runs.
                continue
            if fact_kind == "session_turn":
                session_key = str(row.get("key_a") or "")
                if session_key:
                    sessions_with_turns.add(session_key)
                continue
            bucket_day_raw = row.get("key_a")
            if not bucket_day_raw:
                continue
            client_bucket = str(row.get("key_b") or "unknown")
            turns_30d += fact_count
            bucket_day = date.fromisoformat(str(bucket_day_raw))
            if bucket_day in daily_turns_counter:
                daily_turns_counter[bucket_day][client_bucket] += fact_count
            turn_totals_by_client[client_bucket] += fact_count

        daily_threads_counter: dict[date, Counter[str]] = {
            bucket_day: Counter(_empty_client_counter()) for bucket_day in day_buckets
        }
        thread_totals_by_client: Counter[str] = Counter(_empty_client_counter())
        # Threads are attributed to the client of their first identified turn; sessions
        # whose turns never carried a client stay 'unknown' rather than being dropped.
        thread_rows = _usage_rows["thread_rows"]
        # A thread lands in 'unknown' for two very different reasons: its turns carried
        # no readable client, or it produced no countable turn at all (empty session,
        # assistant-only session, runtime-authored rows only). Counting the second kind
        # is what let the Unknown row report more threads than turns, contradicting the
        # "share of turns whose client could not be identified" definition next to it.
        threads_without_turn_30d = 0
        for row in thread_rows:
            bucket_day_raw = row.get("bucket_day")
            if not bucket_day_raw:
                continue
            session_key = str(row.get("session_key") or "")
            if session_key not in sessions_with_turns:
                threads_without_turn_30d += 1
            client_bucket = session_client_map.get(session_key, "unknown")
            bucket_day = date.fromisoformat(str(bucket_day_raw))
            if bucket_day in daily_threads_counter:
                daily_threads_counter[bucket_day][client_bucket] += 1
            thread_totals_by_client[client_bucket] += 1

        hourly_token_totals: dict[datetime, dict[str, int]] = {
            bucket_hour: {
                "input_tokens": 0,
                "output_tokens": 0,
                "cached_tokens": 0,
                "reasoning_tokens": 0,
            }
            for bucket_hour in hour_buckets
        }
        daily_token_totals: dict[date, dict[str, int]] = {
            bucket_day: {
                "input_tokens": 0,
                "output_tokens": 0,
                "cached_tokens": 0,
                "reasoning_tokens": 0,
            }
            for bucket_day in day_buckets
        }

        assistant_rows_30d = 0
        witnessed_usage_rows_30d = 0
        witnessed_input_tokens_30d = 0
        witnessed_output_tokens_30d = 0
        unreconciled_input_tokens_30d = 0
        unreconciled_output_tokens_30d = 0
        unreconciled_sessions_30d = 0
        ledger_rows_30d = 0
        cache_input_tokens = 0
        window_output_tokens = 0
        window_reasoning_tokens = 0
        cache_cached_tokens = 0
        cached_turns = 0
        cache_observed = False
        cache_reported_rows = 0

        # Column-only aggregate: no jsonb column is touched, so nothing detoasts, and the
        # whole statement measures ~200 ms on the live database. It therefore runs in
        # BOTH modes — `totals_30d` used to be assigned only under include_details, so
        # every summary-mode consumer (Settings -> Profile's token tile) could render
        # nothing but a literal 0. The same row also feeds the cache panel, so the hero
        # tiles and the panel share ONE source instead of two derived numbers.
        cache_summary_row = _usage_rows["cache_summary_row"][0] if _usage_rows["cache_summary_row"] else {}
        window_ledger_rows = int(cache_summary_row.get("ledger_rows_30d") or 0)
        window_input_tokens = int(cache_summary_row.get("cache_input_tokens") or 0)
        window_output_tokens = int(cache_summary_row.get("window_output_tokens") or 0)
        window_reasoning_tokens = int(cache_summary_row.get("window_reasoning_tokens") or 0)
        window_cached_tokens = int(cache_summary_row.get("cache_cached_tokens") or 0)
        # cached_turns is counted on the ledger's own turn-key axis; it is not
        # comparable to user turns, so it is reported raw rather than clamped.
        window_cached_turns = int(cache_summary_row.get("cached_turns") or 0)
        cached_positive_rows = int(cache_summary_row.get("cached_positive_rows") or 0)
        if include_details:
            # cache_health and data_quality are a detail-mode judgement. Only the token
            # window totals are published in summary mode; leaving these at zero keeps
            # each block wholly measured or wholly absent, never half of each.
            ledger_rows_30d = window_ledger_rows
            cache_input_tokens = window_input_tokens
            cache_cached_tokens = window_cached_tokens
            cached_turns = window_cached_turns
        # A positive cached_tokens value can only come from a reported cache field,
        # so those rows are proof of cache telemetry without reading the blob
        # (verified on live data: 0 rows have cached_tokens > 0 without the nested
        # key). The blob scan is therefore only needed to tell "provider reported
        # zero reuse" apart from "provider never reported cache metrics" — the one
        # case the cheap signal cannot decide. Reading it unconditionally cost
        # 15.1 s of a 21 s usage block, because CAST(jsonb AS TEXT) detoasts and
        # re-serializes 1.3 GB of TOAST storage on every dashboard load.
        cache_reported_rows = cached_positive_rows if include_details else 0
        if include_details and cached_positive_rows <= 0 and window_ledger_rows > 0:
            cache_reported_rows = int(
                (
                    await db.execute(
                        text(
                            f"""
                            SELECT COALESCE(SUM(CASE WHEN {cache_metric_reported_sql} THEN 1 ELSE 0 END), 0)
                            FROM token_ledger tl
                            WHERE tl.user_id = :user_id
                              AND tl.created_at >= :cutoff
                            """
                        ),
                        params_30d,
                    )
                ).scalar()
                or 0
            )
        cache_observed = cache_reported_rows > 0

        if include_details:
            # Ledger completeness is measured on the TOKEN axis, not by matching
            # message_ids: a turn's ledger entry is keyed to the anchor row of its
            # canonical transcript block, so row-level matching reports sibling
            # rows as uncovered even when their usage was recorded. Comparing
            # witnessed volume against ledger volume per session is immune to that
            # keying choice, and a shortfall is hard proof of unrecorded usage.
            reconciliation_row = _usage_rows["reconciliation"][0] if _usage_rows["reconciliation"] else {}
            # The assistant row count rides along with the reconciliation pass, which
            # already scans exactly this row set — one statement instead of two over the
            # same 232k rows.
            assistant_rows_30d = int(reconciliation_row.get("assistant_rows") or 0)
            witnessed_usage_rows_30d = int(reconciliation_row.get("witnessed_usage_rows") or 0)
            witnessed_input_tokens_30d = int(reconciliation_row.get("witnessed_input_tokens") or 0)
            witnessed_output_tokens_30d = int(reconciliation_row.get("witnessed_output_tokens") or 0)
            unreconciled_input_tokens_30d = int(reconciliation_row.get("unreconciled_input_tokens") or 0)
            unreconciled_output_tokens_30d = int(reconciliation_row.get("unreconciled_output_tokens") or 0)
            unreconciled_sessions_30d = int(reconciliation_row.get("unreconciled_sessions") or 0)

            daily_token_rows = _usage_rows["daily_token_rows"]
            for row in daily_token_rows:
                bucket_day_raw = row.get("bucket_day")
                if not bucket_day_raw:
                    continue
                bucket_day = date.fromisoformat(str(bucket_day_raw))
                if bucket_day not in daily_token_totals:
                    continue
                daily_token_totals[bucket_day]["input_tokens"] = int(row.get("input_tokens") or 0)
                daily_token_totals[bucket_day]["output_tokens"] = int(row.get("output_tokens") or 0)
                daily_token_totals[bucket_day]["cached_tokens"] = int(row.get("cached_tokens") or 0)
                daily_token_totals[bucket_day]["reasoning_tokens"] = int(row.get("reasoning_tokens") or 0)

            hourly_token_rows = _usage_rows["hourly_token_rows"]
            hour_bucket_map = {
                bucket_hour.isoformat().replace("+00:00", "Z"): bucket_hour for bucket_hour in hour_buckets
            }
            for row in hourly_token_rows:
                bucket_hour = hour_bucket_map.get(str(row.get("bucket_hour") or ""))
                if bucket_hour is None:
                    continue
                hourly_token_totals[bucket_hour]["input_tokens"] = int(row.get("input_tokens") or 0)
                hourly_token_totals[bucket_hour]["output_tokens"] = int(row.get("output_tokens") or 0)
                hourly_token_totals[bucket_hour]["cached_tokens"] = int(row.get("cached_tokens") or 0)
                hourly_token_totals[bucket_hour]["reasoning_tokens"] = int(row.get("reasoning_tokens") or 0)



        # cached_tokens is the true cache-read count (not clamped to input). For
        # additive-cache providers (Anthropic) it can exceed input_tokens, so cap
        # the displayed hit-ratio at 1.0 for a bounded, sane percentage.
        cached_ratio = min(round((cache_cached_tokens / cache_input_tokens), 4), 1.0) if cache_input_tokens > 0 else 0.0
        # Reconciled share of the witnessed volume, or None when there is nothing
        # to witness. An empty sample must NOT render as 1.0 — "no data" and
        # "everything accounted for" are different statements, and collapsing
        # them prints a green 100% next to a zero-row sample.
        ledger_reconciliation_ratio = (
            round(
                1.0 - (unreconciled_input_tokens_30d / witnessed_input_tokens_30d),
                4,
            )
            if witnessed_input_tokens_30d > 0
            else None
        )
        unknown_client_ratio = round((turn_totals_by_client.get("unknown", 0) / turns_30d), 4) if turns_30d > 0 else 0.0
        cache_status, cache_note = self._build_cache_health_status(
            include_details=include_details,
            assistant_rows=assistant_rows_30d,
            ledger_rows=ledger_rows_30d,
            input_tokens=cache_input_tokens,
            cached_tokens=cache_cached_tokens,
            cached_ratio=cached_ratio,
            cached_turns=cached_turns,
            cache_observed=cache_observed,
            cache_reported_rows=cache_reported_rows,
            unreconciled_input_tokens_30d=unreconciled_input_tokens_30d,
            witnessed_input_tokens_30d=witnessed_input_tokens_30d,
        )
        data_quality_notes = self._build_usage_data_quality_notes(
            assistant_rows_30d=assistant_rows_30d,
            ledger_rows_30d=ledger_rows_30d,
            unreconciled_input_tokens_30d=unreconciled_input_tokens_30d,
            unreconciled_output_tokens_30d=unreconciled_output_tokens_30d,
            unreconciled_sessions_30d=unreconciled_sessions_30d,
            witnessed_usage_rows_30d=witnessed_usage_rows_30d,
            runtime_authored_rows_30d=runtime_authored_rows_30d,
            threads_without_turn_30d=threads_without_turn_30d,
            unknown_client_ratio_30d=unknown_client_ratio,
            cache_reported_rows_30d=cache_reported_rows,
            analytics_projection_stale_rows=stale_projection_rows,
            pricing_projection_stale_rows_30d=pricing_projection_stale_rows_30d,
            include_details=include_details,
        )
        self._log_usage_integrity_snapshot(
            user_id=user_id,
            assistant_rows_30d=assistant_rows_30d,
            ledger_rows_30d=ledger_rows_30d,
            witnessed_usage_rows_30d=witnessed_usage_rows_30d,
            unreconciled_input_tokens_30d=unreconciled_input_tokens_30d,
            unreconciled_sessions_30d=unreconciled_sessions_30d,
            runtime_authored_rows_30d=runtime_authored_rows_30d,
            unknown_client_ratio_30d=unknown_client_ratio,
            cache_reported_rows_30d=cache_reported_rows,
            include_details=include_details,
        )

        token_type_breakdown = DashboardUsageTokenTypeBreakdown(
            hourly_24h=[
                DashboardUsageTokenPoint(
                    bucket_start=bucket_hour.isoformat().replace("+00:00", "Z"),
                    input_tokens=hourly_token_totals[bucket_hour]["input_tokens"],
                    output_tokens=hourly_token_totals[bucket_hour]["output_tokens"],
                    cached_tokens=hourly_token_totals[bucket_hour]["cached_tokens"],
                    reasoning_tokens=hourly_token_totals[bucket_hour]["reasoning_tokens"],
                )
                for bucket_hour in hour_buckets
            ],
            daily_30d=[
                DashboardUsageTokenPoint(
                    bucket_start=datetime.combine(bucket_day, datetime.min.time(), tzinfo=UTC)
                    .isoformat()
                    .replace("+00:00", "Z"),
                    input_tokens=daily_token_totals[bucket_day]["input_tokens"],
                    output_tokens=daily_token_totals[bucket_day]["output_tokens"],
                    cached_tokens=daily_token_totals[bucket_day]["cached_tokens"],
                    reasoning_tokens=daily_token_totals[bucket_day]["reasoning_tokens"],
                )
                for bucket_day in day_buckets
            ],
            totals_30d=DashboardUsageTokenWindowTotals(
                input_tokens=window_input_tokens,
                output_tokens=window_output_tokens,
                cached_tokens=window_cached_tokens,
                reasoning_tokens=window_reasoning_tokens,
            ),
        )

        activity_by_client = DashboardUsageActivityByClient30d(
            daily_threads=[
                DashboardUsageClientDailyPoint(
                    date=bucket_day.isoformat(),
                    buckets=_serialize_client_bucket_values(daily_threads_counter[bucket_day]),
                )
                for bucket_day in day_buckets
            ],
            daily_turns=[
                DashboardUsageClientDailyPoint(
                    date=bucket_day.isoformat(),
                    buckets=_serialize_client_bucket_values(daily_turns_counter[bucket_day]),
                )
                for bucket_day in day_buckets
            ],
            totals=[
                DashboardUsageClientAggregate(
                    client=bucket,
                    threads_total=int(thread_totals_by_client.get(bucket, 0)),
                    turns_total=int(turn_totals_by_client.get(bucket, 0)),
                )
                for bucket in ANALYTICS_CLIENT_BUCKETS
            ],
        )

        result = DashboardUsageMetrics(
            totals=DashboardUsageTotals(
                threads_total=threads_total,
                turns_total=turns_total,
                threads_30d=threads_30d,
                turns_30d=turns_30d,
                avg_threads_per_day_30d=_round_daily_average(threads_30d),
                avg_turns_per_day_30d=_round_daily_average(turns_30d),
            ),
            token_type_breakdown=token_type_breakdown,
            activity_by_client_30d=activity_by_client,
            cache_health_30d=DashboardUsageCacheHealth30d(
                input_tokens=cache_input_tokens,
                cached_tokens=cache_cached_tokens,
                cached_ratio=cached_ratio,
                cached_turns=cached_turns,
                cache_observed=cache_observed,
                status=cache_status,
                note=cache_note,
            ),
            model_cost_30d=_build_model_cost_30d(_usage_rows.get("ledger_model_rows") or []),
            data_quality=DashboardUsageDataQuality(
                assistant_rows_30d=assistant_rows_30d,
                ledger_rows_30d=ledger_rows_30d,
                witnessed_usage_rows_30d=witnessed_usage_rows_30d,
                witnessed_input_tokens_30d=witnessed_input_tokens_30d,
                witnessed_output_tokens_30d=witnessed_output_tokens_30d,
                unreconciled_input_tokens_30d=unreconciled_input_tokens_30d,
                unreconciled_output_tokens_30d=unreconciled_output_tokens_30d,
                unreconciled_sessions_30d=unreconciled_sessions_30d,
                ledger_reconciliation_ratio_30d=ledger_reconciliation_ratio,
                runtime_authored_rows_30d=runtime_authored_rows_30d,
                threads_without_turn_30d=threads_without_turn_30d,
                unknown_client_ratio_30d=unknown_client_ratio,
                analytics_projection_stale_rows=stale_projection_rows,
                pricing_projection_stale_rows_30d=pricing_projection_stale_rows_30d,
                notes=data_quality_notes,
            ),
        )
        total_ms = (perf_counter() - started_at) * 1000.0
        logger.info(
            "[DashboardMetrics] usage_metrics_complete user_id=%s include_details=%s total_ms=%.2f turns_30d=%s threads_30d=%s ledger_rows_30d=%s witnessed_usage_rows_30d=%s hourly_points=%s daily_points=%s",
            user_id,
            include_details,
            total_ms,
            result.totals.turns_30d,
            result.totals.threads_30d,
            result.data_quality.ledger_rows_30d,
            result.data_quality.witnessed_usage_rows_30d,
            len(result.token_type_breakdown.hourly_24h),
            len(result.token_type_breakdown.daily_30d),
        )
        return result

    def _build_empty_usage_metrics(self) -> DashboardUsageMetrics:
        return DashboardUsageMetrics(
            totals=DashboardUsageTotals(),
            token_type_breakdown=DashboardUsageTokenTypeBreakdown(),
            activity_by_client_30d=DashboardUsageActivityByClient30d(),
            cache_health_30d=DashboardUsageCacheHealth30d(
                status="not_evaluated",
                note="Usage analytics are disabled until explicitly requested.",
            ),
            data_quality=DashboardUsageDataQuality(
                notes=["Usage analytics are disabled until explicitly requested."],
            ),
        )

    def _build_cache_health_status(
        self,
        *,
        include_details: bool = True,
        assistant_rows: int,
        ledger_rows: int,
        input_tokens: int,
        cached_tokens: int,
        cached_ratio: float,
        cached_turns: int,
        cache_observed: bool,
        cache_reported_rows: int,
        unreconciled_input_tokens_30d: int = 0,
        witnessed_input_tokens_30d: int = 0,
    ) -> tuple[str, str]:
        if not include_details:
            # The cache-specific checks did not run. Saying "providers did not report
            # cache metrics" here would assert the result of a test that was skipped.
            return (
                "not_evaluated",
                "Cache health was not evaluated: detailed token-ledger telemetry was not requested.",
            )
        if assistant_rows > 0 and ledger_rows <= 0:
            return "missing_telemetry", "Assistant turns exist, but no token ledger telemetry was recorded in the last 30 days."
        if ledger_rows <= 0 or input_tokens <= 0:
            return "missing_telemetry", "Token ledger telemetry is incomplete; cache health cannot be evaluated."
        if not cache_observed or cache_reported_rows <= 0:
            return "unknown", "Token usage was recorded, but cache-specific metrics were not reported by providers."
        # The cache sample is unrepresentative exactly when the ledger is missing
        # usage that assistant metadata can still prove was spent — cache ratios
        # then describe only the part that was recorded.
        if unreconciled_input_tokens_30d > 0:
            if cached_tokens <= 0 or cached_turns <= 0:
                return (
                    "partial_telemetry",
                    f"Cache metrics were reported, but {unreconciled_input_tokens_30d:,} witnessed input token(s) never reached the token ledger; no cached reuse was observed in that limited sample.",
                )
            return (
                "partial_telemetry",
                f"Cached tokens covered {cached_ratio * 100:.1f}% of input tokens, but {unreconciled_input_tokens_30d:,} of {witnessed_input_tokens_30d:,} witnessed input token(s) never reached the token ledger; treat this as a limited sample, not whole-usage cache health.",
            )
        if cached_tokens <= 0 or cached_turns <= 0:
            return "none", "Cache metrics were reported, but no cached token reuse was observed in the last 30 days."
        if cached_ratio >= CACHE_HEALTHY_RATIO_THRESHOLD:
            return (
                "healthy",
                f"Cached tokens covered {cached_ratio * 100:.1f}% of recent input tokens across {cached_turns} turn(s).",
            )
        return (
            "low",
            f"Cached tokens covered {cached_ratio * 100:.1f}% of recent input tokens across {cached_turns} turn(s).",
        )

    def _build_usage_data_quality_notes(
        self,
        *,
        assistant_rows_30d: int,
        ledger_rows_30d: int,
        unreconciled_input_tokens_30d: int,
        unreconciled_output_tokens_30d: int,
        unreconciled_sessions_30d: int,
        witnessed_usage_rows_30d: int,
        runtime_authored_rows_30d: int,
        threads_without_turn_30d: int,
        unknown_client_ratio_30d: float,
        cache_reported_rows_30d: int,
        analytics_projection_stale_rows: int = 0,
        pricing_projection_stale_rows_30d: int = 0,
        include_details: bool,
    ) -> list[str]:
        notes: list[str] = []
        # Projection staleness is disclosed in BOTH modes: the summary pass reads the
        # analytics projection too, and silence here is exactly how the last two
        # stale-projection incidents stayed invisible outside server logs.
        if analytics_projection_stale_rows > 0:
            notes.append(
                f"{analytics_projection_stale_rows:,} chat row(s) carried an analytics projection "
                "written under other rules; this load re-derived those answers from message "
                "metadata (correct, but up to 156x slower per row). The projection self-heal "
                "job re-stamps them automatically."
            )
        if pricing_projection_stale_rows_30d > 0:
            notes.append(
                f"{pricing_projection_stale_rows_30d:,} token-ledger row(s) in the 30d window "
                "carry a pricing projection from other rules; their tokens are priced at the "
                "base rate until the projection self-heal job re-stamps them."
            )
        if not include_details:
            notes.append("Detailed token-ledger usage telemetry loads on demand when the Usage tab is opened.")
            return notes
        if assistant_rows_30d > 0 and ledger_rows_30d <= 0:
            notes.append("Assistant turns exist, but token_ledger has no rows for the last 30 days.")
        if unreconciled_input_tokens_30d > 0 or unreconciled_output_tokens_30d > 0:
            notes.append(
                f"{unreconciled_input_tokens_30d:,} input and {unreconciled_output_tokens_30d:,} output token(s) "
                f"across {unreconciled_sessions_30d} session(s) are witnessed in assistant metadata but absent from "
                "token_ledger; token and cost totals under-report by at least that amount."
            )
        elif witnessed_usage_rows_30d > 0:
            notes.append(
                f"Token ledger reconciles with every token witnessed in assistant metadata "
                f"({witnessed_usage_rows_30d} sampled row(s)); no unrecorded usage was detected."
            )
        if ledger_rows_30d > 0 and cache_reported_rows_30d <= 0:
            notes.append("Token ledger rows exist, but providers did not report cache-specific telemetry.")
        if runtime_authored_rows_30d > 0:
            notes.append(
                f"{runtime_authored_rows_30d} user-role row(s) were authored by the runtime (compaction context, delivered task results, continuation wakes) and are excluded from turn counts."
            )
        if unknown_client_ratio_30d > 0:
            notes.append(f"Unknown client activity accounts for {unknown_client_ratio_30d * 100:.1f}% of turns in the last 30 days.")
        if threads_without_turn_30d > 0:
            notes.append(
                f"{threads_without_turn_30d} thread(s) created in the last 30 days produced no countable user turn "
                "and are attributed to the unknown client bucket for want of any turn to read."
            )
        if not notes:
            notes.append("Token aggregates are sourced from token_ledger; activity aggregates are sourced from chat/session tables.")
        return notes

    def _log_usage_integrity_snapshot(
        self,
        *,
        user_id: UUID,
        assistant_rows_30d: int,
        ledger_rows_30d: int,
        witnessed_usage_rows_30d: int,
        unreconciled_input_tokens_30d: int,
        unreconciled_sessions_30d: int,
        runtime_authored_rows_30d: int,
        unknown_client_ratio_30d: float,
        cache_reported_rows_30d: int,
        include_details: bool,
    ) -> None:
        if not include_details:
            logger.info(
                "[DashboardMetrics] usage_integrity_snapshot user_id=%s include_details=false summary_only=true",
                user_id,
            )
            return
        logger.info(
            "[DashboardMetrics] usage_integrity_snapshot user_id=%s assistant_rows_30d=%s ledger_rows_30d=%s "
            "witnessed_usage_rows_30d=%s unreconciled_input_tokens_30d=%s unreconciled_sessions_30d=%s "
            "runtime_authored_rows_30d=%s unknown_client_ratio_30d=%.4f cache_reported_rows_30d=%s",
            user_id,
            assistant_rows_30d,
            ledger_rows_30d,
            witnessed_usage_rows_30d,
            unreconciled_input_tokens_30d,
            unreconciled_sessions_30d,
            runtime_authored_rows_30d,
            unknown_client_ratio_30d,
            cache_reported_rows_30d,
        )
        if assistant_rows_30d > 0 and ledger_rows_30d <= 0:
            logger.warning(
                "[DashboardMetrics] usage_integrity_alert assistant_rows_present_without_ledger user_id=%s assistant_rows_30d=%s",
                user_id,
                assistant_rows_30d,
            )
        if unreconciled_input_tokens_30d > 0:
            logger.warning(
                "[DashboardMetrics] usage_integrity_alert unrecorded_usage_detected user_id=%s "
                "unreconciled_input_tokens_30d=%s unreconciled_sessions_30d=%s",
                user_id,
                unreconciled_input_tokens_30d,
                unreconciled_sessions_30d,
            )
        if unknown_client_ratio_30d >= 0.5:
            logger.warning(
                "[DashboardMetrics] usage_integrity_alert unknown_client_ratio_high user_id=%s unknown_client_ratio_30d=%.4f",
                user_id,
                unknown_client_ratio_30d,
            )
        if ledger_rows_30d > 0 and cache_reported_rows_30d <= 0:
            logger.warning(
                "[DashboardMetrics] usage_integrity_alert cache_telemetry_missing user_id=%s ledger_rows_30d=%s",
                user_id,
                ledger_rows_30d,
            )

    def _build_journey_metrics(self, current_user: User, now_utc: datetime) -> DashboardJourneyMetrics:
        created_at = _ensure_utc(getattr(current_user, "created_at", None))
        if created_at is None:
            return DashboardJourneyMetrics(created_at=None, days_since_signup=0)

        days_since_signup = max((now_utc.date() - created_at.date()).days, 0)
        return DashboardJourneyMetrics(created_at=created_at, days_since_signup=days_since_signup)

    def _build_top_ais_ranking(
        self,
        ai_message_counter: Counter[UUID],
        ai_session_counter: dict[UUID, set[UUID]],
        ai_name_map: dict[UUID, str],
        total_messages_30d: int,
    ) -> list[DashboardTopAIMetrics]:
        if not ai_message_counter:
            return []

        ranked = sorted(
            ai_message_counter.items(),
            key=lambda pair: (-pair[1], str(pair[0])),
        )

        result: list[DashboardTopAIMetrics] = []
        for ai_id, msg_count in ranked:
            session_count = len(ai_session_counter.get(ai_id, set()))
            share_ratio = float(msg_count / total_messages_30d) if total_messages_30d > 0 else 0.0
            result.append(
                DashboardTopAIMetrics(
                    ai_instance_id=ai_id,
                    name=ai_name_map.get(ai_id, "Unknown AI"),
                    message_count=int(msg_count),
                    session_count=session_count,
                    share_ratio=share_ratio,
                )
            )
        return result

    async def _scalar_int(self, db: AsyncSession, stmt) -> int:
        return int((await db.execute(stmt)).scalar() or 0)

    async def _gather_rows(
        self,
        db: AsyncSession,
        jobs: list[tuple[str, str, dict[str, Any]]],
    ) -> dict[str, list[Any]]:
        """Run independent read-only aggregates concurrently, keyed by job name.

        These statements do not depend on each other, but awaiting them one at a time
        on a single connection serialized the whole dashboard: measured on the live
        database, six representative statements took 9,235 ms in sequence and 4,871 ms
        concurrently. Each job gets its own short-lived connection from the pool, so a
        slow aggregate no longer holds the request's session for the sum of all of them.

        SQLite runs them sequentially on the request session: the test databases are
        single-file and the parallelism buys nothing there.
        """

        engine = db.bind
        dialect = engine.dialect.name if engine is not None else "sqlite"
        if engine is None or dialect == "sqlite":
            results: dict[str, list[Any]] = {}
            for name, sql, params in jobs:
                results[name] = (await db.execute(text(sql), params)).mappings().all()
            return results

        async def run_one(sql: str, params: dict[str, Any]) -> list[Any]:
            async with engine.connect() as conn:
                return (await conn.execute(text(sql), params)).mappings().all()

        gathered = await asyncio.gather(*(run_one(sql, params) for _, sql, params in jobs))
        return {name: rows for (name, _, _), rows in zip(jobs, gathered)}


_dashboard_metrics_service = DashboardMetricsService()


def get_dashboard_metrics_service() -> DashboardMetricsService:
    return _dashboard_metrics_service

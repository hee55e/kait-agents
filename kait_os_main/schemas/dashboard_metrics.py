"""Dashboard metrics schemas.

Dashboard 탭에서 사용하는 집계 지표 계약(SSOT)입니다.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

DashboardUsageClientBucket = Literal[
    "desktop",
    "cli",
    "extension",
    "cloud",
    "automation",
    "unknown",
]
# `not_evaluated` is distinct from `unknown` on purpose: `unknown` asserts that usage
# was recorded but providers reported no cache field, while `not_evaluated` says the
# check was not run (summary mode). Collapsing them made the dashboard claim a provider
# had reported nothing when nothing had been asked.
DashboardCacheHealthStatus = Literal[
    "healthy",
    "low",
    "none",
    "unknown",
    "partial_telemetry",
    "missing_telemetry",
    "not_evaluated",
]


class DashboardDistributionItem(BaseModel):
    """카테고리 분포 항목."""

    label: str = Field(..., min_length=1)
    count: int = Field(default=0, ge=0)


class DashboardDailyMetricPoint(BaseModel):
    """일자별 시계열 지표."""

    date: str = Field(..., description="YYYY-MM-DD")
    value: int = Field(default=0, ge=0)


class DashboardTopAIMetrics(BaseModel):
    """최근 활동 기준 상위 AI 지표."""

    ai_instance_id: UUID | None = None
    name: str = Field(default="N/A")
    message_count: int = Field(default=0, ge=0)
    session_count: int = Field(default=0, ge=0)
    share_ratio: float = Field(default=0.0, ge=0.0, le=1.0)


class DashboardJourneyMetrics(BaseModel):
    """사용자 여정 지표."""

    created_at: datetime | None = None
    days_since_signup: int = Field(default=0, ge=0)


class DashboardActivityMetrics(BaseModel):
    """대화/사용량 활동 지표."""

    messages_7d: int = Field(default=0, ge=0)
    messages_30d: int = Field(default=0, ge=0)
    sessions_7d: int = Field(default=0, ge=0)
    sessions_30d: int = Field(default=0, ge=0)
    active_days_30d: int = Field(default=0, ge=0)
    # Mean over model-response rows that carry a processing time. The sample size ships
    # with it: a mean is only readable next to how many rows produced it, and callers
    # must not present a handful of rows as a whole-window measurement.
    avg_processing_time_ms_30d: int | None = Field(default=None, ge=0)
    processing_time_sample_rows_30d: int = Field(default=0, ge=0)
    daily_messages_14d: list[DashboardDailyMetricPoint] = Field(default_factory=list)
    top_ai: DashboardTopAIMetrics | None = None
    top_ais: list[DashboardTopAIMetrics] = Field(default_factory=list)


class DashboardResourceMetrics(BaseModel):
    """자원/설정 상태 지표."""

    ai_instances_total: int = Field(default=0, ge=0)
    processors_total: int = Field(default=0, ge=0)
    processor_type_distribution: list[DashboardDistributionItem] = Field(default_factory=list)
    api_keys_total: int = Field(default=0, ge=0)
    api_keys_active: int = Field(default=0, ge=0)
    api_key_total_usage: int = Field(default=0, ge=0)
    env_variables_total: int = Field(default=0, ge=0)
    env_secrets_total: int = Field(default=0, ge=0)
    env_plain_total: int = Field(default=0, ge=0)


class DashboardUsageTotals(BaseModel):
    """Usage headline totals."""

    threads_total: int = Field(default=0, ge=0)
    turns_total: int = Field(default=0, ge=0)
    threads_30d: int = Field(default=0, ge=0)
    turns_30d: int = Field(default=0, ge=0)
    avg_threads_per_day_30d: float = Field(default=0.0, ge=0.0)
    avg_turns_per_day_30d: float = Field(default=0.0, ge=0.0)


class DashboardUsageTokenPoint(BaseModel):
    """Token breakdown point for an hourly/daily bucket."""

    bucket_start: str = Field(..., description="ISO8601 UTC bucket start")
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)


class DashboardUsageTokenWindowTotals(BaseModel):
    """Ledger token totals for the 30d window.

    These are the SAME aggregate the daily buckets are drawn from, exposed so callers
    never have to re-derive a headline by summing a chart. A hero tile that sums the
    chart while its neighbour reads a server aggregate will disagree the moment the two
    windows differ by even a partial day.
    """

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)


class DashboardUsageTokenTypeBreakdown(BaseModel):
    """Token usage breakdown across recent windows."""

    hourly_24h: list[DashboardUsageTokenPoint] = Field(default_factory=list)
    daily_30d: list[DashboardUsageTokenPoint] = Field(default_factory=list)
    totals_30d: DashboardUsageTokenWindowTotals = Field(default_factory=DashboardUsageTokenWindowTotals)


class DashboardUsageClientBucketValue(BaseModel):
    """Value for a single client bucket."""

    client: DashboardUsageClientBucket
    value: int = Field(default=0, ge=0)


class DashboardUsageClientDailyPoint(BaseModel):
    """Daily client bucket distribution."""

    date: str = Field(..., description="YYYY-MM-DD")
    buckets: list[DashboardUsageClientBucketValue] = Field(default_factory=list)


class DashboardUsageClientAggregate(BaseModel):
    """30d aggregate totals by client bucket."""

    client: DashboardUsageClientBucket
    threads_total: int = Field(default=0, ge=0)
    turns_total: int = Field(default=0, ge=0)


class DashboardUsageActivityByClient30d(BaseModel):
    """30d product activity split by client bucket."""

    daily_threads: list[DashboardUsageClientDailyPoint] = Field(default_factory=list)
    daily_turns: list[DashboardUsageClientDailyPoint] = Field(default_factory=list)
    totals: list[DashboardUsageClientAggregate] = Field(default_factory=list)


class DashboardUsageCacheHealth30d(BaseModel):
    """30d cache health interpretation."""

    input_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    cached_ratio: float = Field(default=0.0, ge=0.0)
    cached_turns: int = Field(default=0, ge=0)
    cache_observed: bool = False
    status: DashboardCacheHealthStatus = Field(default="unknown")
    note: str | None = None


class DashboardUsageDataQuality(BaseModel):
    """Usage telemetry integrity signals.

    Every field here must be able to take a value other than a constant, and must
    be measured on ONE axis. Metrics that could not satisfy that were removed
    rather than kept as decoration:

    * ``invalid_cache_rows_30d`` — its SQL predicate is literally ``(1 = 0)``
      because additive-cache providers make ``cached > input`` a normal state, so
      the field could only ever report 0.
    * ``token_covered_turns_30d`` / ``telemetry_coverage_ratio_30d`` — compared
      ledger turn keys (assistant-message axis, ~27k/30d) against user turns
      (~4k/30d) and then clamped with ``min()``, which pinned the ratio to 100%.
    * ``corrupted_usage_rows_30d`` — metadata persistence deletes total-only
      usage before this could observe it, so it only ever matched legacy rows.
    * ``last_successful_aggregate_at`` — was always set to the request time, so
      it reported freshness of the request rather than of the aggregate.
    * ``model_response_rows_30d`` / ``ledger_covered_rows_30d`` /
      ``ledger_gap_rows_30d`` / ``ledger_coverage_ratio_30d`` — matched a ledger
      row to the *same* ``message_id``. A turn's ledger entry is keyed to the
      anchor row of its canonical transcript block, so a sibling row that kept
      usage in its metadata read as an uncovered "gap" even though the identical
      ``token_usage`` payload was already recorded under the anchor. Measured
      against live data the row-level gap was 100% explained this way (every gap
      row had a byte-identical ``token_usage`` in the ledger for its own session)
      and the reconciled token shortfall was exactly zero. It measured which row
      an entry key landed on, not whether usage was recorded.

    What replaced it is a volume reconciliation, which asks the question that
    actually matters — *are the token and cost totals complete?* — on a single
    axis (tokens) that no keying choice can distort.
    """

    # Raw row counts, kept as debugging context (not user-facing headlines).
    # `assistant_rows_30d` counts persistence fragments (recursion iterations,
    # segments, error rows), NOT model calls — do not use it as a denominator.
    assistant_rows_30d: int = Field(default=0, ge=0)
    ledger_rows_30d: int = Field(default=0, ge=0)

    # Ledger reconciliation (token axis).
    #
    # `witnessed_*` is what assistant metadata can still independently prove was
    # spent: persistence prunes `token_usage` from most rows once recorded, so
    # this is a LOWER BOUND on real usage, never an upper one. That asymmetry is
    # what makes it a valid audit witness — the ledger must account for at least
    # the witnessed volume, and `unreconciled_*` is the per-session shortfall
    # (summed with a floor of zero so one session's surplus cannot mask another's
    # deficit). A non-zero value is hard proof of unrecorded usage.
    witnessed_usage_rows_30d: int = Field(default=0, ge=0)
    witnessed_input_tokens_30d: int = Field(default=0, ge=0)
    witnessed_output_tokens_30d: int = Field(default=0, ge=0)
    unreconciled_input_tokens_30d: int = Field(default=0, ge=0)
    unreconciled_output_tokens_30d: int = Field(default=0, ge=0)
    unreconciled_sessions_30d: int = Field(default=0, ge=0)
    # None when the witness sample is empty. Never default this to 1.0: an empty
    # sample is "unknown", and rendering it as 100% prints an all-clear over no
    # data. This value is a ledger-liveness alarm, NOT proof that token
    # accounting is correct — see build_ledger_reconciliation_sql for why the two
    # sides are not independent observations.
    ledger_reconciliation_ratio_30d: float | None = Field(default=None, ge=0.0, le=1.0)

    # User rows the runtime authored (compaction context, delivered task results,
    # continuation wakes). Excluded from turn counts; surfaced so the exclusion is
    # auditable instead of silent.
    runtime_authored_rows_30d: int = Field(default=0, ge=0)

    # Threads created in the window that produced no countable user turn (empty
    # sessions, assistant-only sessions, runtime-authored rows only). They land in the
    # `unknown` client bucket because there is no turn to read a client from — which is
    # a different fact from "the turn's client was unreadable", and conflating them let
    # the unknown row report more threads than turns.
    threads_without_turn_30d: int = Field(default=0, ge=0)

    unknown_client_ratio_30d: float = Field(default=0.0, ge=0.0, le=1.0)

    # Materialized-projection staleness observed during THIS load (previously
    # only a server INFO log line). Both are read from data the aggregate pass
    # already fetched — never from a separate probe.
    #
    # `analytics_projection_stale_rows` counts chat_messages rows whose stored
    # analytics projection was written under other rules; any non-zero count
    # means this load re-derived the affected answers from metadata (correct,
    # slower). NOT window-suffixed: the passes that report it include an
    # all-time aggregate, so the count is not bounded by the 30d window.
    #
    # `pricing_projection_stale_rows_30d` counts ledger rows in the 30d model
    # window whose long-context partition was not stamped under current rules;
    # their tokens are priced at the base rate (disclosed degradation). Both
    # heal via services/system/projection_self_heal.py.
    analytics_projection_stale_rows: int = Field(default=0, ge=0)
    pricing_projection_stale_rows_30d: int = Field(default=0, ge=0)

    notes: list[str] = Field(default_factory=list)


class DashboardUsageModelCostItem(BaseModel):
    """One model's ledger-axis usage and cost over the 30d window."""

    model: str
    provider: str | None = None
    ledger_rows: int = Field(default=0, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)

    # None means "no verified rate for this model" — render "—", never 0. A zero
    cache_creation_tokens: int = Field(default=0, ge=0)

    # Accuracy is independent from whether a numeric amount could be calculated.
    # Aggregate windows can retain a useful amount while losing request-level
    # pricing conditions, and must never be promoted to exact/final.
    accuracy_status: str = Field(default="unpriced")
    accuracy_reasons: list[str] = Field(default_factory=list)
    pricing_conditions: dict[str, Any] = Field(default_factory=dict)
    rate_card_provenance: dict[str, Any] | None = None

    # None means "no verified rate for this model" — render "—", never 0. A zero
    # here would read as "this model was free", which is the one thing it is not.
    cost_usd: float | None = None
    display_cost_usd: str | None = None
    # final = exact verified rate with request-level conditions accounted.
    # estimated_family_rate = LEGACY enum value covering ANY estimate — a family
    # fallback OR an exact rate whose per-request conditions the aggregate could
    # not fully preserve (accuracy_reasons says which). unpriced_model = no rate.
    status: str = Field(default="unpriced_model")
    rate_card_source: str = Field(default="none")


class DashboardUsageModelCost30d(BaseModel):
    """Per-model cost for the 30d window, computed on the TOKEN LEDGER axis.

    Why the ledger and not per-message billing metadata: the ledger is the fuller
    record. Persistence prunes ``token_usage`` from most assistant rows once the
    ledger has recorded them, so message-side billing witnesses only about half of
    the ledger's tokens — summing it understates the window roughly 2x. The ledger
    carries the model in its own ``token_usage.prompt.model``, so this needs no
    join and no new column.

    ``total_cost_usd`` covers PRICED models only. Unpriced models are reported
    separately (``unpriced_models`` / ``unpriced_tokens``) instead of being folded
    in as zero, so a reader can tell "cheap" from "not measured".
    """

    rate_card_version: str = Field(default="")
    items: list[DashboardUsageModelCostItem] = Field(default_factory=list)
    total_cost_usd: float = Field(default=0.0, ge=0.0)
    display_total_cost_usd: str | None = None
    priced_models: int = Field(default=0, ge=0)
    estimated_models: int = Field(default=0, ge=0)
    unpriced_models: int = Field(default=0, ge=0)
    unpriced_tokens: int = Field(default=0, ge=0)
    notes: list[str] = Field(default_factory=list)
    accuracy_status: str = Field(default="no_usage")
    accuracy_reasons: list[str] = Field(default_factory=list)


class DashboardUsageMetrics(BaseModel):
    """Usage metrics block for dashboard analytics."""

    totals: DashboardUsageTotals
    token_type_breakdown: DashboardUsageTokenTypeBreakdown
    activity_by_client_30d: DashboardUsageActivityByClient30d
    cache_health_30d: DashboardUsageCacheHealth30d
    model_cost_30d: DashboardUsageModelCost30d = Field(default_factory=DashboardUsageModelCost30d)
    data_quality: DashboardUsageDataQuality


class DashboardMetricsResponse(BaseModel):
    """대시보드 집계 응답."""

    generated_at: datetime
    journey: DashboardJourneyMetrics
    activity: DashboardActivityMetrics
    resources: DashboardResourceMetrics
    usage: DashboardUsageMetrics

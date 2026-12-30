"""Shared SQL fragments for dashboard usage telemetry."""

from __future__ import annotations

from kait_os_main.core.common.request_analytics import (
    CONVERSATION_TURN_ACTOR_ORIGINS,
    RUNTIME_CARRIER_ACTOR_KINDS,
    RUNTIME_CARRIER_ACTOR_ORIGINS,
    RUNTIME_CONTINUATION_CANONICAL_HINTS,
    RUNTIME_CONTINUATION_PROJECTION_KINDS,
    RUNTIME_CONTINUATION_REQUEST_SOURCES,
    RUNTIME_CONTINUATION_SOURCE_PREFIX,
)

_TRUTHY_SQL_VALUES: tuple[str, ...] = ("true", "1", "yes", "y", "on")
_FALSY_SQL_VALUES: tuple[str, ...] = ("false", "0", "no", "n", "off")


def _sql_in_list(values: frozenset[str] | tuple[str, ...]) -> str:
    """Render a deterministic SQL IN-list from an internal vocabulary set."""

    return ", ".join(f"'{value}'" for value in sorted(values))


def _json_text(*, dialect: str, column: str, path: tuple[str, ...]) -> str:
    """Read a nested JSON string value, normalized to lowercase with '' default."""

    if dialect == "sqlite":
        pointer = "".join(f".{segment}" for segment in path)
        accessor = f"json_extract({column}, '${pointer}')"
    else:
        parents = "".join(f" -> '{segment}'" for segment in path[:-1])
        accessor = f"{column}{parents} ->> '{path[-1]}'"
    return f"lower(COALESCE({accessor}, ''))"


def build_bounded_cached_tokens_sql(*, dialect: str, alias: str = "tl") -> str:
    """Return the true cached-token count, floored at zero (no upper clamp).

    Cached tokens are NOT clamped to input_tokens. Additive-cache providers
    (Anthropic) report cache-read tokens as a SEPARATE bucket that routinely
    exceeds the fresh input_tokens count, so an upper clamp silently undercounts
    real cache reads. Subset-cache providers (OpenAI, etc.) report cached as a
    subset of input where the raw value is already within input, so flooring at
    zero is correct for every provider.
    """

    cached = f"COALESCE({alias}.cached_tokens, 0)"
    if dialect == "sqlite":
        return f"max({cached}, 0)"
    return f"GREATEST({cached}, 0)"


def build_ledger_model_usage_sql(*, dialect: str) -> str:
    """Group the ledger window by the model that produced each entry.

    Small-column first, jsonb as a per-row fallback: ``COALESCE(tl.usage_model, …)``
    and ``COALESCE(tl.cache_creation_tokens, …)`` evaluate their jsonb argument ONLY
    for rows the pricing projection has not stamped yet, because SQL evaluates
    COALESCE arguments lazily. After a backfill the window never touches
    ``token_usage`` (measured: ~3.1 s of TOAST decompress per load drops to tens of
    milliseconds); before/around one, unstamped rows still answer correctly at the
    old price.

    The ``long_context_*`` sums carry the per-request pricing-condition partition
    (see ``token_billing_parts/contracts/long_context.py``). These are DERIVED
    values, so they are only believed for rows whose ``pricing_rules_version``
    matches the bound ``:pricing_rules_version``; every other row contributes to
    ``long_context_stale_rows`` instead, and the pricing layer prices those tokens
    at the base rate while DISCLOSING the count — degraded precision is visible,
    never fabricated. Rows of models with no long-context condition also land in
    the stale count when unstamped; the pricing layer ignores the count for them
    (no rule → nothing to resolve).

    It deliberately does NOT join ``chat_messages.billing`` for the model, even
    though that is where per-response billing lives:

    * A ledger entry is keyed to the ANCHOR row of its canonical transcript block,
      while billing metadata lands on individual response rows. The join resolves
      ~1.5% of ledger rows — it looks like a model breakdown and is a rounding
      error.
    * Message-side billing is also a witness SAMPLE, not the full record:
      persistence prunes ``token_usage`` from most assistant rows once the ledger
      has them, so summing message billing covers roughly half of the ledger's
      tokens and understates a window's cost about 2x.

    Cache semantics are NOT resolved here. ``input_tokens`` excludes cache reads
    for additive-cache providers (Anthropic) and includes them for subset-cache
    providers (OpenAI et al.), so the fresh-input split belongs next to the rate
    card, in ``build_token_billing_payload`` — the same function that prices a
    single response. Emitting raw sums keeps one pricing SSOT instead of two.
    """

    if dialect == "sqlite":
        model_expr = "json_extract(tl.token_usage, '$.prompt.model')"
        cache_creation_expr = "COALESCE(" + ", ".join(
            f"json_extract(tl.token_usage, '$.{path}')"
            for path in (
                "totals.cache_creation_tokens",
                "totals.cache_creation_input_tokens",
                "totals.cache_write_tokens",
                "usage.cache_creation_tokens",
                "usage.cache_creation_input_tokens",
                "usage.cache_write_tokens",
                "cache_creation_tokens",
                "cache_creation_input_tokens",
                "cache_write_tokens",
            )
        ) + ", 0)"
    else:
        model_expr = "tl.token_usage -> 'prompt' ->> 'model'"
        cache_creation_expr = "COALESCE(" + ", ".join(
            f"NULLIF(tl.token_usage #>> '{{{path}}}', '')::bigint"
            for path in (
                "totals,cache_creation_tokens",
                "totals,cache_creation_input_tokens",
                "totals,cache_write_tokens",
                "usage,cache_creation_tokens",
                "usage,cache_creation_input_tokens",
                "usage,cache_write_tokens",
                "cache_creation_tokens",
                "cache_creation_input_tokens",
                "cache_write_tokens",
            )
        ) + ", 0)"
    cached = build_bounded_cached_tokens_sql(dialect=dialect)
    fresh_projection = "tl.pricing_rules_version = :pricing_rules_version"

    # The DISTINCT set of per-row condition verdicts, not a boolean per condition:
    # the window may claim a condition only if EVERY row proves it, and intersecting
    # a handful of distinct membership strings in Python is both dialect-portable and
    # cheaper than one aggregate per condition name. Rows the projection has not
    # stamped are counted separately — a single one must void every claim, which the
    # caller enforces because it can see the count.
    # Both dialects join variants with a comma, which the membership encoding avoids
    # using precisely so the two levels stay separable (SQLite fixes the DISTINCT
    # separator at a comma and will not take an override).
    conditions_variants_expr = (
        "group_concat(DISTINCT tl.pricing_conditions_at_base)"
        if dialect == "sqlite"
        else "string_agg(DISTINCT tl.pricing_conditions_at_base, ',')"
    )

    def _partition_sum(column: str) -> str:
        return (
            f"COALESCE(SUM(CASE WHEN {fresh_projection} "
            f"THEN COALESCE(tl.{column}, 0) ELSE 0 END), 0)"
        )

    return f"""
    SELECT COALESCE(tl.usage_model, {model_expr}) AS model,
           COUNT(*) AS ledger_rows,
           COALESCE(SUM(tl.input_tokens), 0) AS input_tokens,
           COALESCE(SUM(tl.output_tokens), 0) AS output_tokens,
           COALESCE(SUM({cached}), 0) AS cached_tokens,
           COALESCE(SUM(COALESCE(tl.cache_creation_tokens, {cache_creation_expr})), 0) AS cache_creation_tokens,
           COALESCE(SUM(tl.reasoning_tokens), 0) AS reasoning_tokens,
           {_partition_sum("long_context_input_tokens")} AS long_context_input_tokens,
           {_partition_sum("long_context_output_tokens")} AS long_context_output_tokens,
           {_partition_sum("long_context_cached_tokens")} AS long_context_cached_tokens,
           {_partition_sum("long_context_request_count")} AS long_context_request_count,
           COALESCE(SUM(CASE WHEN {fresh_projection} THEN 0 ELSE 1 END), 0) AS long_context_stale_rows,
           {conditions_variants_expr} AS pricing_conditions_variants,
           COALESCE(SUM(CASE WHEN {fresh_projection}
                             AND tl.pricing_conditions_at_base IS NOT NULL THEN 0 ELSE 1 END), 0)
               AS pricing_conditions_unstamped_rows
    FROM token_ledger tl
    WHERE tl.user_id = :user_id
      AND tl.created_at >= :cutoff
    GROUP BY 1
    """.strip()


def build_witnessed_usage_tokens_sql(*, dialect: str, column: str) -> tuple[str, str]:
    """Return ``(input_expr, output_expr)`` for provider-reported tokens still in metadata.

    Persistence prunes ``token_usage`` from most assistant rows once the ledger
    has recorded them, so these expressions describe a *witness sample*: a strict
    lower bound on real usage. That is exactly what an audit needs — the ledger
    must account for at least this much, and any shortfall is proof of loss.

    Deliberately absent:

    * ``build_invalid_cache_row_condition_sql`` — ``cached > input`` is normal for
      additive-cache providers, so the predicate was hardcoded to ``(1 = 0)``.
    * ``build_observed_model_usage_sql`` — it powered a row-level ledger-coverage
      ratio that matched on ``message_id``. A turn's ledger entry is keyed to the
      anchor row of its canonical transcript block, so sibling rows read as
      uncovered even though their usage was recorded under the anchor. It
      measured entry-key placement, not recording completeness.
    """

    if dialect == "sqlite":
        input_tokens = f"COALESCE(json_extract({column}, '$.token_usage.totals.input_tokens'), 0)"
        output_tokens = f"COALESCE(json_extract({column}, '$.token_usage.totals.output_tokens'), 0)"
        return input_tokens, output_tokens

    input_tokens = f"COALESCE(NULLIF({column} -> 'token_usage' -> 'totals' ->> 'input_tokens', '')::bigint, 0)"
    output_tokens = f"COALESCE(NULLIF({column} -> 'token_usage' -> 'totals' ->> 'output_tokens', '')::bigint, 0)"
    return input_tokens, output_tokens


def build_conversation_turn_condition_sql(*, dialect: str, column: str) -> str:
    """Return a row predicate selecting user rows that are real conversation turns.

    SQL mirror of ``request_analytics.is_conversation_turn_metadata`` — the two
    consume the same vocabulary constants, and
    ``scripts/dashboard_usage_cross_check.py`` re-derives the count in Python so a
    divergence shows up as a cross-check mismatch rather than a silent skew.
    """

    def text_at(*path: str) -> str:
        return _json_text(dialect=dialect, column=column, path=path)

    payload_kind = text_at("payload_kind")
    visibility = text_at("visibility")
    user_visible = text_at("user_visible_projection")
    owner_boundary = text_at("durable_owner_input_boundary")
    request_source = text_at("request_source")
    legacy_source = text_at("source")
    projection_kind = text_at("projection_kind")
    canonical_hint = text_at("canonical_turn_transcript_hint")
    injection_owner = text_at("input_injection_owner")
    actor_kind = text_at("actor", "kind")
    actor_origin = text_at("actor", "origin")

    truthy = _sql_in_list(_TRUTHY_SQL_VALUES)
    falsy = _sql_in_list(_FALSY_SQL_VALUES)
    flag_clauses = " OR ".join(
        f"{text_at(key)} IN ({truthy})"
        for key in (
            "kait_runtime_internal",
            "exclude_from_final_context",
            "exclude_from_canonical_turn_transcript",
            "synthetic",
            "is_meta",
        )
    )
    # request_source is the normalized copy; legacy rows may carry only `source`.
    source_value = f"COALESCE(NULLIF({request_source}, ''), {legacy_source})"

    return f"""
    (
      NOT (
        {payload_kind} = 'summary_context'
        OR ({flag_clauses})
        OR {visibility} = 'model_context'
        OR {user_visible} IN ({falsy})
      )
      AND (
        {owner_boundary} IN ({truthy})
        OR NOT (
          {source_value} IN ({_sql_in_list(RUNTIME_CONTINUATION_REQUEST_SOURCES)})
          OR {source_value} LIKE '{RUNTIME_CONTINUATION_SOURCE_PREFIX}%'
          OR {projection_kind} IN ({_sql_in_list(RUNTIME_CONTINUATION_PROJECTION_KINDS)})
          OR {canonical_hint} IN ({_sql_in_list(RUNTIME_CONTINUATION_CANONICAL_HINTS)})
          OR {injection_owner} <> ''
          OR {actor_origin} IN ({_sql_in_list(RUNTIME_CARRIER_ACTOR_ORIGINS)})
          OR (
            {actor_kind} IN ({_sql_in_list(RUNTIME_CARRIER_ACTOR_KINDS)})
            AND {actor_origin} NOT IN ({_sql_in_list(CONVERSATION_TURN_ACTOR_ORIGINS)})
          )
        )
      )
    )
    """.strip()


def _build_ledger_reconciliation_sql_body(
    *,
    dialect: str,
    column: str,
    use_projection: bool,
) -> str:
    """Detect whether the token-ledger write path stopped recording, per session.

    READ THIS BEFORE TRUSTING THE OUTPUT. This is a liveness alarm, not an
    independent audit, and the difference matters:

    * The two sides are NOT independent observations. ``witnessed`` and the ledger
      are written from the SAME normalized usage object inside the SAME
      transaction (``write_core._persist_token_ledger_entry`` sanitizes the
      metadata and hands it to both). A byte-identical copy cannot corroborate
      its own source.
    * The ledger side is systematically LARGER than the witness: persistence
      prunes ``token_usage`` off most assistant rows once recorded, and a turn
      appends one ledger row per recursion iteration with cumulative totals.
    * Consequently ``witnessed > ledger`` is near-impossible except when the
      ledger write path is broadly failing. A zero shortfall therefore means
      "ledger INSERTs are still landing", NOT "token accounting is correct".

    The ledger side IS time-filtered, with a grace window: an entry written just
    outside the message window can still legitimately account for a message
    inside it, but comparing a 30-day witness against an all-time ledger inflates
    the ledger side without bound and would mask a real outage.
    """

    if use_projection:
        witnessed_input = "COALESCE(cm.witnessed_input_tokens, 0)"
        witnessed_output = "COALESCE(cm.witnessed_output_tokens, 0)"
    else:
        witnessed_input, witnessed_output = build_witnessed_usage_tokens_sql(
            dialect=dialect, column=column
        )
    # The derived form does not read the projection at all, so it reports zero staleness
    # as a literal rather than requiring callers to bind a rules version they never use.
    stale_sql = (
        build_analytics_projection_stale_sql(dialect=dialect, alias="cm") if use_projection else "0"
    )
    greatest = "max" if dialect == "sqlite" else "GREATEST"
    return f"""
    WITH assistant_scope AS (
        SELECT cm.session_id AS session_id,
               {witnessed_input} AS witnessed_input,
               {witnessed_output} AS witnessed_output,
               {stale_sql} AS stale_projection
        FROM chat_messages cm
        WHERE cm.user_id = :user_id
          AND cm.sender_type IN ('assistant', 'ai')
          AND cm.timestamp >= :cutoff
    ),
    scope_totals AS (
        SELECT COUNT(*) AS assistant_rows,
               COALESCE(SUM(stale_projection), 0) AS stale_projection_rows
        FROM assistant_scope
    ),
    witnessed AS (
        SELECT session_id,
               COUNT(*) AS witnessed_rows,
               SUM(witnessed_input) AS witnessed_input,
               SUM(witnessed_output) AS witnessed_output
        FROM assistant_scope
        WHERE witnessed_input > 0 OR witnessed_output > 0
        GROUP BY session_id
    ),
    ledgered AS (
        SELECT tl.session_id AS session_id,
               SUM(tl.input_tokens) AS ledger_input,
               SUM(tl.output_tokens) AS ledger_output
        FROM token_ledger tl
        WHERE tl.user_id = :user_id
          AND tl.created_at >= :ledger_cutoff
        GROUP BY tl.session_id
    )
    SELECT
        (SELECT assistant_rows FROM scope_totals) AS assistant_rows,
        (SELECT stale_projection_rows FROM scope_totals) AS stale_projection_rows,
        COALESCE(SUM(witnessed.witnessed_rows), 0) AS witnessed_usage_rows,
        COALESCE(SUM(witnessed.witnessed_input), 0) AS witnessed_input_tokens,
        COALESCE(SUM(witnessed.witnessed_output), 0) AS witnessed_output_tokens,
        COALESCE(SUM({greatest}(
            witnessed.witnessed_input - COALESCE(ledgered.ledger_input, 0), 0
        )), 0) AS unreconciled_input_tokens,
        COALESCE(SUM({greatest}(
            witnessed.witnessed_output - COALESCE(ledgered.ledger_output, 0), 0
        )), 0) AS unreconciled_output_tokens,
        COALESCE(SUM(CASE
            WHEN witnessed.witnessed_input > COALESCE(ledgered.ledger_input, 0)
              OR witnessed.witnessed_output > COALESCE(ledgered.ledger_output, 0)
            THEN 1 ELSE 0 END), 0) AS unreconciled_sessions
    FROM witnessed
    LEFT JOIN ledgered ON ledgered.session_id = witnessed.session_id
    """.strip()




def build_analytics_projection_stale_sql(*, dialect: str, alias: str = "cm") -> str:
    """1 when a row's stored analytics projection was written under other rules.

    Readers count this in the SAME pass that reads the projected values, so a stale or
    un-backfilled row can never be silently believed: a non-zero count means the fast
    path must be discarded and the value re-derived from metadata.
    """

    _ = dialect  # identical on both dialects; parameter kept for call-site symmetry
    return (
        f"CASE WHEN {alias}.analytics_rules_version IS NULL "
        f"OR {alias}.analytics_rules_version <> :rules_version THEN 1 ELSE 0 END"
    )


def build_ledger_reconciliation_sql(
    *,
    dialect: str,
    column: str = "cm.message_metadata",
    use_projection: bool = False,
) -> str:
    """See the docstring below; ``use_projection`` picks the witnessed source.

    With ``use_projection`` the witnessed volume comes from the materialized
    ``witnessed_*`` columns instead of re-reading ``token_usage`` out of jsonb. The two
    forms answer identically (the backfill computes the columns with the very expression
    this function otherwise inlines), but the derived form pays a full TOAST decompress
    per row: measured 2,896 ms against 39 ms on the same 30-day window.
    """
    return _build_ledger_reconciliation_sql_body(
        dialect=dialect, column=column, use_projection=use_projection
    )


__all__ = [
    "build_analytics_projection_stale_sql",
    "build_bounded_cached_tokens_sql",
    "build_conversation_turn_condition_sql",
    "build_ledger_model_usage_sql",
    "build_ledger_reconciliation_sql",
    "build_witnessed_usage_tokens_sql",
]

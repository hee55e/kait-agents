// Narrowed read-model over the token-ledger API's loose payloads.
//
// `TokenLedgerEntry.billing` and `TokenLedgerHistoryResponse.summary` are
// `Record<string, unknown>` on the wire contract, so every read here is
// runtime-guarded. Billing semantics (backend: core/common/token_billing_parts):
// - status "missing_usage"   → provider reported no observed token IO; cost_usd null
// - status "unpriced_model"  → no rate card for the model/provider; cost_usd null
// - status "final" | "estimated_family_rate" → cost_usd is a number
// A null cost is *unknown*, not free — aggregation keeps priced/unpriced counts
// separate so the UI can surface coverage instead of silently under-reporting.

import type { TokenLedgerEntry } from '../../../api/conversationCorpus.contract'

export type LedgerBillingStatus = 'final' | 'estimated_family_rate' | 'unpriced_model' | 'missing_usage'

export interface LedgerEntryBilling {
  status: LedgerBillingStatus | null
  costUsd: number | null
  displayCostUsd: string | null
  model: string | null
  provider: string | null
  modelKey: string | null
  rateCardSource: string | null
  rateCardVersion: string | null
}

export interface LedgerSessionBilling {
  status: string | null
  costUsd: number | null
  pricedEntries: number
  finalEntries: number
  estimatedEntries: number
  unpricedEntries: number
  totalEntries: number
  coveragePercent: number | null
  rateCardVersion: string | null
}

export interface LedgerWindowTotals {
  entries: number
  turns: number
  inputTokens: number
  outputTokens: number
  cachedTokens: number
  reasoningTokens: number
}

export interface LedgerModelAggregate {
  key: string
  model: string | null
  modelKey: string | null
  entries: number
  inputTokens: number
  outputTokens: number
  cachedTokens: number
  reasoningTokens: number
  costUsd: number | null
  pricedEntries: number
  estimatedEntries: number
  unpricedEntries: number
  missingUsageEntries: number
}

export const LEDGER_UNKNOWN_MODEL_KEY = 'unknown'

function asRecord(value: unknown): Record<string, unknown> | null {
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    return value as Record<string, unknown>
  }
  return null
}

function asFiniteNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function asNonEmptyString(value: unknown): string | null {
  return typeof value === 'string' && value.trim().length > 0 ? value : null
}

function asCount(value: unknown): number {
  const parsed = asFiniteNumber(value)
  return parsed !== null && parsed >= 0 ? Math.trunc(parsed) : 0
}

const BILLING_STATUSES: readonly LedgerBillingStatus[] = [
  'final',
  'estimated_family_rate',
  'unpriced_model',
  'missing_usage',
]

function asBillingStatus(value: unknown): LedgerBillingStatus | null {
  return typeof value === 'string' && (BILLING_STATUSES as readonly string[]).includes(value)
    ? (value as LedgerBillingStatus)
    : null
}

function readPromptModel(entry: TokenLedgerEntry): string | null {
  const tokenUsage = asRecord(entry.token_usage)
  if (!tokenUsage) return null
  const prompt = asRecord(tokenUsage.prompt)
  return asNonEmptyString(prompt?.model) ?? asNonEmptyString(tokenUsage.model)
}

export function readEntryBilling(entry: TokenLedgerEntry): LedgerEntryBilling {
  const billing = asRecord(entry.billing)
  const model = asNonEmptyString(billing?.model) ?? readPromptModel(entry)
  return {
    status: asBillingStatus(billing?.status),
    costUsd: asFiniteNumber(billing?.cost_usd),
    displayCostUsd: asNonEmptyString(billing?.display_cost_usd),
    model,
    provider: asNonEmptyString(billing?.provider),
    modelKey: asNonEmptyString(billing?.model_key),
    rateCardSource: asNonEmptyString(billing?.rate_card_source),
    rateCardVersion: asNonEmptyString(billing?.rate_card_version),
  }
}

export function readSessionBilling(summary: Record<string, unknown> | null | undefined): LedgerSessionBilling | null {
  const billing = asRecord(asRecord(summary)?.billing)
  if (!billing) return null
  return {
    status: asNonEmptyString(billing.status),
    costUsd: asFiniteNumber(billing.cost_usd),
    pricedEntries: asCount(billing.priced_entries),
    finalEntries: asCount(billing.final_entries),
    estimatedEntries: asCount(billing.estimated_entries),
    unpricedEntries: asCount(billing.unpriced_entries),
    totalEntries: asCount(billing.total_entries),
    coveragePercent: asFiniteNumber(billing.coverage_percent),
    rateCardVersion: asNonEmptyString(billing.rate_card_version),
  }
}

export function readLedgerSource(summary: Record<string, unknown> | null | undefined): string | null {
  return asNonEmptyString(asRecord(summary)?.source)
}

// Window totals recomputed from the returned entries. The API's cumulative_*
// fields are window-relative running sums, so summing entry deltas here is
// equivalent and keeps a single source of truth on the client.
export function summarizeLedgerWindow(entries: readonly TokenLedgerEntry[]): LedgerWindowTotals {
  const totals: LedgerWindowTotals = {
    entries: entries.length,
    turns: 0,
    inputTokens: 0,
    outputTokens: 0,
    cachedTokens: 0,
    reasoningTokens: 0,
  }
  for (const entry of entries) {
    if (typeof entry.turn_index === 'number') totals.turns += 1
    totals.inputTokens += asCount(entry.input_tokens)
    totals.outputTokens += asCount(entry.output_tokens)
    totals.cachedTokens += asCount(entry.cached_tokens)
    totals.reasoningTokens += asCount(entry.reasoning_tokens)
  }
  return totals
}

// Per-model aggregation of one session's ledger window. Model attribution is
// the turn's *last* iteration model (backend keeps a single prompt snapshot per
// turn), so fallback-ladder turns collapse into one model — the UI states this.
export function aggregateLedgerByModel(entries: readonly TokenLedgerEntry[]): LedgerModelAggregate[] {
  const byKey = new Map<string, LedgerModelAggregate>()

  for (const entry of entries) {
    const billing = readEntryBilling(entry)
    // Group by the model that was INVOKED, not by the rate-card key it priced under.
    // `model_key` is the rate-card lookup candidate that matched, and the resolver
    // collapses e.g. gpt-5.5 and gpt-5.6-sol into the `gpt-5` family bucket — so
    // keying on it merged distinct models under a name that was never called.
    const key = billing.model ?? billing.modelKey ?? LEDGER_UNKNOWN_MODEL_KEY
    let aggregate = byKey.get(key)
    if (!aggregate) {
      aggregate = {
        key,
        model: billing.model,
        modelKey: billing.modelKey,
        entries: 0,
        inputTokens: 0,
        outputTokens: 0,
        cachedTokens: 0,
        reasoningTokens: 0,
        costUsd: null,
        pricedEntries: 0,
        estimatedEntries: 0,
        unpricedEntries: 0,
        missingUsageEntries: 0,
      }
      byKey.set(key, aggregate)
    }

    aggregate.entries += 1
    aggregate.inputTokens += asCount(entry.input_tokens)
    aggregate.outputTokens += asCount(entry.output_tokens)
    aggregate.cachedTokens += asCount(entry.cached_tokens)
    aggregate.reasoningTokens += asCount(entry.reasoning_tokens)
    if (aggregate.model === null && billing.model !== null) aggregate.model = billing.model

    if (billing.costUsd !== null) {
      aggregate.costUsd = (aggregate.costUsd ?? 0) + billing.costUsd
      aggregate.pricedEntries += 1
      if (billing.status === 'estimated_family_rate') aggregate.estimatedEntries += 1
    } else if (billing.status === 'missing_usage') {
      aggregate.missingUsageEntries += 1
    } else {
      aggregate.unpricedEntries += 1
    }
  }

  return [...byKey.values()].sort(
    (a, b) => b.inputTokens + b.outputTokens - (a.inputTokens + a.outputTokens)
  )
}

// Collapse the aggregation tail so the model table stays scannable.
export function capModelAggregates(
  aggregates: readonly LedgerModelAggregate[],
  maxRows: number
): { rows: LedgerModelAggregate[]; overflow: LedgerModelAggregate | null } {
  if (aggregates.length <= maxRows) {
    return { rows: [...aggregates], overflow: null }
  }
  const rows = aggregates.slice(0, maxRows)
  const rest = aggregates.slice(maxRows)
  const overflow = rest.reduce<LedgerModelAggregate>(
    (acc, item) => ({
      ...acc,
      entries: acc.entries + item.entries,
      inputTokens: acc.inputTokens + item.inputTokens,
      outputTokens: acc.outputTokens + item.outputTokens,
      cachedTokens: acc.cachedTokens + item.cachedTokens,
      reasoningTokens: acc.reasoningTokens + item.reasoningTokens,
      costUsd:
        item.costUsd === null && acc.costUsd === null ? null : (acc.costUsd ?? 0) + (item.costUsd ?? 0),
      pricedEntries: acc.pricedEntries + item.pricedEntries,
      estimatedEntries: acc.estimatedEntries + item.estimatedEntries,
      unpricedEntries: acc.unpricedEntries + item.unpricedEntries,
      missingUsageEntries: acc.missingUsageEntries + item.missingUsageEntries,
    }),
    {
      key: '__overflow__',
      model: null,
      modelKey: null,
      entries: 0,
      inputTokens: 0,
      outputTokens: 0,
      cachedTokens: 0,
      reasoningTokens: 0,
      costUsd: null,
      pricedEntries: 0,
      estimatedEntries: 0,
      unpricedEntries: 0,
      missingUsageEntries: 0,
    }
  )
  return { rows, overflow }
}

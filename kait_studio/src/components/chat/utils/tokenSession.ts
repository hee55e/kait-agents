import type { TokenUsagePayload, TokenUsageTotals } from '../contracts/sse'

export interface TokenTotals {
  input_tokens: number
  output_tokens: number
  total_tokens: number
  cached_tokens: number
  reasoning_tokens: number
}

export interface TokenStepSummary extends TokenTotals {
  step: number
  iterations: number[]
  last_iteration: number | null
  processor_name: string | null
}

interface TokenEventRecord extends TokenTotals {
  step: number | null
  iteration: number | null
  processor_name: string | null
}

export interface TokenSessionState {
  version: 'v1'
  run_id: number
  base_totals: TokenTotals
  run_totals: TokenTotals
  totals: TokenTotals
  current_step: number | null
  current_iteration: number | null
  current_processor_name: string | null
  step_summaries: TokenStepSummary[]
  updated_at: string
  records: Record<string, TokenEventRecord>
}

function toNonNegativeInt(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) {
    return Math.max(0, Math.floor(value))
  }
  if (typeof value === 'string') {
    const parsed = Number(value)
    if (Number.isFinite(parsed)) return Math.max(0, Math.floor(parsed))
  }
  return null
}

function zeroTotals(): TokenTotals {
  return {
    input_tokens: 0,
    output_tokens: 0,
    total_tokens: 0,
    cached_tokens: 0,
    reasoning_tokens: 0,
  }
}

function cloneTotals(value?: TokenTotals | null): TokenTotals {
  const safe = value || zeroTotals()
  return {
    input_tokens: Math.max(0, safe.input_tokens || 0),
    output_tokens: Math.max(0, safe.output_tokens || 0),
    total_tokens: Math.max(0, safe.total_tokens || 0),
    cached_tokens: Math.max(0, safe.cached_tokens || 0),
    reasoning_tokens: Math.max(0, safe.reasoning_tokens || 0),
  }
}

function addTotals(base: TokenTotals, incoming: TokenTotals): TokenTotals {
  return {
    input_tokens: base.input_tokens + incoming.input_tokens,
    output_tokens: base.output_tokens + incoming.output_tokens,
    total_tokens: base.total_tokens + incoming.total_tokens,
    cached_tokens: base.cached_tokens + incoming.cached_tokens,
    reasoning_tokens: base.reasoning_tokens + incoming.reasoning_tokens,
  }
}

function maxTotals(base: TokenTotals | null, incoming: TokenTotals): TokenTotals {
  if (!base) return cloneTotals(incoming)
  return {
    input_tokens: Math.max(base.input_tokens, incoming.input_tokens),
    output_tokens: Math.max(base.output_tokens, incoming.output_tokens),
    total_tokens: Math.max(base.total_tokens, incoming.total_tokens),
    cached_tokens: Math.max(base.cached_tokens, incoming.cached_tokens),
    reasoning_tokens: Math.max(base.reasoning_tokens, incoming.reasoning_tokens),
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function normalizeUsageTotals(raw: unknown): TokenTotals | null {
  if (!isRecord(raw)) return null
  const inputTokens = toNonNegativeInt(raw.input_tokens)
  const outputTokens = toNonNegativeInt(raw.output_tokens)
  const totalTokens = toNonNegativeInt(raw.total_tokens)
  const cachedTokens = toNonNegativeInt(raw.cached_tokens ?? raw.cache_read_tokens)
  const reasoningTokens = toNonNegativeInt(raw.reasoning_tokens)
  if (
    inputTokens === null &&
    outputTokens === null &&
    totalTokens === null &&
    cachedTokens === null &&
    reasoningTokens === null
  ) {
    return null
  }
  const input = inputTokens ?? 0
  const output = outputTokens ?? 0
  const total = totalTokens ?? (input + output)
  return {
    input_tokens: input,
    output_tokens: output,
    total_tokens: total,
    cached_tokens: cachedTokens ?? 0,
    reasoning_tokens: reasoningTokens ?? 0,
  }
}

function resolveUsageTotals(source: Record<string, unknown>): TokenTotals | null {
  const tokenUsage = isRecord(source.token_usage)
    ? (source.token_usage as TokenUsagePayload)
    : null
  return (
    normalizeUsageTotals(source.usage as TokenUsageTotals | undefined) ||
    normalizeUsageTotals(source.totals as TokenUsageTotals | undefined) ||
    normalizeUsageTotals(tokenUsage?.totals) ||
    normalizeUsageTotals(tokenUsage?.usage) ||
    null
  )
}

function recomputeRunTotals(records: Record<string, TokenEventRecord>): TokenTotals {
  return Object.values(records).reduce<TokenTotals>((acc, item) => {
    acc.input_tokens += item.input_tokens
    acc.output_tokens += item.output_tokens
    acc.total_tokens += item.total_tokens
    acc.cached_tokens += item.cached_tokens
    acc.reasoning_tokens += item.reasoning_tokens
    return acc
  }, zeroTotals())
}

function recomputeStepSummaries(records: Record<string, TokenEventRecord>): TokenStepSummary[] {
  const byStep = new Map<number, TokenStepSummary>()
  Object.values(records).forEach((record) => {
    if (typeof record.step !== 'number' || record.step < 0) return
    const existing = byStep.get(record.step)
    if (!existing) {
      byStep.set(record.step, {
        step: record.step,
        input_tokens: record.input_tokens,
        output_tokens: record.output_tokens,
        total_tokens: record.total_tokens,
        cached_tokens: record.cached_tokens,
        reasoning_tokens: record.reasoning_tokens,
        iterations: typeof record.iteration === 'number' ? [record.iteration] : [],
        last_iteration: typeof record.iteration === 'number' ? record.iteration : null,
        processor_name: record.processor_name,
      })
      return
    }
    existing.input_tokens += record.input_tokens
    existing.output_tokens += record.output_tokens
    existing.total_tokens += record.total_tokens
    existing.cached_tokens += record.cached_tokens
    existing.reasoning_tokens += record.reasoning_tokens
    if (typeof record.iteration === 'number' && !existing.iterations.includes(record.iteration)) {
      existing.iterations.push(record.iteration)
    }
    if (typeof record.iteration === 'number') {
      existing.last_iteration = Math.max(existing.last_iteration ?? 0, record.iteration)
    }
    if (!existing.processor_name && record.processor_name) {
      existing.processor_name = record.processor_name
    }
  })
  return Array.from(byStep.values())
    .map((item) => ({ ...item, iterations: [...item.iterations].sort((a, b) => a - b) }))
    .sort((a, b) => a.step - b.step)
}

export function createEmptyTokenSessionState(runId: number = 0): TokenSessionState {
  return {
    version: 'v1',
    run_id: Math.max(0, runId),
    base_totals: zeroTotals(),
    run_totals: zeroTotals(),
    totals: zeroTotals(),
    current_step: null,
    current_iteration: null,
    current_processor_name: null,
    step_summaries: [],
    updated_at: new Date().toISOString(),
    records: {},
  }
}

export function beginTokenSessionRun(current?: TokenSessionState | null): TokenSessionState {
  const previous = current || createEmptyTokenSessionState()
  const mergedBase = addTotals(cloneTotals(previous.base_totals), cloneTotals(previous.run_totals))
  return {
    version: 'v1',
    run_id: Math.max(0, previous.run_id + 1),
    base_totals: mergedBase,
    run_totals: zeroTotals(),
    totals: cloneTotals(mergedBase),
    current_step: null,
    current_iteration: null,
    current_processor_name: null,
    step_summaries: [],
    updated_at: new Date().toISOString(),
    records: {},
  }
}

export function normalizeTokenSessionFromLedgerHistory(
  ledgerHistory: unknown,
  fallback?: TokenSessionState | null
): TokenSessionState | null {
  if (!isRecord(ledgerHistory)) return fallback || null
  const summary = isRecord(ledgerHistory.summary) ? ledgerHistory.summary : null
  if (!summary) return fallback || null

  const cumulativeInput = toNonNegativeInt(summary.cumulative_input_tokens)
  const cumulativeOutput = toNonNegativeInt(summary.cumulative_output_tokens)
  const cumulativeTotal = toNonNegativeInt(summary.cumulative_total_tokens)

  if (cumulativeInput === null && cumulativeOutput === null && cumulativeTotal === null) {
    return fallback || null
  }

  const input = cumulativeInput ?? 0
  const output = cumulativeOutput ?? 0
  const total = cumulativeTotal ?? (input + output)
  // Cache and reasoning are SUBSET counters of input/output, so they ride beside the
  // totals and are never added to them. They used to be hardcoded to 0 here, which
  // is why the session view could only ever show the live streaming turn's cache and
  // reported 0 for everything already persisted — a session's real cache-hit ratio
  // was unrecoverable even though the ledger stored every entry.
  const baseTotals: TokenTotals = {
    input_tokens: input,
    output_tokens: output,
    total_tokens: total,
    cached_tokens: toNonNegativeInt(summary.cumulative_cached_tokens) ?? 0,
    reasoning_tokens: toNonNegativeInt(summary.cumulative_reasoning_tokens) ?? 0,
  }

  const runId = fallback?.run_id ?? 0
  return {
    version: 'v1',
    run_id: runId,
    base_totals: baseTotals,
    run_totals: zeroTotals(),
    totals: cloneTotals(baseTotals),
    current_step: null,
    current_iteration: null,
    current_processor_name: null,
    step_summaries: [],
    updated_at: new Date().toISOString(),
    records: {},
  }
}

export function applyTokenUsageEventToSession(
  source: unknown,
  current?: TokenSessionState | null
): TokenSessionState | null {
  if (!isRecord(source)) return current || null
  const usage = resolveUsageTotals(source)
  if (!usage) return current || null

  const existing = current || createEmptyTokenSessionState()
  const tokenUsage = isRecord(source.token_usage)
    ? (source.token_usage as TokenUsagePayload)
    : null
  const step = toNonNegativeInt(source.step)
  const iteration = toNonNegativeInt(tokenUsage?.iteration ?? source.iteration)
  const processorName = typeof source.processor_name === 'string'
    ? source.processor_name
    : (existing.current_processor_name || null)

  const recordKey = `${existing.run_id}|${step ?? -1}|${iteration ?? -1}`
  const previousRecord = existing.records[recordKey] || null
  const merged = maxTotals(previousRecord, usage)
  const nextRecords = {
    ...existing.records,
    [recordKey]: {
      ...merged,
      step,
      iteration,
      processor_name: processorName,
    },
  }

  const nextRunTotals = recomputeRunTotals(nextRecords)
  const baseTotals = cloneTotals(existing.base_totals)
  const totals = addTotals(baseTotals, nextRunTotals)
  const stepSummaries = recomputeStepSummaries(nextRecords)

  return {
    version: 'v1',
    run_id: existing.run_id,
    base_totals: baseTotals,
    run_totals: nextRunTotals,
    totals,
    current_step: step ?? existing.current_step,
    current_iteration: iteration ?? existing.current_iteration,
    current_processor_name: processorName,
    step_summaries: stepSummaries,
    updated_at: new Date().toISOString(),
    records: nextRecords,
  }
}

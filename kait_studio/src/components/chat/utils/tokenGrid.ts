import type {
  ContextTokenTracePayload,
  TokenGridPayload,
  TokenGridSegment,
  TokenGridStats,
  TokenUsagePayload,
  TokenUsageTotals,
  ToolContextTracePayload,
} from '../contracts/sse'

export type TokenGridMetric = 'prompt_occupancy' | 'provider_usage'

export type PromptAccountingStatus = 'estimated' | 'estimated_with_unknown_opaque_replay' | 'measured' | string

export interface PromptAccountingState {
  status: PromptAccountingStatus | null
  count_policy: string | null
  tokenizer: string | null
  provider_measured: boolean | null
  tools_projection_known?: boolean | null
  estimated_visible_tokens: number | null
  opaque_replay_items: number
  opaque_replay_tokens: number | null
  opaque_replay_estimated_tokens: number
  opaque_estimator: string | null
  opaque_estimator_revision: string | null
  estimate_is_upper_bound: boolean | null
  message_tokens: number | null
  tool_definition_tokens: number | null
}

export interface TokenGridState {
  version: string
  scope: string

  metric: TokenGridMetric
  turn_metric: TokenGridMetric
  overflow_recovery_mode: string | null
  grid: TokenGridMetrics
  turn_grid: TokenGridMetrics
  iteration_grid: TokenGridMetrics | null
  segments: TokenGridSegment[]
  totals: TokenUsageTotals
  step: number | null
  processor_name: string | null
  iteration: number | null
  context_token_trace?: ContextTokenTracePayload | null
  tool_context_trace?: ToolContextTracePayload | null
  prompt_accounting?: PromptAccountingState | null
  updated_at: string
}

export interface TokenGridMetrics {
  used_tokens: number
  capacity_tokens: number | null
  remaining_tokens: number | null
  usage_percent: number | null
}

type TokenGridSource =
  | TokenGridPayload
  | (Record<string, unknown> & {
      token_usage?: TokenUsagePayload
      usage?: TokenUsageTotals
    })

const SEGMENT_KEY_ORDER = ['context', 'tools', 'input', 'output', 'cached', 'reasoning'] as const

const SEGMENT_PALETTE = new Set<string>(SEGMENT_KEY_ORDER)

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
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

function mergeTotals(
  base: TokenUsageTotals | null | undefined,
  incoming: TokenUsageTotals | null | undefined
): TokenUsageTotals {
  const merged: TokenUsageTotals = { ...(base || {}) }
  if (!incoming) return merged

  const pairs: Array<[keyof TokenUsageTotals, number | null]> = [
    ['input_tokens', toNonNegativeInt(incoming.input_tokens)],
    ['output_tokens', toNonNegativeInt(incoming.output_tokens)],
    ['total_tokens', toNonNegativeInt(incoming.total_tokens)],
    ['cached_tokens', toNonNegativeInt(incoming.cached_tokens ?? incoming.cache_read_tokens)],
    ['cache_creation_tokens', toNonNegativeInt(incoming.cache_creation_tokens ?? incoming.cache_write_tokens)],
    ['reasoning_tokens', toNonNegativeInt(incoming.reasoning_tokens)],
  ]

  pairs.forEach(([key, value]) => {
    if (value === null) return
    merged[key] = value
  })

  if (
    typeof merged.total_tokens !== 'number' &&
    typeof merged.input_tokens === 'number' &&
    typeof merged.output_tokens === 'number'
  ) {
    merged.total_tokens = merged.input_tokens + merged.output_tokens
  }

  return merged
}

function normalizeGrid(raw: unknown, totals: TokenUsageTotals, fallback?: TokenGridState | null): TokenGridMetrics {
  const grid = isRecord(raw) ? (raw as TokenGridStats) : {}
  const usedCandidate =
    toNonNegativeInt(grid.used_tokens) ??
    toNonNegativeInt(totals.total_tokens) ??
    toNonNegativeInt(totals.input_tokens) ??
    fallback?.grid.used_tokens ??
    0
  const capacity = toNonNegativeInt(grid.capacity_tokens) ?? fallback?.grid.capacity_tokens ?? null
  const remaining =
    toNonNegativeInt(grid.remaining_tokens) ??
    (capacity !== null ? Math.max(capacity - usedCandidate, 0) : fallback?.grid.remaining_tokens ?? null)
  const usagePercent =
    (typeof grid.usage_percent === 'number' && Number.isFinite(grid.usage_percent))
      ? Math.max(0, grid.usage_percent)
      : (capacity && capacity > 0
        ? Math.round((Math.max(0, usedCandidate / capacity) * 100) * 100) / 100
        : fallback?.grid.usage_percent ?? null)

  return {
    used_tokens: usedCandidate,
    capacity_tokens: capacity,
    remaining_tokens: remaining,
    usage_percent: usagePercent,
  }
}

function resolveIterationGrid(
  scope: string,
  currentGrid: TokenGridMetrics,
  promptTotal: number | null,
  promptCapacity: number | null
): TokenGridMetrics | null {
  if (promptTotal === null && promptCapacity === null && scope !== 'iteration') {
    return null
  }

  const usedTokens =
    promptTotal ??
    currentGrid.used_tokens
  const capacityTokens = promptCapacity ?? currentGrid.capacity_tokens ?? null
  const remainingTokens =
    capacityTokens !== null
      ? Math.max(capacityTokens - usedTokens, 0)
      : currentGrid.remaining_tokens
  const usagePercent =
    capacityTokens && capacityTokens > 0
      ? Math.round((Math.max(0, usedTokens / capacityTokens) * 100) * 100) / 100
      : currentGrid.usage_percent

  return {
    used_tokens: usedTokens,
    capacity_tokens: capacityTokens,
    remaining_tokens: remainingTokens,
    usage_percent: usagePercent,
  }
}

function resolveTurnGrid(
  totals: TokenUsageTotals,
  currentGrid: TokenGridMetrics,
  promptTotal: number | null,
  promptCapacity: number | null,
  fallback?: TokenGridState | null
): TokenGridMetrics {
  if (typeof promptTotal === 'number' && promptTotal >= 0) {
    const previousPeak = fallback?.turn_metric === 'prompt_occupancy'
      ? fallback.turn_grid.used_tokens
      : 0
    const usedTokens = Math.max(previousPeak, promptTotal)
    const capacityTokens =
      promptCapacity ??
      fallback?.turn_grid.capacity_tokens ??
      currentGrid.capacity_tokens ??
      null
    const remainingTokens =
      capacityTokens !== null
        ? Math.max(capacityTokens - usedTokens, 0)
        : null
    const usagePercent =
      capacityTokens && capacityTokens > 0
        ? Math.round((Math.max(0, usedTokens / capacityTokens) * 100) * 100) / 100
        : null
    return {
      used_tokens: usedTokens,
      capacity_tokens: capacityTokens,
      remaining_tokens: remainingTokens,
      usage_percent: usagePercent,
    }
  }
  return {
    used_tokens:
      toNonNegativeInt(totals.total_tokens) ??
      toNonNegativeInt(totals.input_tokens) ??
      currentGrid.used_tokens,
    capacity_tokens: null,
    remaining_tokens: null,
    usage_percent: null,
  }
}

function normalizeSegments(raw: unknown, totals: TokenUsageTotals): TokenGridSegment[] {
  const rawSegments = Array.isArray(raw) ? raw : []
  const cleaned: TokenGridSegment[] = rawSegments
    .map((segment) => {
      if (!isRecord(segment)) return null
      const key = String(segment.key || '').trim().toLowerCase()
      const tokens = toNonNegativeInt(segment.tokens)
      if (!key || tokens === null || tokens <= 0) return null
      return { key, tokens }
    })
    .filter((segment): segment is TokenGridSegment => segment !== null)

  if (cleaned.length > 0) return cleaned

  const derived: TokenGridSegment[] = []
  const map: Array<[string, number | undefined]> = [
    ['input', totals.input_tokens],
    ['output', totals.output_tokens],
    ['cached', totals.cached_tokens],
    ['reasoning', totals.reasoning_tokens],
  ]
  map.forEach(([key, value]) => {
    if (typeof value !== 'number' || value <= 0) return
    derived.push({ key, tokens: value })
  })
  return derived
}

function upsertSegment(
  segments: TokenGridSegment[],
  key: string,
  tokens: number | null,
  options?: { replace?: boolean }
): void {
  if (tokens === null || tokens <= 0) return
  const existingIndex = segments.findIndex((segment) => segment.key === key)
  if (existingIndex === -1) {
    segments.push({ key, tokens })
    return
  }
  if (options?.replace) {
    segments[existingIndex] = { ...segments[existingIndex], tokens }
  }
}

function reorderSegments(segments: TokenGridSegment[]): TokenGridSegment[] {
  return [...segments].sort((a, b) => {
    const aIndex = SEGMENT_KEY_ORDER.indexOf(a.key as (typeof SEGMENT_KEY_ORDER)[number])
    const bIndex = SEGMENT_KEY_ORDER.indexOf(b.key as (typeof SEGMENT_KEY_ORDER)[number])
    const safeA = aIndex === -1 ? SEGMENT_KEY_ORDER.length : aIndex
    const safeB = bIndex === -1 ? SEGMENT_KEY_ORDER.length : bIndex
    if (safeA !== safeB) return safeA - safeB
    return b.tokens - a.tokens
  })
}

function normalizeScope(value: unknown, fallback?: TokenGridState | null): string {
  if (typeof value === 'string' && value.trim().length > 0) return value
  return fallback?.scope || 'turn'
}

function normalizeVersion(value: unknown, fallback?: TokenGridState | null): string {
  if (typeof value === 'string' && value.trim().length > 0) return value
  return fallback?.version || 'v1'
}

function normalizeOverflowRecoveryMode(value: unknown, fallback?: TokenGridState | null): string | null {
  if (typeof value !== 'string') return fallback?.overflow_recovery_mode || null
  const normalized = value.trim().toLowerCase()
  if (normalized === 'compaction' || normalized === 'trim') return normalized
  return fallback?.overflow_recovery_mode || null
}

function parseTokenUsage(usageValue: unknown): TokenUsagePayload | null {
  if (!isRecord(usageValue)) return null
  return usageValue as TokenUsagePayload
}

function parseContextTokenTrace(value: unknown): ContextTokenTracePayload | null {
  if (!isRecord(value)) return null
  return value as ContextTokenTracePayload
}

function parseToolContextTrace(value: unknown): ToolContextTracePayload | null {
  if (!isRecord(value)) return null
  return value as ToolContextTracePayload
}

function resolveContextTokenTrace(
  source: TokenGridSource,
  tokenUsage: TokenUsagePayload | null
): ContextTokenTracePayload | null {
  return (
    parseContextTokenTrace((source as { context_token_trace?: unknown }).context_token_trace) ||
    parseContextTokenTrace(tokenUsage?.context) ||
    null
  )
}

function resolveToolContextTrace(
  source: TokenGridSource,
  tokenUsage: TokenUsagePayload | null
): ToolContextTracePayload | null {
  return (
    parseToolContextTrace((source as { tool_context_trace?: unknown }).tool_context_trace) ||
    parseToolContextTrace(tokenUsage?.tool_context) ||
    null
  )
}

function resolveToolContextTokens(trace: ToolContextTracePayload | null): number | null {
  if (!trace) return null
  const totals = isRecord(trace.totals) ? trace.totals : null
  return (
    toNonNegativeInt(trace.applied_payload_tokens) ??
    toNonNegativeInt(totals?.payload_tokens) ??
    toNonNegativeInt(trace.estimated_tokens) ??
    null
  )
}

function getPromptCapacity(prompt: unknown): number | null {
  if (!isRecord(prompt)) return null
  const limits = prompt.limits
  if (!isRecord(limits)) return null
  return (
    toNonNegativeInt(limits.prompt_budget) ??
    toNonNegativeInt(limits.input_limit) ??
    null
  )
}

function toOptionalText(value: unknown): string | null {
  return typeof value === 'string' && value.trim().length > 0 ? value.trim() : null
}

function toOptionalBoolean(value: unknown): boolean | null {
  return typeof value === 'boolean' ? value : null
}

function normalizePromptAccounting(prompt: Record<string, unknown>): PromptAccountingState | null {
  const rawAccounting = isRecord(prompt.accounting) ? prompt.accounting : null
  if (!rawAccounting) return null

  return {
    status: toOptionalText(rawAccounting.status),
    count_policy: toOptionalText(rawAccounting.count_policy),
    tokenizer: toOptionalText(rawAccounting.tokenizer),
    provider_measured: toOptionalBoolean(rawAccounting.provider_measured),
    tools_projection_known: toOptionalBoolean(rawAccounting.tools_projection_known),
    estimated_visible_tokens: toNonNegativeInt(rawAccounting.estimated_visible_tokens),
    opaque_replay_items: toNonNegativeInt(rawAccounting.opaque_replay_items) ?? 0,
    opaque_replay_tokens: toNonNegativeInt(rawAccounting.opaque_replay_tokens),
    opaque_replay_estimated_tokens: toNonNegativeInt(rawAccounting.opaque_replay_estimated_tokens) ?? 0,
    opaque_estimator: toOptionalText(rawAccounting.opaque_estimator),
    opaque_estimator_revision: toOptionalText(rawAccounting.opaque_estimator_revision),
    estimate_is_upper_bound: toOptionalBoolean(rawAccounting.estimate_is_upper_bound),
    message_tokens:
      toNonNegativeInt(prompt.message_tokens) ??
      toNonNegativeInt(rawAccounting.message_tokens),
    tool_definition_tokens:
      toNonNegativeInt(prompt.tool_definition_tokens) ??
      toNonNegativeInt(rawAccounting.tool_definition_tokens),
  }
}

function buildState(
  source: TokenGridSource,
  fallback?: TokenGridState | null
): TokenGridState {
  const scope = normalizeScope((source as { scope?: unknown }).scope, fallback)
  const tokenUsage = parseTokenUsage((source as { token_usage?: unknown }).token_usage)
  const totals = mergeTotals(
    fallback?.totals,
    mergeTotals(
      source.totals as TokenUsageTotals | undefined,
      mergeTotals(
        source.usage as TokenUsageTotals | undefined,
        tokenUsage?.totals || tokenUsage?.usage
      )
    )
  )

  const sourceContextTokenTrace = resolveContextTokenTrace(source, tokenUsage)
  const sourceToolContextTrace = resolveToolContextTrace(source, tokenUsage)
  const contextTokenTrace = sourceContextTokenTrace ?? fallback?.context_token_trace ?? null
  const toolContextTrace = sourceToolContextTrace ?? fallback?.tool_context_trace ?? null
  const contextEstimated = contextTokenTrace && isRecord(contextTokenTrace.totals)
    ? toNonNegativeInt((contextTokenTrace.totals as Record<string, unknown>).estimated_tokens)
    : null
  const toolsEstimated =
    resolveToolContextTokens(toolContextTrace) ??
    (tokenUsage && isRecord(tokenUsage.tools)
      ? toNonNegativeInt(tokenUsage.tools.estimated_tokens)
      : null)

  const sourceSegments = normalizeSegments((source as { segments?: unknown }).segments, totals)
  const injectedSegments = [...sourceSegments]
  upsertSegment(injectedSegments, 'context', contextEstimated)
  upsertSegment(injectedSegments, 'tools', toolsEstimated, { replace: toolContextTrace !== null })

  const step = toNonNegativeInt((source as { step?: unknown }).step)
  const processor =
    typeof (source as { processor_name?: unknown }).processor_name === 'string'
      ? ((source as { processor_name?: string }).processor_name || null)
      : (fallback?.processor_name || null)
  const iteration =
    toNonNegativeInt((source as { iteration?: unknown }).iteration) ??
    toNonNegativeInt(tokenUsage?.iteration) ??
    fallback?.iteration ??
    null

  const rootPrompt = isRecord((source as { prompt_snapshot?: unknown }).prompt_snapshot)
    ? ((source as { prompt_snapshot?: Record<string, unknown> }).prompt_snapshot || null)
    : null
  const tokenUsagePrompt = tokenUsage && isRecord(tokenUsage.prompt) ? tokenUsage.prompt : null
  const prompt = tokenUsagePrompt || rootPrompt
  const sourceHasPromptSnapshot = tokenUsagePrompt !== null || rootPrompt !== null
  const promptAccounting = prompt
    ? normalizePromptAccounting(prompt)
    : (sourceHasPromptSnapshot ? null : fallback?.prompt_accounting ?? null)
  const currentGrid = normalizeGrid((source as { grid?: unknown }).grid, totals, fallback)
  const promptTotal = prompt ? toNonNegativeInt(prompt.total_tokens) : null
  const promptCapacity = getPromptCapacity(prompt)
  const hasPromptOccupancy = promptTotal !== null
  const turnGrid = resolveTurnGrid(totals, currentGrid, promptTotal, promptCapacity, fallback)
  const iterationGrid = resolveIterationGrid(
    scope,
    currentGrid,
    promptTotal,
    promptCapacity
  )
  const activeGrid =
    scope === 'iteration'
      ? (iterationGrid || turnGrid)
      : turnGrid

  const turnMetric: TokenGridMetric = hasPromptOccupancy ? 'prompt_occupancy' : 'provider_usage'
  const activeMetric: TokenGridMetric =
    scope === 'iteration' && iterationGrid ? 'prompt_occupancy' : turnMetric

  return {
    version: normalizeVersion((source as { version?: unknown }).version, fallback),
    scope,

    metric: activeMetric,
    turn_metric: turnMetric,
    overflow_recovery_mode: normalizeOverflowRecoveryMode(
      (source as { overflow_recovery_mode?: unknown }).overflow_recovery_mode ??
        tokenUsage?.overflow_recovery_mode,
      fallback
    ),
    grid: activeGrid,
    turn_grid: turnGrid,
    iteration_grid: iterationGrid,
    segments: reorderSegments(injectedSegments.filter((segment) => SEGMENT_PALETTE.has(segment.key) || segment.tokens > 0)),
    totals,
    step: step ?? fallback?.step ?? null,
    processor_name: processor,
    iteration,
    context_token_trace: contextTokenTrace,
    tool_context_trace: toolContextTrace,
    prompt_accounting: promptAccounting,
    updated_at: new Date().toISOString(),
  }
}

export function normalizeTokenGridFromEvent(
  source: unknown,
  fallback?: TokenGridState | null
): TokenGridState | null {
  if (!isRecord(source)) return null
  return buildState(source as TokenGridSource, fallback)
}

export function normalizeTokenGridFromUsageEvent(
  source: unknown,
  fallback?: TokenGridState | null
): TokenGridState | null {
  if (!isRecord(source)) return null
  const usage = isRecord(source.usage) ? source.usage : null
  const tokenUsage = isRecord(source.token_usage) ? source.token_usage : null
  const totals = isRecord(source.totals) ? source.totals : null
  const grid = isRecord(source.grid) ? source.grid : null
  const promptSnapshot = isRecord(source.prompt_snapshot)
    ? source.prompt_snapshot
    : (tokenUsage !== null && isRecord(tokenUsage.prompt) ? tokenUsage.prompt : null)
  const hasContextTokenTrace =
    isRecord(source.context_token_trace) ||
    (tokenUsage !== null && isRecord(tokenUsage.context))
  const hasToolContextTrace =
    isRecord(source.tool_context_trace) ||
    (tokenUsage !== null && isRecord(tokenUsage.tool_context))
  const hasUsage =
    (usage !== null && Object.keys(usage).length > 0) ||
    (tokenUsage !== null && Object.keys(tokenUsage).length > 0) ||
    (totals !== null && Object.keys(totals).length > 0) ||
    (grid !== null && Object.keys(grid).length > 0) ||
    promptSnapshot !== null ||
    hasContextTokenTrace ||
    hasToolContextTrace
  if (!hasUsage) return null
  return buildState(source as TokenGridSource, fallback)
}

export function extractTokenGridFromMetadata(
  metadata: unknown,
  fallback?: TokenGridState | null
): TokenGridState | null {
  if (!isRecord(metadata)) return null

  const responseMetadata = isRecord(metadata.response_metadata)
    ? (metadata.response_metadata as Record<string, unknown>)
    : null

  const candidate = {
    token_usage: metadata.token_usage || responseMetadata?.token_usage,
    usage: metadata.usage || responseMetadata?.usage,
    totals: metadata.totals || responseMetadata?.totals,
    context_token_trace: metadata.context_token_trace || responseMetadata?.context_token_trace,
    tool_context_trace: metadata.tool_context_trace || responseMetadata?.tool_context_trace,
    prompt_snapshot: metadata.prompt_snapshot || responseMetadata?.prompt_snapshot,
    overflow_recovery_mode: metadata.overflow_recovery_mode || responseMetadata?.overflow_recovery_mode,
    step: metadata.step || responseMetadata?.step,
    processor_name: metadata.processor_name || responseMetadata?.processor_name,
    iteration: metadata.iteration || responseMetadata?.iteration,
  }

  return normalizeTokenGridFromUsageEvent(candidate, fallback)
}

export function extractLatestTokenGridFromMessages(
  messages: Array<{ metadata?: unknown } | null | undefined>
): TokenGridState | null {
  let current: TokenGridState | null = null
  messages.forEach((message) => {
    if (!message) return
    const next = extractTokenGridFromMetadata(message.metadata, current)
    if (next) current = next
  })
  return current
}

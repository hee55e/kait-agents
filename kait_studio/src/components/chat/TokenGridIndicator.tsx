import { ChevronDown, ChevronRight, Gauge, Grid2x2 } from 'lucide-react'
import { memo, useEffect, useState, type CSSProperties } from 'react'
import { useTranslation, type TranslationKey, type UseTranslationReturn } from '../../locales'

import type { ContextTokenTracePayload, ContextTokenTracePart, ToolContextTracePayload, ToolContextTraceTool } from './contracts/sse'
import type { TokenGridMetrics, TokenGridState } from './utils/tokenGrid'
import type { TokenSessionState, TokenTotals } from './utils/tokenSession'

const SEGMENT_META: Record<string, { labelKey: TranslationKey; barClass: string; chipClass: string }> = {
  context: {
    labelKey: 'chat.tokens.context',
    barClass: 'bg-sky-400/80',
    chipClass: 'bg-sky-500/10 text-sky-300 border-sky-500/30',
  },
  tools: {
    labelKey: 'chat.tokens.tools',
    barClass: 'bg-indigo-400/80',
    chipClass: 'bg-indigo-500/10 text-indigo-300 border-indigo-500/30',
  },
  input: {
    labelKey: 'chat.tokens.input',
    barClass: 'bg-emerald-400/80',
    chipClass: 'bg-emerald-500/10 text-emerald-300 border-emerald-500/30',
  },
  output: {
    labelKey: 'chat.tokens.output',
    barClass: 'bg-amber-400/80',
    chipClass: 'bg-amber-500/10 text-amber-300 border-amber-500/30',
  },
  cached: {
    labelKey: 'chat.tokens.cached',
    barClass: 'bg-cyan-400/80',
    chipClass: 'bg-cyan-500/10 text-cyan-300 border-cyan-500/30',
  },
  reasoning: {
    labelKey: 'chat.tokens.thinking',
    barClass: 'bg-fuchsia-400/80',
    chipClass: 'bg-fuchsia-500/10 text-fuchsia-300 border-fuchsia-500/30',
  },
}

const DEFAULT_SEGMENT_STYLE: { labelKey: TranslationKey; barClass: string; chipClass: string } = {
  labelKey: 'chat.tokens.other',
  barClass: 'bg-zinc-400/80',
  chipClass: 'bg-zinc-500/10 text-zinc-300 border-zinc-500/30',
}

const CONTEXT_TRACE_PREVIEW_LIMIT = 8
const TOOL_TRACE_PREVIEW_LIMIT = 6
const BOUND_TOOL_PREVIEW_LIMIT = 8

const COMPACT_TONE_ACCENTS = {
  muted: 'color-mix(in srgb, var(--text-secondary) 76%, transparent)',
  ok: 'oklch(0.74 0.19 148)',
  warn: 'oklch(0.78 0.16 88)',
  danger: 'oklch(0.68 0.2 24)',
  accent: 'color-mix(in srgb, var(--accent-primary) 86%, var(--material-rim-highlight) 10%)',
} as const

type UsageTone = 'muted' | 'ok' | 'warn' | 'danger'

interface CompactStatCard {
  key: string
  label: string
  value: string
  percent: number
  barClass: string
}

function formatTokenCount(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return '-'
  return value.toLocaleString()
}

function formatCompactTokenCount(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return '--'
  if (value >= 1_000_000) {
    const compact = value >= 10_000_000 ? (value / 1_000_000).toFixed(0) : (value / 1_000_000).toFixed(1)
    return `${compact.replace(/\.0$/, '')}M`
  }
  if (value >= 1_000) {
    const compact = value >= 10_000 ? (value / 1_000).toFixed(0) : (value / 1_000).toFixed(1)
    return `${compact.replace(/\.0$/, '')}k`
  }
  return `${Math.round(value)}`
}

function toNonNegativeNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return Math.max(0, Math.floor(value))
  if (typeof value === 'string') {
    const parsed = Number(value)
    if (Number.isFinite(parsed)) return Math.max(0, Math.floor(parsed))
  }
  return null
}

function formatTraceMetric(value: unknown, suffix = ''): string {
  const normalized = toNonNegativeNumber(value)
  if (normalized === null) return '-'
  return `${formatTokenCount(normalized)}${suffix}`
}

function resolvePromptAccountingLabel(
  tokenGrid: TokenGridState | null | undefined,
  t: UseTranslationReturn['t']
): string | null {
  if (!tokenGrid || tokenGrid.metric !== 'prompt_occupancy') return null
  if (tokenGrid.prompt_accounting?.provider_measured === true) {
    return t('chat.tokens.providerMeasuredInput')
  }
  if (tokenGrid.prompt_accounting) {
    return t('chat.tokens.estimatedContext')
  }
  return t('chat.tokens.contextEstimateProvenanceUnavailable')
}

function PromptAccountingNotice({ tokenGrid }: { tokenGrid: TokenGridState }) {
  const { t } = useTranslation()
  const accounting = tokenGrid.prompt_accounting
  if (tokenGrid.metric !== 'prompt_occupancy') return null

  const label = resolvePromptAccountingLabel(tokenGrid, t)
  const toolDefinitionTokens = accounting?.tool_definition_tokens ?? null
  const messageTokens = accounting?.message_tokens ?? null
  const opaqueItems = accounting?.opaque_replay_items ?? 0
  const hasUnknownOpaqueReplay = accounting?.status === 'estimated_with_unknown_opaque_replay' && opaqueItems > 0

  return (
    <div className="mt-2 rounded-lg border border-ide-border/70 px-2.5 py-2 text-[10px] text-ide-muted" aria-label={label || undefined}>
      <div className="font-semibold text-ide-text">{label}</div>
      {accounting ? (
        <div className="mt-1 space-y-1">
          {toolDefinitionTokens !== null && (
            <div>
              {t(accounting?.tools_projection_known === false
                ? 'chat.tokens.toolDefinitionsProjectionUnknown'
                : 'chat.tokens.toolDefinitionsIncludedOnce')}
              <span className="ml-1 text-ide-text">{formatTokenCount(toolDefinitionTokens)}</span>
            </div>
          )}
          {messageTokens !== null && (
            <div>{t('chat.tokens.messageContextCount', { count: formatTokenCount(messageTokens) })}</div>
          )}
          {hasUnknownOpaqueReplay && (
            <div>
              <span>{t('chat.tokens.opaqueReplayEstimate', { count: opaqueItems })}</span>
              {accounting.opaque_replay_estimated_tokens > 0 && (
                <span className="ml-1">{t('chat.tokens.opaqueReplayIncluded', { count: formatTokenCount(accounting.opaque_replay_estimated_tokens) })}</span>
              )}
            </div>
          )}
        </div>
      ) : (
        <div className="mt-1">{t('chat.tokens.legacyPromptAccountingUnavailable')}</div>
      )}
    </div>
  )
}

function resolveContextTraceTokens(trace: ContextTokenTracePayload | null | undefined): number | null {
  if (!trace) return null
  return toNonNegativeNumber(trace.totals?.estimated_tokens)
}

function resolveToolTracePayloadTokens(trace: ToolContextTracePayload | null | undefined): number | null {
  if (!trace) return null
  return (
    toNonNegativeNumber(trace.applied_payload_tokens) ??
    toNonNegativeNumber(trace.totals?.payload_tokens) ??
    toNonNegativeNumber(trace.estimated_tokens) ??
    null
  )
}

function resolveContextPartLabel(part: ContextTokenTracePart, index: number, t: UseTranslationReturn['t']): string {
  const source = typeof part.source === 'string' && part.source.trim().length > 0
    ? part.source.trim()
    : null
  const type = typeof part.type === 'string' && part.type.trim().length > 0
    ? part.type.trim()
    : null
  return source || type || t('chat.tokens.contextPart', { count: index + 1 })
}

function resolveContextPartMeta(part: ContextTokenTracePart, t: UseTranslationReturn['t']): string {
  return [part.type, typeof part.order === 'number' ? t('chat.tokens.order', { count: part.order }) : null]
    .filter((value): value is string => typeof value === 'string' && value.trim().length > 0)
    .join(' · ')
}

function ContextTokenTracePanel({ trace }: { trace: ContextTokenTracePayload }) {
  const { t } = useTranslation()
  const [showAllParts, setShowAllParts] = useState(false)
  const payloadTokens = resolveContextTraceTokens(trace)
  const parts = Array.isArray(trace.parts) ? trace.parts : []
  const hiddenPartCount = Math.max(parts.length - CONTEXT_TRACE_PREVIEW_LIMIT, 0)
  const visibleParts = showAllParts ? parts : parts.slice(0, CONTEXT_TRACE_PREVIEW_LIMIT)

  useEffect(() => {
    setShowAllParts(false)
  }, [parts.length])

  return (
    <details className="token-footprint-panel mt-2 rounded-lg border border-ide-border/70 p-2.5 text-[10px] text-ide-muted">
      <summary className="cursor-pointer text-[11px] font-semibold text-ide-text">{t('chat.tokens.contextBuilderFootprint')}</summary>
      <p className="mt-1" title={trace.basis || undefined}>{t('chat.tokens.contextBuilderLocalEstimate')}</p>

      <div className="mt-2 grid grid-cols-2 gap-1.5 sm:grid-cols-4">
        <div className="token-footprint-stat rounded-md border border-ide-border/60 px-2 py-1.5">
          <div className="token-footprint-stat__label uppercase tracking-[0.14em]">{t('chat.tokens.estimated')}</div>
          <div className="mt-0.5 font-semibold text-ide-text">{formatTokenCount(payloadTokens)}</div>
        </div>
        <div className="token-footprint-stat rounded-md border border-ide-border/60 px-2 py-1.5">
          <div className="token-footprint-stat__label uppercase tracking-[0.14em]">{t('chat.tokens.parts')}</div>
          <div className="mt-0.5 font-semibold text-ide-text">
            {formatTokenCount(toNonNegativeNumber(trace.totals?.part_count) ?? parts.length)}
          </div>
        </div>
        <div className="token-footprint-stat rounded-md border border-ide-border/60 px-2 py-1.5">
          <div className="token-footprint-stat__label uppercase tracking-[0.14em]">{t('chat.tokens.sources')}</div>
          <div className="mt-0.5 font-semibold text-ide-text">
            {formatTokenCount(trace.by_source && typeof trace.by_source === 'object' ? Object.keys(trace.by_source).length : null)}
          </div>
        </div>
        <div className="token-footprint-stat rounded-md border border-ide-border/60 px-2 py-1.5">
          <div className="token-footprint-stat__label uppercase tracking-[0.14em]">{t('chat.tokens.types')}</div>
          <div className="mt-0.5 font-semibold text-ide-text">
            {formatTokenCount(trace.by_type && typeof trace.by_type === 'object' ? Object.keys(trace.by_type).length : null)}
          </div>
        </div>
      </div>

      {visibleParts.length > 0 && (
        <div className="mt-2 space-y-1.5">
          {visibleParts.map((part, index) => {
            const name = resolveContextPartLabel(part, index, t)
            const meta = resolveContextPartMeta(part, t)
            return (
              <div key={`${name}-${index}`} className="token-footprint-tool-row grid grid-cols-[minmax(0,1fr)_auto] gap-2 rounded-md border border-ide-border/60 px-2 py-1.5">
                <div className="min-w-0">
                  <div className="truncate font-medium text-ide-text" title={name}>{name}</div>
                  {meta && <div className="truncate" title={meta}>{meta}</div>}
                </div>
                <div className="text-right font-semibold text-ide-text">
                  {formatTokenCount(toNonNegativeNumber(part.estimated_tokens))}
                </div>
              </div>
            )
          })}
          {hiddenPartCount > 0 && (
            <button
              type="button"
              className="token-footprint-more"
              onClick={() => setShowAllParts((value) => !value)}
              aria-expanded={showAllParts}
              aria-label={showAllParts ? t('chat.tokens.fewerContextBuilderEntries') : t('chat.tokens.moreContextBuilderEntries', { count: hiddenPartCount })}
            >
              {showAllParts ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
              <span>{showAllParts ? t('chat.tokens.fewerContextEntries') : t('chat.tokens.moreContextEntries', { count: hiddenPartCount })}</span>
            </button>
          )}
        </div>
      )}
    </details>
  )
}

function resolveToolTraceName(tool: ToolContextTraceTool, index: number, t: UseTranslationReturn['t']): string {
  const name = typeof tool.name === 'string' && tool.name.trim().length > 0
    ? tool.name.trim()
    : null
  return name || t('chat.tokens.tool', { count: index + 1 })
}

function ToolContextFallbackPanel({ tokens }: { tokens: number }) {
  const { t } = useTranslation()
  return (
    <div className="token-footprint-panel mt-2 rounded-lg border border-amber-500/25 bg-amber-500/10 p-2.5 text-[10px] text-ide-muted" aria-label={t('chat.tokens.toolFootprint')}>
      <div className="token-footprint-panel__header flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="token-footprint-panel__title text-[11px] font-semibold text-ide-text">{t('chat.tokens.toolFootprint')}</div>
          <div className="token-footprint-panel__subtitle mt-0.5 truncate" title={t('chat.tokens.fallbackSegment')}>
            {t('chat.tokens.fallbackSegment')}
          </div>
        </div>
        <div className="flex shrink-0 flex-wrap justify-end gap-1">
          <span className="token-footprint-panel__badge token-footprint-panel__badge--primary rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 font-semibold text-amber-200">
            {formatCompactTokenCount(tokens)} {t('chat.tokens.tokens')}
          </span>
          <span className="token-footprint-panel__badge rounded-full border border-ide-border/70 px-2 py-0.5">
            {t('chat.tokens.segmentNotBilling')}
          </span>
        </div>
      </div>
      <div className="token-footprint-tool-row mt-2 rounded-md border border-ide-border/60 px-2 py-1.5">
        {t('chat.tokens.toolFallbackDescription')}
      </div>
    </div>
  )
}

function ToolContextTracePanel({ trace }: { trace: ToolContextTracePayload }) {
  const { t } = useTranslation()
  const [showAllTools, setShowAllTools] = useState(false)
  const payloadTokens = resolveToolTracePayloadTokens(trace)
  const tools = Array.isArray(trace.tools) ? trace.tools : []
  const boundToolNames = Array.isArray(trace.bound_tool_names)
    ? trace.bound_tool_names.filter((name): name is string => typeof name === 'string' && name.trim().length > 0)
    : []
  const hiddenToolCount = Math.max(tools.length - TOOL_TRACE_PREVIEW_LIMIT, 0)
  const visibleTools = showAllTools ? tools : tools.slice(0, TOOL_TRACE_PREVIEW_LIMIT)
  const hiddenBoundToolCount = Math.max(boundToolNames.length - BOUND_TOOL_PREVIEW_LIMIT, 0)
  const visibleBoundToolNames = showAllTools ? boundToolNames : boundToolNames.slice(0, BOUND_TOOL_PREVIEW_LIMIT)
  const billingBadge = trace.billing_equivalent === false
    ? t('chat.tokens.footprintNotBilling')
    : (trace.billing_equivalent === true ? t('chat.tokens.billingEquivalent') : t('chat.tokens.localFootprint'))
  const requestPath = [trace.request_field, trace.request_payload_path]
    .filter((value): value is string => typeof value === 'string' && value.trim().length > 0)
    .join(' · ')

  useEffect(() => {
    setShowAllTools(false)
  }, [tools.length, boundToolNames.length])

  return (
    <div className="token-footprint-panel mt-2 rounded-lg border border-indigo-500/25 bg-indigo-500/10 p-2.5 text-[10px] text-ide-muted" aria-label={t('chat.tokens.toolFootprint')}>
      <div className="token-footprint-panel__header flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="token-footprint-panel__title text-[11px] font-semibold text-ide-text">{t('chat.tokens.toolFootprint')}</div>
          <div className="token-footprint-panel__subtitle mt-0.5 truncate" title={requestPath || trace.basis || t('chat.tokens.providerNativePayload')}>
            {requestPath || trace.basis || t('chat.tokens.providerNativePayload')}
          </div>
        </div>
        <div className="flex shrink-0 flex-wrap justify-end gap-1">
          <span className="token-footprint-panel__badge token-footprint-panel__badge--primary rounded-full border border-indigo-500/30 bg-indigo-500/10 px-2 py-0.5 font-semibold text-indigo-200">
            {formatCompactTokenCount(payloadTokens)} {t('chat.tokens.tokens')}
          </span>
          <span className="token-footprint-panel__badge rounded-full border border-ide-border/70 px-2 py-0.5">
            {billingBadge}
          </span>
        </div>
      </div>

      <div className="mt-2 grid grid-cols-2 gap-1.5 sm:grid-cols-4">
        <div className="token-footprint-stat rounded-md border border-ide-border/60 px-2 py-1.5">
          <div className="token-footprint-stat__label uppercase tracking-[0.14em]">{t('chat.tokens.payload')}</div>
          <div className="mt-0.5 font-semibold text-ide-text">{formatTokenCount(payloadTokens)}</div>
        </div>
        <div className="token-footprint-stat rounded-md border border-ide-border/60 px-2 py-1.5">
          <div className="token-footprint-stat__label uppercase tracking-[0.14em]">{t('chat.tokens.tools')}</div>
          <div className="mt-0.5 font-semibold text-ide-text">
            {formatTokenCount(toNonNegativeNumber(trace.bound_tool_count) ?? trace.tools?.length ?? boundToolNames.length)}
          </div>
        </div>
        <div className="token-footprint-stat rounded-md border border-ide-border/60 px-2 py-1.5">
          <div className="token-footprint-stat__label uppercase tracking-[0.14em]">{t('chat.tokens.bytes')}</div>
          <div className="mt-0.5 font-semibold text-ide-text">
            {formatTraceMetric(trace.payload_bytes ?? trace.totals?.payload_bytes)}
          </div>
        </div>
        <div className="token-footprint-stat rounded-md border border-ide-border/60 px-2 py-1.5">
          <div className="token-footprint-stat__label uppercase tracking-[0.14em]">{t('chat.tokens.lines')}</div>
          <div className="mt-0.5 font-semibold text-ide-text">
            {formatTraceMetric(trace.payload_lines ?? trace.totals?.payload_lines)}
          </div>
        </div>
      </div>

      {visibleTools.length > 0 ? (
        <div className="mt-2 space-y-1.5">
          {visibleTools.map((tool, index) => {
            const name = resolveToolTraceName(tool, index, t)
            const meta = [tool.kind, tool.json_path]
              .filter((value): value is string => typeof value === 'string' && value.trim().length > 0)
              .join(' · ')
            return (
              <div key={`${name}-${index}`} className="token-footprint-tool-row grid grid-cols-[minmax(0,1fr)_auto] gap-2 rounded-md border border-ide-border/60 px-2 py-1.5">
                <div className="min-w-0">
                  <div className="truncate font-medium text-ide-text" title={name}>{name}</div>
                  {meta && <div className="truncate" title={meta}>{meta}</div>}
                </div>
                <div className="text-right font-semibold text-ide-text">
                  {formatTokenCount(toNonNegativeNumber(tool.tokens))}
                </div>
              </div>
            )
          })}
          {hiddenToolCount > 0 && (
            <button
              type="button"
              className="token-footprint-more"
              onClick={() => setShowAllTools((value) => !value)}
              aria-expanded={showAllTools}
              aria-label={showAllTools ? t('chat.tokens.fewerToolEntries') : t('chat.tokens.moreToolEntries', { count: hiddenToolCount })}
            >
              {showAllTools ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
              <span>{showAllTools ? t('chat.tokens.fewerTools') : t('chat.tokens.moreTools', { count: hiddenToolCount })}</span>
            </button>
          )}
        </div>
      ) : boundToolNames.length > 0 ? (
        <div className="mt-2 flex flex-wrap gap-1">
          {visibleBoundToolNames.map((name) => (
            <span key={name} className="token-footprint-bound-tool rounded-full border border-ide-border/70 px-2 py-0.5 text-ide-text">
              {name}
            </span>
          ))}
          {hiddenBoundToolCount > 0 && (
            <button
              type="button"
              className="token-footprint-more token-footprint-more--inline"
              onClick={() => setShowAllTools((value) => !value)}
              aria-expanded={showAllTools}
              aria-label={showAllTools ? t('chat.tokens.fewerBoundTools') : t('chat.tokens.moreBoundTools', { count: hiddenBoundToolCount })}
            >
              {showAllTools ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
              <span>{showAllTools ? t('chat.tokens.showFewer') : t('chat.tokens.moreCount', { count: hiddenBoundToolCount })}</span>
            </button>
          )}
        </div>
      ) : trace.omitted_reason ? (
        <div className="token-footprint-tool-row mt-2 rounded-md border border-ide-border/60 px-2 py-1.5">
          {t('chat.tokens.omitted', { reason: trace.omitted_reason })}
        </div>
      ) : null}
    </div>
  )
}

function resolveUsagePercent(grid: TokenGridMetrics): number | null {
  if (typeof grid.usage_percent === 'number') {
    return Math.max(0, grid.usage_percent)
  }
  const capacity = grid.capacity_tokens
  if (!capacity || capacity <= 0) return null
  return Math.max(0, (grid.used_tokens / capacity) * 100)
}

function resolveUsageTone(percent: number | null): UsageTone {
  if (percent === null) return 'muted'
  if (percent >= 85) return 'danger'
  if (percent >= 65) return 'warn'
  return 'ok'
}

function buildCompactRingStyle(percent: number | null | undefined, accentColor: string): CSSProperties {
  const normalized = Math.max(0, Math.min(100, percent ?? 0))
  return {
    background: `conic-gradient(${accentColor} 0 ${normalized}%, color-mix(in srgb, ${accentColor} 16%, transparent) ${normalized}% 100%)`,
  }
}

// Session distribution segments are STRUCTURAL: every token appears exactly once.
// `cached_tokens` and `reasoning_tokens` are SUBSET counters of input/output, so
// emitting them beside the full input/output slices double-counted the session and
// pushed the stacked bar past 100% (the bar clamps each slice, so the overflow was
// invisible rather than obviously wrong). Split the input instead: the cached share
// is carved OUT of input, and the remainder is fresh input. This is what makes the
// cache share of the session legible without inflating the total.
function buildSessionSegments(totals: TokenTotals | null): Array<{ key: string; tokens: number }> {
  if (!totals) return []
  const input = Math.max(totals.input_tokens, 0)
  const output = Math.max(totals.output_tokens, 0)
  // Clamp: a provider reporting cache above input must not mint a negative slice.
  const cached = Math.min(Math.max(totals.cached_tokens, 0), input)
  const freshInput = input - cached
  const segments: Array<{ key: string; tokens: number }> = [
    { key: 'input', tokens: freshInput },
    { key: 'cached', tokens: cached },
    { key: 'output', tokens: output },
  ]
  return segments.filter((item) => item.tokens > 0)
}

function buildCompactSegmentCard(
  segment: { key: string; tokens: number },
  denominator: number,
  t: UseTranslationReturn['t']
): CompactStatCard {
  const meta = SEGMENT_META[segment.key] || DEFAULT_SEGMENT_STYLE
  const percent = denominator > 0 ? (segment.tokens / denominator) * 100 : 0
  return {
    key: segment.key,
    label: t(meta.labelKey),
    value: formatCompactTokenCount(segment.tokens),
    percent: Math.max(0, Math.min(100, percent)),
    barClass: meta.barClass,
  }
}

function buildCompactMetricCard(
  key: string,
  label: string,
  value: number,
  percent: number,
  barClass: string
): CompactStatCard {
  return {
    key,
    label,
    value: formatCompactTokenCount(value),
    percent: Math.max(0, Math.min(100, percent)),
    barClass,
  }
}

function CompactStat({ card }: { card: CompactStatCard }) {
  const width = Math.max(card.percent > 0 ? 10 : 0, Math.min(card.percent, 100))

  return (
    <div
      className="rounded-[14px] border border-ide-border/70 px-2.5 py-2 shadow-[var(--elevation-inset)]"
      title={`${card.label}: ${card.value}`}
    >
      <div className="flex items-start justify-between gap-2">
        <span className="min-w-0 text-[10px] text-ide-muted">{card.label}</span>
        <span className="shrink-0 text-[10px] font-semibold text-ide-text">{card.value}</span>
      </div>
      <div className="mt-1.5 h-1 overflow-hidden rounded-full">
        <div className={card.barClass} style={{ width: `${width}%` }} />
      </div>
    </div>
  )
}

export interface TokenGridIndicatorProps {
  tokenGrid: TokenGridState | null
  tokenSession?: TokenSessionState | null
  compact?: boolean
  className?: string
  defaultCollapsed?: boolean
  allowCollapseToggle?: boolean
}

function TokenGridIndicator({
  tokenGrid,
  tokenSession = null,
  compact = false,
  className = '',
  defaultCollapsed = true,
  allowCollapseToggle = true,
}: TokenGridIndicatorProps) {
  const { t } = useTranslation()
  const [collapsed, setCollapsed] = useState(defaultCollapsed)
  const [tab, setTab] = useState<'session' | 'runtime'>(tokenGrid ? 'runtime' : (tokenSession ? 'session' : 'runtime'))
  const [tabPinnedByUser, setTabPinnedByUser] = useState(false)
  const [runtimeViewMode, setRuntimeViewMode] = useState<'turn' | 'iteration'>(
    () => (tokenGrid?.iteration_grid ? 'iteration' : 'turn')
  )

  const hasRuntime = Boolean(tokenGrid)
  const hasSession = Boolean(tokenSession)
  const hasIterationView = Boolean(tokenGrid?.iteration_grid)

  const hasPromptOccupancy = tokenGrid?.metric === 'prompt_occupancy'
  const promptAccountingLabel = resolvePromptAccountingLabel(tokenGrid, t)
  const showCollapseToggle = allowCollapseToggle && !(compact && !defaultCollapsed)

  useEffect(() => {
    if (tabPinnedByUser) return
    if (hasRuntime) {
      setTab('runtime')
      return
    }
    if (hasSession) {
      setTab('session')
    }
  }, [hasRuntime, hasSession, tabPinnedByUser])

  useEffect(() => {
    if (tab === 'runtime' && !hasRuntime && hasSession) {
      setTab('session')
    }
    if (tab === 'session' && !hasSession && hasRuntime) {
      setTab('runtime')
    }
  }, [hasRuntime, hasSession, tab])

  useEffect(() => {
    const nextRuntimeViewMode = hasIterationView ? 'iteration' : 'turn'
    setRuntimeViewMode((current) => (
      current === nextRuntimeViewMode ? current : nextRuntimeViewMode
    ))
  }, [hasIterationView])

  if (!hasRuntime && !hasSession) return null

  const activeGrid =
    runtimeViewMode === 'iteration' && tokenGrid?.iteration_grid
      ? tokenGrid.iteration_grid
      : (tokenGrid?.turn_grid || tokenGrid?.grid || null)

  const used = activeGrid?.used_tokens ?? 0
  const capacity = activeGrid?.capacity_tokens ?? null
  const remaining = activeGrid?.remaining_tokens ?? null
  const usagePercent = activeGrid ? resolveUsagePercent(activeGrid) : null
  const activeSegments =
    runtimeViewMode === 'iteration'
      ? [{ key: 'input', tokens: Math.max(used, 0) }]
      : (tokenGrid?.segments || [])
  const orderedSegments = activeSegments.filter((segment) => segment.tokens > 0)
  const toolSegmentTokens = tokenGrid?.segments.find((segment) => segment.key === 'tools' && segment.tokens > 0)?.tokens ?? null
  const hasToolSegmentEstimate = typeof toolSegmentTokens === 'number' && toolSegmentTokens > 0
  const additiveSegments = orderedSegments.filter(
    (segment) => segment.key === 'input' || segment.key === 'output'
  )

  const usageDetailSegments = orderedSegments.filter(
    (segment) => ['input', 'output', 'cached', 'reasoning'].includes(segment.key)
  )
  const additiveTotal = additiveSegments.reduce((sum, segment) => sum + segment.tokens, 0)
  const denominator = capacity && capacity > 0 ? capacity : Math.max(used, additiveTotal, 1)
  const hasReferenceSegments = orderedSegments.some(
    (segment) => segment.key === 'context' || segment.key === 'tools'
  )
  const contextTokenTrace = tokenGrid?.context_token_trace || null
  const toolContextTrace = tokenGrid?.tool_context_trace || null
  const contextInfo = [tokenGrid?.processor_name, tokenGrid?.step ? t('chat.tokens.step', { count: tokenGrid.step }) : null]
    .filter(Boolean)
    .join(' · ')
  const overflowRecoveryMode = tokenGrid?.overflow_recovery_mode || null
  const recoveryModeMeta = overflowRecoveryMode === 'compaction'
    ? {
        label: compact ? t('chat.tokens.summary') : t('chat.tokens.summaryCompaction'),
        className: 'border-sky-500/30 bg-sky-500/10 text-sky-300',
      }
    : overflowRecoveryMode === 'trim'
      ? {
          label: t('chat.tokens.trim'),
          className: 'border-amber-500/30 bg-amber-500/10 text-amber-300',
        }
      : null

  const sessionTotals = tokenSession?.totals || null
  const sessionUsed = sessionTotals?.total_tokens ?? 0
  const sessionRunUsed = tokenSession?.run_totals?.total_tokens ?? 0
  const sessionSegments = buildSessionSegments(sessionTotals)
  const sessionSteps = Array.isArray(tokenSession?.step_summaries) ? tokenSession.step_summaries : []
  const sessionStepsView = [...sessionSteps].slice(Math.max(sessionSteps.length - 5, 0)).reverse()
  const sessionDenominator = Math.max(sessionUsed, 1)
  const currentStep = typeof tokenSession?.current_step === 'number' ? tokenSession.current_step : null
  const currentIteration = typeof tokenSession?.current_iteration === 'number'
    ? tokenSession.current_iteration
    : null
  const hasCurrentStep = currentStep !== null
  const hasCurrentIteration = currentIteration !== null
  const sessionRuntimeInfo = [
    tokenSession?.current_processor_name || null,
    hasCurrentStep ? t('chat.tokens.step', { count: currentStep }) : null,
    hasCurrentIteration ? t('chat.tokens.iter', { count: currentIteration }) : null,
  ]
    .filter(Boolean)
    .join(' · ')

  const runtimeUsageTone = resolveUsageTone(usagePercent)
  const sessionDominantShare = sessionSegments.reduce((maxShare, segment) => {
    if (sessionDenominator <= 0) return maxShare
    return Math.max(maxShare, (segment.tokens / sessionDenominator) * 100)
  }, 0)
  const compactRingPercent = tab === 'runtime' ? usagePercent : sessionDominantShare
  const compactRingAccent = tab === 'runtime'
    ? COMPACT_TONE_ACCENTS[runtimeUsageTone]
    : COMPACT_TONE_ACCENTS.accent
  const compactRingLabel = tab === 'runtime'
    ? (usagePercent !== null ? `${Math.round(usagePercent)}%` : (hasPromptOccupancy ? 'ctx' : 'Σ'))
    : 'Σ'

  const runtimeTurnLabel = hasPromptOccupancy ? t('chat.tokens.turnOccupancy') : t('chat.tokens.turnProviderUsage')
  const compactEyebrow = tab === 'runtime'
    ? (runtimeViewMode === 'iteration' ? t('chat.tokens.iterationSnapshot') : runtimeTurnLabel)
    : t('chat.tokens.sessionLedger')
  const compactCaption = tab === 'runtime'
    ? (contextInfo || (runtimeViewMode === 'iteration'
      ? t('chat.tokens.currentIterationContext')
      : (hasPromptOccupancy ? t('chat.tokens.peakPromptOccupancy') : t('chat.tokens.cumulativeTurnUsage'))))
    : (sessionRuntimeInfo || t('chat.tokens.cumulativeUsage'))
  const compactValue = tab === 'runtime'
    ? formatCompactTokenCount(used)
    : formatCompactTokenCount(sessionUsed)
  const compactMeta = tab === 'runtime'
    ? (capacity
      ? t('chat.tokens.budget', { count: formatCompactTokenCount(capacity) })
      : (hasPromptOccupancy ? t(runtimeViewMode === 'iteration' ? 'chat.tokens.iterationContextTokens' : 'chat.tokens.turnContextTokens') : t('chat.tokens.inputAndOutput')))
    : (sessionRunUsed > 0 ? t('chat.tokens.runAdded', { count: formatCompactTokenCount(sessionRunUsed) }) : t('chat.tokens.sessionTotal'))
  const compactPrimaryBadge = tab === 'runtime'
    ? (remaining !== null
      ? t('chat.tokens.remainingCount', { count: formatCompactTokenCount(remaining) })
      : (hasPromptOccupancy ? t(runtimeViewMode === 'iteration' ? 'chat.tokens.iterationView' : 'chat.tokens.turnView') : t('chat.tokens.providerUsage')))
    : t('chat.tokens.stepCount', { count: sessionSteps.length })
  const compactSecondaryBadge = tab === 'runtime'
    ? [
        hasCurrentStep ? t('chat.tokens.step', { count: currentStep }) : null,
        typeof tokenGrid?.iteration === 'number' ? t('chat.tokens.iter', { count: tokenGrid.iteration }) : null,
      ].filter(Boolean).join(' · ')
    : (sessionRunUsed > 0
      ? t('chat.tokens.runCount', { count: formatCompactTokenCount(sessionRunUsed) })
      : (hasCurrentIteration ? t('chat.tokens.iter', { count: currentIteration }) : ''))
  const compactCollapsedCaption = tab === 'runtime'
    ? (usagePercent !== null ? t('chat.tokens.occupiedPercent', { percent: usagePercent.toFixed(1) }) : compactCaption)
    : ((sessionSteps.length > 0 || sessionRunUsed > 0)
      ? t('chat.tokens.runAndSteps', { tokens: formatCompactTokenCount(sessionRunUsed), steps: sessionSteps.length })
      : compactCaption)
  const compactDistributionSegments = tab === 'runtime'
    ? (additiveSegments.length > 0 ? additiveSegments : [{ key: 'input', tokens: Math.max(used, 0) }])
    : sessionSegments
  const compactDistributionDenominator = tab === 'runtime' ? denominator : sessionDenominator
  const runtimeCards = usageDetailSegments.length > 0
    ? usageDetailSegments.slice(0, 4).map((segment) => buildCompactSegmentCard(segment, denominator, t))
    : [
        buildCompactMetricCard('used', t('chat.tokens.used'), used, 100, 'bg-emerald-400/80'),
        ...(remaining !== null
          ? [buildCompactMetricCard(
              'remaining',
              t('chat.tokens.remaining'),
              remaining,
              capacity && capacity > 0 ? (remaining / capacity) * 100 : 0,
              'bg-zinc-400/80'
            )]
          : []),
      ]
  const sessionCards = [
    ...sessionSegments.slice(0, 3).map((segment) => buildCompactSegmentCard(segment, sessionDenominator, t)),
    buildCompactMetricCard(
      sessionRunUsed > 0 ? 'run' : 'steps',
      sessionRunUsed > 0 ? t('chat.tokens.run') : t('chat.tokens.steps'),
      sessionRunUsed > 0 ? sessionRunUsed : sessionSteps.length,
      sessionRunUsed > 0 && sessionUsed > 0
        ? (sessionRunUsed / sessionUsed) * 100
        : (sessionSteps.length > 0 ? 100 : 0),
      sessionRunUsed > 0 ? 'bg-violet-400/80' : 'bg-zinc-400/80'
    ),
  ].slice(0, 4)
  const compactCards = tab === 'runtime' ? runtimeCards : sessionCards

  if (compact) {
    return (
      <div className={`rounded-[18px] border border-ide-border/80 bg-ide-panel px-3 py-3 shadow-[var(--elevation-raised)] ${className}`}>
        <div className="flex items-start justify-between gap-2">
          <div className="flex min-w-0 items-center gap-2">
            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-[12px] border text-ide-accent shadow-[var(--elevation-inset)]">
              {tab === 'runtime' ? <Gauge size={14} /> : <Grid2x2 size={14} />}
            </span>
            <div className="min-w-0">
              <div className="flex min-w-0 items-center gap-1.5">
                <span className="truncate text-[9px] font-semibold uppercase tracking-[0.18em] text-ide-muted">
                  {compactEyebrow}
                </span>
                {recoveryModeMeta && tab === 'runtime' && hasRuntime && (
                  <span
                    className={`inline-flex items-center rounded-full border px-1.5 py-0.5 text-[9px] font-semibold ${recoveryModeMeta.className}`}
                    title={t('chat.tokens.overflowRecoveryMode', { mode: overflowRecoveryMode || '' })}
                  >
                    {recoveryModeMeta.label}
                  </span>
                )}
              </div>
              <div className="truncate text-[11px]" title={compactCaption}>
                {compactCaption}
              </div>
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-1">
            <div className="inline-flex items-center rounded-full border border-ide-border/80 p-0.5 text-[9px] shadow-[var(--elevation-inset)]">
              <button
                type="button"
                onClick={() => {
                  if (!hasSession) return
                  setTabPinnedByUser(true)
                  setTab('session')
                }}
                disabled={!hasSession}
                aria-pressed={tab === 'session'}
                className={`rounded-full px-2 py-1 transition-colors ${tab === 'session' ? 'bg-ide-accent/20 text-ide-text' : 'text-ide-muted'} ${!hasSession ? 'cursor-not-allowed opacity-50' : ''}`}
              >
                {t('chat.tokens.session')}
              </button>
              <button
                type="button"
                onClick={() => {
                  if (!hasRuntime) return
                  setTabPinnedByUser(true)
                  setTab('runtime')
                }}
                disabled={!hasRuntime}
                aria-pressed={tab === 'runtime'}
                className={`rounded-full px-2 py-1 transition-colors ${tab === 'runtime' ? 'bg-ide-accent/20 text-ide-text' : 'text-ide-muted'} ${!hasRuntime ? 'cursor-not-allowed opacity-50' : ''}`}
              >
                {t('chat.tokens.runtime')}
              </button>
            </div>

            {showCollapseToggle && (
              <button
                type="button"
                onClick={() => setCollapsed((prev) => !prev)}
                className="inline-flex h-6 w-6 items-center justify-center rounded-full border border-ide-border/80 text-ide-muted transition-colors hover:text-ide-text"
                aria-label={collapsed ? t('chat.tokens.expandGrid') : t('chat.tokens.collapseGrid')}
                title={collapsed ? t('chat.tokens.expand') : t('chat.tokens.collapse')}
              >
                {collapsed ? <ChevronRight size={12} /> : <ChevronDown size={12} />}
              </button>
            )}
          </div>
        </div>

        {collapsed ? (
          <div className="mt-2 flex items-center gap-2.5 rounded-[14px] border border-ide-border/70 px-2.5 py-2 shadow-[var(--elevation-inset)]">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-[12px] border border-ide-border/70">
              <div className="flex h-7 w-7 items-center justify-center rounded-full p-[2px]" style={buildCompactRingStyle(compactRingPercent, compactRingAccent)}>
                <div className="flex h-full w-full items-center justify-center rounded-full border border-[color:var(--edge-hairline)] text-[9px] font-semibold tracking-tight text-ide-text">
                  {compactRingLabel}
                </div>
              </div>
            </div>
            <div className="min-w-0">
              <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                <span className="text-[12px] font-semibold tracking-tight text-ide-text">{compactValue}</span>
                <span className="text-[9px] uppercase tracking-[0.14em] text-ide-muted">{compactMeta}</span>
              </div>
              <div className="truncate text-[10px] text-ide-muted" title={compactCollapsedCaption}>
                {compactCollapsedCaption}
              </div>
            </div>
          </div>
        ) : (
          <>
            <div className="mt-3 grid grid-cols-[auto,minmax(0,1fr)] items-center gap-3">
              <div className="flex h-14 w-14 shrink-0 items-center justify-center rounded-[18px] border border-ide-border/70 shadow-[var(--elevation-inset)]">
                <div className="flex h-11 w-11 items-center justify-center rounded-full p-[3px]" style={buildCompactRingStyle(compactRingPercent, compactRingAccent)}>
                  <div className="flex h-full w-full items-center justify-center rounded-full border border-[color:var(--edge-hairline)] text-[10px] font-semibold tracking-tight text-ide-text shadow-[var(--elevation-inset)]">
                    {compactRingLabel}
                  </div>
                </div>
              </div>

              <div className="min-w-0">
                <div className="flex flex-wrap items-end gap-x-2 gap-y-1">
                  <span className="text-[15px] font-semibold tracking-tight text-ide-text">{compactValue}</span>
                  <span className="text-[10px] uppercase tracking-[0.14em] text-ide-muted">{compactMeta}</span>
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10px] text-ide-muted">
                  {tab === 'runtime' && hasIterationView && (
                    <div className="inline-flex items-center rounded-full border border-ide-border/80 p-0.5 text-[9px] shadow-[var(--elevation-inset)]">
                      <button
                        type="button"
                        onClick={() => setRuntimeViewMode('turn')}
                        className={`rounded-full px-2 py-1 transition-colors ${runtimeViewMode === 'turn' ? 'bg-ide-accent/20 text-ide-text' : 'text-ide-muted'}`}
                      >
                        {t('chat.tokens.turn')}
                      </button>
                      <button
                        type="button"
                        onClick={() => setRuntimeViewMode('iteration')}
                        className={`rounded-full px-2 py-1 transition-colors ${runtimeViewMode === 'iteration' ? 'bg-ide-accent/20 text-ide-text' : 'text-ide-muted'}`}
                      >
                        {t('chat.tokens.iteration')}
                      </button>
                    </div>
                  )}
                  <span className="inline-flex items-center rounded-full border border-ide-border/70 px-1.5 py-0.5">
                    {compactPrimaryBadge}
                  </span>
                  {compactSecondaryBadge && (
                    <span className="inline-flex items-center rounded-full border border-ide-border/70 px-1.5 py-0.5">
                      {compactSecondaryBadge}
                    </span>
                  )}
                </div>
              </div>
            </div>

            <div className="mt-3 overflow-hidden rounded-full ring-1 ring-inset">
              {compactDistributionSegments.length === 0 ? (
                <div className="h-1.5" />
              ) : (
                <div className="flex h-1.5 w-full">
                  {compactDistributionSegments.map((segment) => {
                    const meta = SEGMENT_META[segment.key] || DEFAULT_SEGMENT_STYLE
                    const width = compactDistributionDenominator > 0
                      ? Math.max((segment.tokens / compactDistributionDenominator) * 100, 1)
                      : 0
                    return (
                      <div
                        key={`${tab}-${segment.key}-${segment.tokens}`}
                        className={meta.barClass}
                        style={{ width: `${Math.min(width, 100)}%` }}
                        title={`${t(meta.labelKey)}: ${formatTokenCount(segment.tokens)}`}
                      />
                    )
                  })}
                </div>
              )}
            </div>

            {compactCards.length > 0 && (
              <div className="mt-2 grid grid-cols-2 gap-1.5">
                {compactCards.map((card) => (
                  <CompactStat key={`${tab}-${card.key}`} card={card} />
                ))}
              </div>
            )}

            {tab === 'runtime' && tokenGrid && hasPromptOccupancy && (
              <PromptAccountingNotice tokenGrid={tokenGrid} />
            )}
            {tab === 'runtime' && contextTokenTrace && (
              <ContextTokenTracePanel trace={contextTokenTrace} />
            )}
            {tab === 'runtime' && toolContextTrace && (
              <ToolContextTracePanel trace={toolContextTrace} />
            )}
            {tab === 'runtime' && !toolContextTrace && hasToolSegmentEstimate && (
              <ToolContextFallbackPanel tokens={toolSegmentTokens ?? 0} />
            )}

            <div className="mt-2 flex items-center justify-between gap-2 text-[10px] text-ide-muted">
              <span className="min-w-0 truncate" title={compactCaption}>
                {compactCaption}
              </span>
              {tab === 'runtime' ? (
                remaining !== null ? <span className="shrink-0">{t('chat.tokens.remainingShort', { count: formatCompactTokenCount(remaining) })}</span> : null
              ) : (
                <span className="shrink-0">{t('chat.tokens.runAndSteps', { tokens: formatCompactTokenCount(sessionRunUsed), steps: sessionSteps.length })}</span>
              )}
            </div>
          </>
        )}
      </div>
    )
  }

  return (
    <div className={`rounded-xl border border-ide-border bg-ide-panel px-3 py-2.5 ${className}`}>
      <div className="flex items-center justify-between gap-2 text-[11px] text-ide-muted">
        <div className="inline-flex min-w-0 items-center gap-1.5">
          <Grid2x2 size={12} className="text-ide-accent" />
          <span className="font-medium text-ide-text">{t('chat.tokens.grid')}</span>
          <div className="inline-flex items-center rounded-md border border-ide-border p-0.5 text-[10px]">
            <button
              type="button"
              onClick={() => {
                if (!hasSession) return
                setTabPinnedByUser(true)
                setTab('session')
              }}
              disabled={!hasSession}
              className={`rounded px-1.5 py-0.5 ${tab === 'session' ? 'bg-ide-accent/20 text-ide-text' : 'text-ide-muted'} ${!hasSession ? 'cursor-not-allowed opacity-50' : ''}`}
            >
              {t('chat.tokens.sessionTotalTab')}
            </button>
            <button
              type="button"
              onClick={() => {
                if (!hasRuntime) return
                setTabPinnedByUser(true)
                setTab('runtime')
              }}
              disabled={!hasRuntime}
              className={`rounded px-1.5 py-0.5 ${tab === 'runtime' ? 'bg-ide-accent/20 text-ide-text' : 'text-ide-muted'} ${!hasRuntime ? 'cursor-not-allowed opacity-50' : ''}`}
            >
              {hasPromptOccupancy ? (promptAccountingLabel || t('chat.tokens.runtimeContext')) : t('chat.tokens.turnUsage')}
            </button>
          </div>
          {recoveryModeMeta && hasRuntime && (
            <span
              className={`inline-flex items-center rounded-md border px-1.5 py-0.5 font-semibold tracking-wide text-[10px] ${recoveryModeMeta.className}`}
              title={t('chat.tokens.overflowRecoveryMode', { mode: overflowRecoveryMode || '' })}
            >
              {recoveryModeMeta.label}
            </span>
          )}
        </div>
        <div className="inline-flex shrink-0 items-center gap-2 text-ide-muted">
          {tab === 'session' ? (
            <div className="inline-flex items-center gap-1 text-ide-text">
              <span>{formatTokenCount(sessionUsed)}</span>
              {sessionRunUsed > 0 && (
                <span className="text-ide-muted">(+{formatTokenCount(sessionRunUsed)})</span>
              )}
              {hasCurrentStep && (
                <span className="text-ide-muted">{t('chat.tokens.step', { count: currentStep })}</span>
              )}
            </div>
          ) : (
            <div className="inline-flex items-center gap-1">
              <Gauge size={11} />
              <span>
                {formatTokenCount(used)}
                {capacity ? ` / ${formatTokenCount(capacity)}` : ''}
              </span>
              {usagePercent !== null && (
                <span className="text-ide-text">{usagePercent.toFixed(1)}%</span>
              )}
            </div>
          )}
          {showCollapseToggle && (
            <button
              type="button"
              onClick={() => setCollapsed((prev) => !prev)}
              className="inline-flex h-5 w-5 items-center justify-center rounded border border-ide-border text-ide-muted hover:text-ide-text"
              aria-label={collapsed ? t('chat.tokens.expandGrid') : t('chat.tokens.collapseGrid')}
              title={collapsed ? t('chat.tokens.expand') : t('chat.tokens.collapse')}
            >
              {collapsed ? <ChevronRight size={12} /> : <ChevronDown size={12} />}
            </button>
          )}
        </div>
      </div>

      {!collapsed && tab === 'session' && (
        <>
          <div className="mt-2 h-2 w-full overflow-hidden rounded-full ring-1">
            {sessionSegments.length === 0 ? (
              <div className="h-full" />
            ) : (
              <div className="flex h-full w-full">
                {sessionSegments.map((segment) => {
                  const meta = SEGMENT_META[segment.key] || DEFAULT_SEGMENT_STYLE
                  const width = Math.max((segment.tokens / sessionDenominator) * 100, 1)
                  return (
                    <div
                      key={`${segment.key}-${segment.tokens}`}
                      className={meta.barClass}
                      style={{ width: `${Math.min(width, 100)}%` }}
                      title={`${t(meta.labelKey)}: ${formatTokenCount(segment.tokens)}`}
                    />
                  )
                })}
              </div>
            )}
          </div>

          {sessionSegments.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {sessionSegments.map((segment) => {
                const meta = SEGMENT_META[segment.key] || DEFAULT_SEGMENT_STYLE
                return (
                  <span
                    key={`${segment.key}-chip-${segment.tokens}`}
                    className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] ${meta.chipClass}`}
                  >
                    <span>{t(meta.labelKey)}</span>
                    <span className="font-semibold">{formatTokenCount(segment.tokens)}</span>
                  </span>
                )
              })}
            </div>
          )}

          {sessionStepsView.length > 0 && (
            <div className="mt-2 space-y-1 rounded-lg border border-ide-border/70 p-2 text-[10px]">
              {sessionStepsView.map((step) => (
                <div key={`step-${step.step}`} className="flex items-center justify-between gap-2 text-ide-muted">
                  <span className="text-ide-text">{t('chat.tokens.step', { count: step.step })}</span>
                  <span className="truncate">
                    {step.processor_name || t('chat.tokens.processor')}
                    {step.last_iteration !== null ? ` · ${t('chat.tokens.iter', { count: step.last_iteration })}` : ''}
                  </span>
                  <span className="font-semibold text-ide-text">
                    {formatTokenCount(step.total_tokens)}
                  </span>
                </div>
              ))}
            </div>
          )}

          <div className="mt-1.5 text-[10px] text-ide-muted">
            {t('chat.tokens.sessionExplanation')}
          </div>

          <div className="mt-1.5 flex items-center justify-between text-[10px] text-ide-muted">
            <span title={sessionRuntimeInfo || t('chat.tokens.session')}>{sessionRuntimeInfo || t('chat.tokens.session')}</span>
            <span>{t('chat.tokens.runAndSteps', { tokens: formatTokenCount(sessionRunUsed), steps: sessionSteps.length })}</span>
          </div>
        </>
      )}

      {!collapsed && tab === 'runtime' && (
        <>
          {hasIterationView ? (
            <div className="mt-2 inline-flex items-center rounded-md border border-ide-border p-0.5 text-[10px]">
              <button
                type="button"
                onClick={() => setRuntimeViewMode('turn')}
                className={`rounded px-1.5 py-0.5 ${runtimeViewMode === 'turn' ? 'bg-ide-accent/20 text-ide-text' : 'text-ide-muted'}`}
              >
                {t('chat.tokens.turn')}
              </button>
              <button
                type="button"
                onClick={() => setRuntimeViewMode('iteration')}
                className={`rounded px-1.5 py-0.5 ${runtimeViewMode === 'iteration' ? 'bg-ide-accent/20 text-ide-text' : 'text-ide-muted'}`}
              >
                {t('chat.tokens.iteration')}
              </button>
            </div>
          ) : (
            <div className="mt-2 text-[10px] text-ide-muted">{t('chat.tokens.turn')}</div>
          )}

          <div className="mt-2 h-2 w-full overflow-hidden rounded-full ring-1">
            {additiveSegments.length === 0 ? (
              <div className="h-full" />
            ) : (
              <div className="flex h-full w-full">
                {additiveSegments.map((segment) => {
                  const meta = SEGMENT_META[segment.key] || DEFAULT_SEGMENT_STYLE
                  const width = Math.max((segment.tokens / denominator) * 100, 1)
                  return (
                    <div
                      key={`${segment.key}-${segment.tokens}`}
                      className={meta.barClass}
                      style={{ width: `${Math.min(width, 100)}%` }}
                      title={`${t(meta.labelKey)}: ${formatTokenCount(segment.tokens)}`}
                    />
                  )
                })}
              </div>
            )}
          </div>

          {orderedSegments.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {orderedSegments.map((segment) => {
                const meta = SEGMENT_META[segment.key] || DEFAULT_SEGMENT_STYLE
                return (
                  <span
                    key={`${segment.key}-chip-${segment.tokens}`}
                    className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] ${meta.chipClass}`}
                  >
                    <span>{t(meta.labelKey)}</span>
                    <span className="font-semibold">{formatTokenCount(segment.tokens)}</span>
                  </span>
                )
              })}
            </div>
          )}

          {hasReferenceSegments && runtimeViewMode !== 'iteration' && hasPromptOccupancy && (
            <div className="mt-1.5 text-[10px] text-ide-muted">
              {t('chat.tokens.occupancyExplanation')}
            </div>
          )}
          {runtimeViewMode === 'turn' && !hasPromptOccupancy && (
            <div className="mt-1.5 text-[10px] text-ide-muted">
              {t('chat.tokens.turnUsageExplanation')}
            </div>
          )}
          {!hasReferenceSegments && runtimeViewMode === 'turn' && hasPromptOccupancy && (
            <div className="mt-1.5 text-[10px] text-ide-muted">
              {t('chat.tokens.runtimeTurnExplanation')}
            </div>
          )}
          {runtimeViewMode === 'iteration' && (
            <div className="mt-1.5 text-[10px] text-ide-muted">
              {t('chat.tokens.runtimeIterationExplanation')}
            </div>
          )}

          {tokenGrid && hasPromptOccupancy && (
            <PromptAccountingNotice tokenGrid={tokenGrid} />
          )}
          {contextTokenTrace && (
            <ContextTokenTracePanel trace={contextTokenTrace} />
          )}
          {toolContextTrace && (
            <ToolContextTracePanel trace={toolContextTrace} />
          )}
          {!toolContextTrace && hasToolSegmentEstimate && (
            <ToolContextFallbackPanel tokens={toolSegmentTokens ?? 0} />
          )}

          <div className="mt-1.5 flex items-center justify-between text-[10px] text-ide-muted">
            <span title={contextInfo || t('chat.tokens.runtime')}>{contextInfo || t('chat.tokens.runtime')}</span>
            {remaining !== null && (
              <span>{t('chat.tokens.remainingCount', { count: formatTokenCount(remaining) })}</span>
            )}
          </div>
        </>
      )}
    </div>
  )
}

export default memo(TokenGridIndicator)

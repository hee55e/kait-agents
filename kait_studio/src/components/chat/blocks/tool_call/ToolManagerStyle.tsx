import { memo, useMemo, useState, type Dispatch, type ReactNode, type SetStateAction } from 'react'
import {
  ClipboardList,
  Folder,
  Search,
  Wrench,
  type LucideIcon,
} from 'lucide-react'
import clsx from 'clsx'

import { resolveResultEnvelopeState, resolveResultFallbackText } from './resultEnvelope'
import { buildToolResultJsonDisplay } from './resultRender'
import {
  buildToolCallBadgeClassName,
  useToolCallSegmentChrome,
} from './segmentChrome'
import {
  buildToolCallFamilyRootClassName,
  ToolCallFamilySignals,
} from './toolCallVisualGrammar'
import { ToolCallSegmentHeader } from './ToolCallSegmentHeader'
import { DisclosureMotion } from '../../../ui/DisclosureMotion'
import { useTranslation, type TranslationKey } from '../../../../locales'

interface ToolManagerBlock {
  toolName?: string
  status?: 'running' | 'completed' | 'error' | string
  completed?: boolean
  result?: unknown
  arguments?: Record<string, unknown>
  toolArgs?: Record<string, unknown>
  tool_args?: Record<string, unknown>
  [key: string]: unknown
}

interface ToolManagerStyleProps {
  block: ToolManagerBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

type ToolManagerVisualStatus = 'running' | 'done' | 'error' | 'interrupted'
type ToolManagerActionGroup = 'structure' | 'info' | 'mutation' | 'environment' | 'generic'

interface ParsedToolManagerResult {
  envelope: Record<string, unknown>
  payload: Record<string, unknown>
  action: string
  warnings: string[]
  rawText: string | null
  errorText: string | null
  errorCode: string | null
  success?: boolean
  interrupted?: boolean
}

interface MetricChip {
  label: string
  value: string
  tone?: 'neutral' | 'add' | 'remove'
}

interface ItemRowData {
  title: string
  subtitle?: string | null
  meta?: string[]
  tone?: 'neutral' | 'success' | 'warning' | 'danger'
}

interface ActionMeta {
  label: string
  icon: LucideIcon
  group: ToolManagerActionGroup
  badgeTone: 'neutral' | 'add' | 'remove'
}

interface ActionMetaConfig {
  labelKey: TranslationKey
  icon: LucideIcon
  group: ToolManagerActionGroup
  badgeTone: 'neutral' | 'add' | 'remove'
}

type ToolManagerTranslator = (key: TranslationKey, params?: Record<string, string | number>) => string

const tmKey = (suffix: string): TranslationKey => `toolSegments.toolManager.${suffix}` as TranslationKey


interface ActionView {
  summary: string
  metrics: MetricChip[]
  detail: ReactNode
  hasDetail: boolean
}

const ACTION_META: Record<string, ActionMetaConfig> = {
  tree: { labelKey: tmKey('actions.tree'), icon: Folder, group: 'structure', badgeTone: 'neutral' },
  list: { labelKey: tmKey('actions.list'), icon: ClipboardList, group: 'structure', badgeTone: 'neutral' },
  categories: { labelKey: tmKey('actions.categories'), icon: ClipboardList, group: 'structure', badgeTone: 'neutral' },
  processor_tools: { labelKey: tmKey('actions.processorTools'), icon: ClipboardList, group: 'structure', badgeTone: 'neutral' },
  info: { labelKey: tmKey('actions.info'), icon: Search, group: 'info', badgeTone: 'neutral' },
  bind: { labelKey: tmKey('actions.bind'), icon: Wrench, group: 'mutation', badgeTone: 'add' },
  unbind: { labelKey: tmKey('actions.unbind'), icon: Wrench, group: 'mutation', badgeTone: 'remove' },
  delete: { labelKey: tmKey('actions.delete'), icon: Wrench, group: 'mutation', badgeTone: 'remove' },
  check_env: { labelKey: tmKey('actions.checkEnv'), icon: Search, group: 'environment', badgeTone: 'neutral' },
  env_keys: { labelKey: tmKey('actions.envKeys'), icon: Search, group: 'environment', badgeTone: 'neutral' },
}

const METRIC_LABEL_KEYS: Record<string, TranslationKey> = {
  action: tmKey('fields.action'),
  attention: tmKey('metrics.attention'),
  available: tmKey('metrics.available'),
  bound: tmKey('metrics.bound'),
  categories: tmKey('metrics.categories'),
  category: tmKey('metrics.category'),
  code: tmKey('fields.code'),
  env: tmKey('metrics.env'),
  filter: tmKey('metrics.filter'),
  keys: tmKey('metrics.keys'),
  missing: tmKey('metrics.missing'),
  omitted: tmKey('metrics.omitted'),
  probe: tmKey('metrics.probe'),
  processor: tmKey('metrics.processor'),
  profile: tmKey('metrics.profile'),
  provider: tmKey('metrics.provider'),
  required: tmKey('metrics.required'),
  scope: tmKey('metrics.scope'),
  shown: tmKey('metrics.shown'),
  source: tmKey('metrics.source'),
  state: tmKey('metrics.state'),
  tools: tmKey('metrics.tools'),
  total: tmKey('metrics.total'),
  usable: tmKey('metrics.usable'),
  visible: tmKey('metrics.visible'),
  visibility: tmKey('metrics.visibility'),
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function toText(value: unknown): string | null {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed.length > 0 ? trimmed : null
  }
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return null
}

function toNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim().length > 0) {
    const parsed = Number(value)
    return Number.isFinite(parsed) ? parsed : null
  }
  return null
}

function toRecordArray(value: unknown): Array<Record<string, unknown>> {
  if (!Array.isArray(value)) return []
  return value.filter((item): item is Record<string, unknown> => isRecord(item))
}

function uniqueStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  const deduped = new Set<string>()
  value.forEach((item) => {
    const text = toText(item)
    if (text) deduped.add(text)
  })
  return Array.from(deduped)
}

function parseRawResult(raw: unknown): unknown {
  let current = raw
  for (let depth = 0; depth < 3; depth += 1) {
    if (typeof current !== 'string') return current
    const text = current.trim()
    if (!text) return ''
    const looksLikeJson = (
      (text.startsWith('{') && text.endsWith('}'))
      || (text.startsWith('[') && text.endsWith(']'))
      || (text.startsWith('"') && text.endsWith('"'))
    )
    if (!looksLikeJson) return text
    try {
      current = JSON.parse(text) as unknown
    } catch {
      return text
    }
  }
  return current
}

function normalizeAction(value: unknown): string {
  return String(value || '')
    .trim()
    .toLowerCase()
    .replace(/\s+/g, '_')
}

function collectWarnings(payload: Record<string, unknown>, envelope: Record<string, unknown>): string[] {
  const values: string[] = []

  const pushFrom = (source: unknown) => {
    if (!Array.isArray(source)) return
    source.forEach((item) => {
      const text = toText(item)
      if (text) values.push(text)
    })
  }

  pushFrom(payload.warnings)
  const meta = isRecord(envelope.meta) ? envelope.meta : null
  pushFrom(meta?.warnings)

  return Array.from(new Set(values))
}

function resolveBlockAction(block: ToolManagerBlock): string {
  const args = block.arguments || block.toolArgs || block.tool_args
  return normalizeAction(args?.action)
}

function parseToolManagerResult(raw: unknown, fallbackAction = ''): ParsedToolManagerResult {
  const parsed = parseRawResult(raw)

  if (typeof parsed === 'string') {
    return {
      envelope: {},
      payload: {},
      action: fallbackAction || 'tool_manager',
      warnings: [],
      rawText: parsed || null,
      errorText: null,
      errorCode: null,
    }
  }

  if (!isRecord(parsed)) {
    return {
      envelope: {},
      payload: {},
      action: fallbackAction || 'tool_manager',
      warnings: [],
      rawText: resolveResultFallbackText(parsed) || null,
      errorText: null,
      errorCode: null,
    }
  }

  const envelope = parsed
  const envelopeState = resolveResultEnvelopeState(envelope)
  const payloadSource = envelope.data ?? envelope.result ?? envelope.output ?? envelope.payload ?? envelope
  const payload = Array.isArray(payloadSource)
    ? { items: payloadSource }
    : (isRecord(payloadSource) ? payloadSource : {})

  const action = normalizeAction(payload.action) || normalizeAction(envelope.action) || fallbackAction || 'tool_manager'
  const warnings = collectWarnings(payload, envelope)
  const success = typeof envelope.success === 'boolean'
    ? envelope.success
    : (typeof payload.success === 'boolean' ? payload.success : undefined)
  // A call cut off before a durable result: the synthetic closure still carries
  // success:false and an error object, but "started, outcome unknown" is not a
  // confirmed failure.
  const interrupted = envelopeState.interrupted === true
  const errorText = interrupted ? null : (envelopeState.errorText || toText(payload.error))
  const errorCode = interrupted ? null : (envelopeState.errorCode || toText(payload.error_code))

  const rawText =
    !errorText && Object.keys(payload).length === 0
      ? (
        resolveResultFallbackText(envelope.result)
        || resolveResultFallbackText(envelope.output)
        || resolveResultFallbackText(envelope.payload)
        || resolveResultFallbackText(envelope)
        || null
      )
      : null

  return {
    envelope,
    payload,
    action,
    warnings,
    rawText,
    errorText,
    errorCode,
    success,
    interrupted,
  }
}

function resolveVisualStatus(block: ToolManagerBlock, parsed: ParsedToolManagerResult): ToolManagerVisualStatus {
  if (block.status === 'error' || parsed.errorText || parsed.success === false) return 'error'
  if (parsed.interrupted || block.status === 'interrupted') return 'interrupted'
  if (block.status === 'running' || (!block.completed && block.status !== 'completed')) return 'running'
  return 'done'
}

function formatCount(value: unknown): string {
  const numeric = toNumber(value)
  if (numeric === null) return String(value || '0')
  return numeric.toLocaleString()
}

function formatValue(value: unknown, t: ToolManagerTranslator): string | null {
  if (typeof value === 'boolean') return value ? t(tmKey('values.yes')) : t(tmKey('values.no'))
  return toText(value)
}

function metricLabel(label: string, t: ToolManagerTranslator): string {
  return t(METRIC_LABEL_KEYS[label] || (label as TranslationKey))
}

function summarizeToolRow(tool: Record<string, unknown>, t: ToolManagerTranslator): ItemRowData {
  const requiredEnv = uniqueStringArray(tool.required_env_keys)
  const meta = [
    toText(tool.category),
    toText(tool.source),
    toText(tool.provider_type),
    requiredEnv.length > 0 ? t(tmKey('meta.envKeys'), { count: requiredEnv.length }) : null,
    toText(tool.match_type),
  ].filter((item): item is string => Boolean(item))

  return {
    title: toText(tool.display_name) || toText(tool.name) || t(tmKey('fallbacks.unnamedTool')),
    subtitle: toText(tool.description),
    meta,
  }
}

function summarizeCategoryRow(category: Record<string, unknown>, t: ToolManagerTranslator): ItemRowData {
  const tools = toRecordArray(category.tools)
  const preview = tools
    .slice(0, 3)
    .map((tool) => toText(tool.name))
    .filter((item): item is string => Boolean(item))
    .join(' · ')
  const count = toNumber(category.tool_count) ?? tools.length

  return {
    title: `${toText(category.display_name) || toText(category.name) || t(tmKey('fallbacks.category'))}${typeof count === 'number' ? ` · ${count}` : ''}`,
    subtitle: toText(category.description) || (preview ? t(tmKey('meta.preview'), { preview }) : null),
    meta: [toText(category.name)].filter((item): item is string => Boolean(item)),
  }
}

function summarizeEnvKeyRow(entry: Record<string, unknown>, t: ToolManagerTranslator): ItemRowData {
  return {
    title: toText(entry.key) || t(tmKey('fallbacks.unknownKey')),
    subtitle: toText(entry.label),
    meta: [
      toText(entry.category),
      entry.is_secret === true ? t(tmKey('values.secret')) : t(tmKey('values.plain')),
    ].filter((item): item is string => Boolean(item)),
  }
}

function getActionMeta(action: string, t: ToolManagerTranslator): ActionMeta {
  const configured = ACTION_META[action]
  if (configured) {
    return {
      ...configured,
      label: t(configured.labelKey),
    }
  }

  return {
    label: action
      ? action.replace(/[_-]+/g, ' ').replace(/\b\w/g, (char) => char.toUpperCase())
      : t(tmKey('identity')),
    icon: Wrench,
    group: 'generic',
    badgeTone: 'neutral',
  }
}

function ToolManagerStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: ToolManagerStyleProps) {
  const { t } = useTranslation()
  const [localExpanded, setLocalExpanded] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded

  const blockAction = useMemo(() => resolveBlockAction(block), [block.arguments, block.toolArgs, block.tool_args])
  const parsed = useMemo(() => parseToolManagerResult(block.result, blockAction), [block.result, blockAction])
  const status = useMemo(() => resolveVisualStatus(block, parsed), [block, parsed])
  const { mode, chrome } = useToolCallSegmentChrome('token')
  const actionMeta = getActionMeta(parsed.action, t)
  const payloadJson = useMemo(() => buildToolResultJsonDisplay(parsed.payload), [parsed.payload])
  const envelopeJson = useMemo(() => buildToolResultJsonDisplay(parsed.envelope), [parsed.envelope])

  const renderFieldGrid = (rows: Array<{ label: string; value: unknown; tone?: 'neutral' | 'success' | 'warning' | 'danger' }>) => {
    const filtered = rows
      .map((row) => ({ ...row, text: formatValue(row.value, t) }))
      .filter((row): row is typeof row & { text: string } => Boolean(row.text))

    if (filtered.length === 0) return null

    return (
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        {filtered.map((row) => (
          <div key={row.label} className={chrome.subtlePanelClassName}>
            <div className="text-[10px] uppercase tracking-[0.08em]">{row.label}</div>
            <div className={clsx(
              'mt-1 break-words text-[11px]',
              row.tone === 'success' && 'text-[var(--status-success-text)]',
              row.tone === 'warning' && 'text-[var(--status-warning-text)]',
              row.tone === 'danger' && 'text-[var(--status-danger-text)]',
              (!row.tone || row.tone === 'neutral') && ''
            )}>
              {row.text}
            </div>
          </div>
        ))}
      </div>
    )
  }

  const renderItemRows = (items: ItemRowData[], emptyText = t(tmKey('empty.noItems'))) => {
    if (items.length === 0) {
      return <div className="text-[11px] text-ide-muted">{emptyText}</div>
    }

    return (
      <div className="space-y-2">
        {items.map((item) => (
          <div
            key={`${item.title}:${item.subtitle || ''}`}
            className={clsx(
              chrome.subtlePanelClassName,
              item.tone === 'success' && 'border-[var(--status-success-border)] bg-[var(--status-success-surface)]',
              item.tone === 'warning' && 'border-[var(--status-warning-border)] bg-[var(--status-warning-surface)]',
              item.tone === 'danger' && 'border-[var(--status-danger-border)] bg-[var(--status-danger-surface)]'
            )}
          >
            <div className="text-[11px] font-medium text-ide-text break-words">{item.title}</div>
            {item.subtitle && (
              <div className="mt-0.5 text-[11px] text-ide-muted break-words">{item.subtitle}</div>
            )}
            {item.meta && item.meta.length > 0 && (
              <div className="mt-1 flex flex-wrap gap-1.5">
                {item.meta.map((meta) => (
                  <span key={`${item.title}:${meta}`} className={chrome.staticChipClassName}>
                    {meta}
                  </span>
                ))}
              </div>
            )}
          </div>
        ))}
      </div>
    )
  }

  const renderStringList = (
    title: string,
    values: string[],
    tone: 'neutral' | 'add' | 'remove' = 'neutral'
  ) => {
    if (values.length === 0) return null

    return (
      <details className={chrome.panelClassName} open>
        <summary className="cursor-pointer list-none text-[11px] font-medium text-ide-text">
          {title}
          <span className="ml-1 text-ide-muted">({values.length})</span>
        </summary>
        <div className="mt-2 flex flex-wrap gap-1.5">
          {values.map((value) => (
            <span key={`${title}:${value}`} className={buildToolCallBadgeClassName(chrome, tone)}>
              {value}
            </span>
          ))}
        </div>
      </details>
    )
  }

  const renderJsonSection = (title: string, value: unknown, defaultOpen = false) => {
    const preview = buildToolResultJsonDisplay(value)
    if (!preview) return null

    return (
      <details className="rounded-md border border-ide-border/40 bg-ide-bg/[0.14] px-2 py-1.5" open={defaultOpen}>
        <summary className="cursor-pointer list-none text-[10.5px] font-medium">
          {title}
        </summary>
        <pre className="mt-1.5 overflow-auto whitespace-pre-wrap break-words rounded-md border border-ide-border/35 bg-ide-bg/[0.18] p-2 text-[10.5px] leading-5">
          {preview.text}
        </pre>
      </details>
    )
  }

  const renderPreSection = (title: string, value: string | null, defaultOpen = false) => {
    if (!value) return null
    return (
      <details className="rounded-md border border-ide-border/40 bg-ide-bg/[0.14] px-2 py-1.5" open={defaultOpen}>
        <summary className="cursor-pointer list-none text-[10.5px] font-medium">
          {title}
        </summary>
        <pre className="mt-1.5 overflow-auto whitespace-pre-wrap break-words rounded-md border border-ide-border/35 bg-ide-bg/[0.18] p-2 text-[10.5px] leading-5">
          {value}
        </pre>
      </details>
    )
  }

  const renderDetailSection = (
    title: string,
    content: ReactNode,
    defaultOpen = false
  ) => {
    if (!content) return null

    return (
      <details className="rounded-md border border-ide-border/40 bg-ide-bg/[0.14] px-2 py-1.5" open={defaultOpen}>
        <summary className="cursor-pointer list-none text-[10.5px] font-medium">{title}</summary>
        <div className="mt-1.5">{content}</div>
      </details>
    )
  }

  const buildActionView = (): ActionView => {
    const payload = parsed.payload

    if (parsed.rawText && Object.keys(payload).length === 0) {
      return {
        summary: t(tmKey('summaries.resultCaptured')),
        metrics: [],
        detail: renderPreSection(t(tmKey('sections.output')), parsed.rawText, true),
        hasDetail: true,
      }
    }

    if (parsed.errorText) {
      const errorDetail = (
        <div className={chrome.detailStackClassName}>
          {renderFieldGrid([
            { label: t(tmKey('fields.action')), value: actionMeta.label },
            { label: t(tmKey('fields.code')), value: parsed.errorCode, tone: 'danger' },
          ])}
        </div>
      )

      return {
        summary: parsed.errorText,
        metrics: parsed.errorCode ? [{ label: 'code', value: parsed.errorCode, tone: 'remove' }] : [],
        detail: errorDetail,
        hasDetail: Boolean(parsed.errorCode || payloadJson || envelopeJson),
      }
    }

    switch (parsed.action) {
      case 'tree': {
        const categories = toRecordArray(payload.categories)
        const treeText = toText(payload.tree)
        const count = toNumber(payload.count) ?? 0
        const totalMatches = toNumber(payload.total_matches)
        const categoryCount = toNumber(payload.category_count) ?? categories.length
        const omittedCount = toNumber(payload.omitted_count)
        const boundCount = toNumber(payload.bound_count)
        const metrics: MetricChip[] = [
          { label: 'tools', value: formatCount(count) },
          { label: 'categories', value: formatCount(categoryCount) },
        ]
        const scope = toText(payload.scope)
        const effectiveProfile = toText(payload.effective_profile)
        if (scope) metrics.push({ label: 'scope', value: scope })
        if (typeof totalMatches === 'number' && totalMatches > count) metrics.push({ label: 'total', value: formatCount(totalMatches) })
        if (typeof omittedCount === 'number' && omittedCount > 0) metrics.push({ label: 'omitted', value: formatCount(omittedCount), tone: 'remove' })
        if (typeof boundCount === 'number') metrics.push({ label: 'bound', value: formatCount(boundCount) })
        if (effectiveProfile) metrics.push({ label: 'profile', value: effectiveProfile })

        const categoryRows = categories.map((category) => summarizeCategoryRow(category, t))
        const detail = (
          <div className={chrome.detailStackClassName}>
            {renderPreSection(t(tmKey('sections.toolTree')), treeText, true)}
            {renderDetailSection(t(tmKey('sections.categories')), renderItemRows(categoryRows, t(tmKey('empty.noCategories'))), false)}
          </div>
        )

        return {
          summary: t(tmKey('summaries.toolsAcrossCategories'), { tools: formatCount(count), categories: formatCount(categoryCount) }),
          metrics,
          detail,
          hasDetail: Boolean(treeText || categoryRows.length > 0),
        }
      }

      case 'list': {
        const tools = toRecordArray(payload.tools)
        const count = toNumber(payload.count) ?? tools.length
        const totalMatches = toNumber(payload.total_matches)
        const visibleCount = toNumber(payload.visible_count)
        const boundCount = toNumber(payload.bound_count)
        const query = toText(payload.query)
        const metrics: MetricChip[] = [{ label: 'shown', value: formatCount(count) }]
        const scope = toText(payload.scope)
        const category = toText(payload.category)
        const effectiveProfile = toText(payload.effective_profile)
        if (typeof totalMatches === 'number') metrics.push({ label: 'total', value: formatCount(totalMatches) })
        if (typeof visibleCount === 'number') metrics.push({ label: 'visible', value: formatCount(visibleCount) })
        if (typeof boundCount === 'number') metrics.push({ label: 'bound', value: formatCount(boundCount) })
        if (scope) metrics.push({ label: 'scope', value: scope })
        if (category) metrics.push({ label: 'category', value: category })
        if (effectiveProfile) metrics.push({ label: 'profile', value: effectiveProfile })

        const toolRows = tools.map((tool) => summarizeToolRow(tool, t))
        return {
          summary: query
            ? t(tmKey('summaries.toolsMatchedQuery'), { count: formatCount(count), query })
            : t(tmKey('summaries.toolsListed'), { count: formatCount(count) }),
          metrics,
          detail: renderDetailSection(t(tmKey('sections.tools')), renderItemRows(toolRows, t(tmKey('empty.noTools'))), true),
          hasDetail: toolRows.length > 0,
        }
      }

      case 'categories': {
        const categories = toRecordArray(payload.categories)
        const totalCount = toNumber(payload.total_count) ?? categories.length
        const metrics: MetricChip[] = [{ label: 'categories', value: formatCount(totalCount) }]
        const categoryRows = categories.map((category) => summarizeCategoryRow(category, t))

        return {
          summary: t(tmKey('summaries.categoriesIndexed'), { count: formatCount(totalCount) }),
          metrics,
          detail: renderDetailSection(t(tmKey('sections.categories')), renderItemRows(categoryRows, t(tmKey('empty.noCategoriesFound'))), true),
          hasDetail: categoryRows.length > 0,
        }
      }

      case 'processor_tools': {
        const tools = toRecordArray(payload.tools)
        const processorName = toText(payload.processor_name) || t(tmKey('fallbacks.currentProcessor'))
        const visibility = isRecord(payload.visibility) ? payload.visibility : null
        const notes = uniqueStringArray(visibility?.notes)
        const metrics: MetricChip[] = [
          { label: 'tools', value: formatCount(toNumber(payload.count) ?? tools.length) },
        ]
        const profile = toText(visibility?.profile)
        const mode = toText(visibility?.mode)
        if (typeof toNumber(payload.visible_count) === 'number') metrics.push({ label: 'visible', value: formatCount(payload.visible_count) })
        if (typeof toNumber(payload.bound_count) === 'number') metrics.push({ label: 'bound', value: formatCount(payload.bound_count) })
        if (profile) metrics.push({ label: 'profile', value: profile })
        if (mode) metrics.push({ label: 'visibility', value: mode })

        const toolRows = tools.map((tool) => summarizeToolRow(tool, t))
        const detail = (
          <div className={chrome.detailStackClassName}>
            {renderDetailSection(
              t(tmKey('sections.processor')),
              renderFieldGrid([
                { label: t(tmKey('fields.name')), value: payload.processor_name },
                { label: t(tmKey('fields.processorId')), value: payload.processor_id },
                { label: t(tmKey('fields.mode')), value: visibility?.mode },
                { label: t(tmKey('fields.message')), value: visibility?.message },
              ]),
              true
            )}
            {notes.length > 0 && renderStringList(t(tmKey('sections.visibilityNotes')), notes)}
            {renderDetailSection(t(tmKey('sections.boundTools')), renderItemRows(toolRows, t(tmKey('empty.noBoundTools'))), false)}
          </div>
        )

        return {
          summary: t(tmKey('summaries.toolsBoundToProcessor'), { count: formatCount(tools.length), processor: processorName }),
          metrics,
          detail,
          hasDetail: Boolean(toolRows.length > 0 || notes.length > 0 || payload.processor_id),
        }
      }

      case 'info': {
        const displayName = toText(payload.display_name) || toText(payload.name) || t(tmKey('fallbacks.tool'))
        const category = toText(payload.category) || t(tmKey('values.uncategorized'))
        const providerType = toText(payload.provider_type)
          || (isRecord(payload.provider_summary) ? toText(payload.provider_summary.provider_type) : null)
          || 'native'
        const source = toText(payload.source)
        const usability = isRecord(payload.usability) ? payload.usability : null
        const requiredEnvKeys = uniqueStringArray(payload.required_env_keys || payload.required_env)
        const metrics: MetricChip[] = [
          { label: 'provider', value: providerType },
          { label: 'category', value: category },
        ]
        if (source) metrics.push({ label: 'source', value: source })
        if (usability?.is_usable === true) {
          metrics.push({ label: 'usable', value: t(tmKey('values.ready')), tone: 'add' })
        } else if (usability?.is_usable === false) {
          metrics.push({ label: 'usable', value: t(tmKey('values.attention')), tone: 'remove' })
        }
        if (requiredEnvKeys.length > 0) metrics.push({ label: 'env', value: formatCount(requiredEnvKeys.length) })

        const detail = (
          <div className={chrome.detailStackClassName}>
            {renderDetailSection(
              t(tmKey('sections.overview')),
              renderFieldGrid([
                { label: t(tmKey('fields.name')), value: payload.name },
                { label: t(tmKey('fields.displayName')), value: payload.display_name },
                { label: t(tmKey('fields.version')), value: payload.version },
                { label: t(tmKey('fields.source')), value: payload.source },
                { label: t(tmKey('fields.providerType')), value: providerType },
                { label: t(tmKey('fields.usabilityStatus')), value: usability?.status, tone: usability?.is_usable === false ? 'warning' : 'success' },
              ]),
              true
            )}
            {renderDetailSection(
              t(tmKey('sections.description')),
              <div className="text-[11px] leading-5 break-words">{toText(payload.description) || t(tmKey('empty.noDescription'))}</div>,
              false
            )}
            {requiredEnvKeys.length > 0 && renderStringList(t(tmKey('sections.requiredEnvKeys')), requiredEnvKeys)}
            {renderJsonSection(t(tmKey('sections.inputSchema')), payload.inputs, false)}
            {renderJsonSection(t(tmKey('sections.outputSchema')), payload.outputs, false)}
            {renderJsonSection(t(tmKey('sections.providerSummary')), payload.provider_summary, false)}
            {renderJsonSection(t(tmKey('sections.implementation')), payload.implementation, false)}
            {renderJsonSection(t(tmKey('sections.usageHints')), payload.usage_hints, false)}
          </div>
        )

        return {
          summary: `${displayName} · ${category} · ${providerType}`,
          metrics,
          detail,
          hasDetail: true,
        }
      }

      case 'bind':
      case 'unbind':
      case 'delete': {
        const toolName = toText(payload.tool_name) || toText(payload.resolved_tool_name) || t(tmKey('fallbacks.tool'))
        const message = toText(payload.message)
          || (parsed.action === 'bind'
            ? t(tmKey('summaries.boundSuccessfully'), { tool: toolName })
            : parsed.action === 'unbind'
              ? t(tmKey('summaries.unboundSuccessfully'), { tool: toolName })
              : t(tmKey('summaries.deletedSuccessfully'), { tool: toolName }))
        const alreadyFlag = parsed.action === 'bind'
          ? payload.already_bound
          : parsed.action === 'unbind'
            ? payload.already_unbound
            : null
        const boundTools = uniqueStringArray(payload.bound_tools)
        const metrics: MetricChip[] = []
        if (toText(payload.processor_id)) metrics.push({ label: 'processor', value: String(payload.processor_id) })
        if (toText(payload.result_code)) metrics.push({ label: 'code', value: String(payload.result_code) })
        if (alreadyFlag === true) metrics.push({ label: 'state', value: t(tmKey('values.noop')), tone: 'remove' })
        if (alreadyFlag === false || parsed.action === 'delete') metrics.push({ label: 'state', value: t(tmKey('values.updated')), tone: 'add' })

        const detail = (
          <div className={chrome.detailStackClassName}>
            {renderDetailSection(
              t(tmKey('sections.operation')),
              renderFieldGrid([
                { label: t(tmKey('fields.tool')), value: toolName },
                { label: t(tmKey('fields.processorId')), value: payload.processor_id },
                { label: t(tmKey('fields.requestedName')), value: payload.requested_tool_name },
                { label: t(tmKey('fields.resultCode')), value: payload.result_code },
                { label: t(tmKey('fields.alreadyProcessed')), value: alreadyFlag },
                { label: t(tmKey('fields.message')), value: message, tone: parsed.action === 'delete' ? 'warning' : 'success' },
              ]),
              true
            )}
            {boundTools.length > 0 && renderStringList(t(tmKey('sections.boundTools')), boundTools, parsed.action === 'bind' ? 'add' : 'neutral')}
          </div>
        )

        return {
          summary: message,
          metrics,
          detail,
          hasDetail: true,
        }
      }

      case 'check_env': {
        if (isRecord(payload.tools)) {
          const perToolRows = Object.entries(payload.tools).map(([name, value]) => {
            const toolState = isRecord(value) ? value : {}
            const missing = uniqueStringArray(toolState.missing_keys)
            const required = uniqueStringArray(toolState.required_keys)
            const available = uniqueStringArray(toolState.available_keys)
            const error = toText(toolState.error)
            return {
              title: name,
              subtitle: error || (missing.length > 0
                ? t(tmKey('summaries.missingKeyCount'), { count: formatCount(missing.length) })
                : t(tmKey('values.readyToUse'))),
              meta: [
                t(tmKey('meta.required'), { count: required.length }),
                t(tmKey('meta.available'), { count: available.length }),
                t(tmKey('meta.missing'), { count: missing.length }),
              ],
              tone: error ? 'danger' : (toolState.is_usable === true ? 'success' : 'warning'),
            } satisfies ItemRowData
          })
          const usableTools = uniqueStringArray(payload.usable_tools)
          const unusableTools = uniqueStringArray(payload.unusable_tools)
          const allMissingKeys = Array.from(new Set(
            Object.values(payload.tools)
              .flatMap((value) => (isRecord(value) ? uniqueStringArray(value.missing_keys) : []))
          ))
          const metrics: MetricChip[] = [
            { label: 'usable', value: formatCount(usableTools.length), tone: 'add' },
            { label: 'attention', value: formatCount(unusableTools.length), tone: unusableTools.length > 0 ? 'remove' : 'neutral' },
            { label: 'total', value: formatCount(perToolRows.length) },
          ]
          if (allMissingKeys.length > 0) {
            metrics.push({ label: 'missing', value: formatCount(allMissingKeys.length), tone: 'remove' })
          }

          const detail = (
            <div className={chrome.detailStackClassName}>
              {renderDetailSection(t(tmKey('sections.perTool')), renderItemRows(perToolRows, t(tmKey('empty.noToolChecks'))), true)}
              {usableTools.length > 0 && renderStringList(t(tmKey('sections.usableTools')), usableTools, 'add')}
              {unusableTools.length > 0 && renderStringList(t(tmKey('sections.needsAttention')), unusableTools, 'remove')}
              {allMissingKeys.length > 0 && renderStringList(t(tmKey('sections.missingKeys')), allMissingKeys, 'remove')}
            </div>
          )

          return {
            summary: t(tmKey('summaries.usableNeedsAttention'), { usable: formatCount(usableTools.length), attention: formatCount(unusableTools.length) }),
            metrics,
            detail,
            hasDetail: perToolRows.length > 0,
          }
        }

        const toolName = toText(payload.tool_name) || t(tmKey('fallbacks.tool'))
        const requiredKeys = uniqueStringArray(payload.required_keys)
        const availableKeys = uniqueStringArray(payload.available_keys)
        const missingKeys = uniqueStringArray(payload.missing_keys)
        const runtimeProbe = isRecord(payload.runtime_auth_probe) ? payload.runtime_auth_probe : null
        const metrics: MetricChip[] = [
          { label: 'required', value: formatCount(requiredKeys.length) },
          { label: 'available', value: formatCount(availableKeys.length), tone: availableKeys.length > 0 ? 'add' : 'neutral' },
          { label: 'missing', value: formatCount(missingKeys.length), tone: missingKeys.length > 0 ? 'remove' : 'neutral' },
        ]
        const runtimeStatus = toText(runtimeProbe?.status)
        if (runtimeStatus) metrics.push({ label: 'probe', value: runtimeStatus })

        const guide = isRecord(payload.guide) ? payload.guide : null
        const guideRows = guide
          ? Object.entries(guide).map(([name, value]) => ({
            title: name,
            subtitle: toText(value),
          }))
          : []

        const detail = (
          <div className={chrome.detailStackClassName}>
            {renderDetailSection(
              t(tmKey('sections.availability')),
              renderFieldGrid([
                { label: t(tmKey('fields.tool')), value: toolName },
                { label: t(tmKey('fields.usable')), value: payload.is_usable, tone: payload.is_usable === true ? 'success' : 'warning' },
                { label: t(tmKey('fields.keyPresence')), value: payload.key_presence_ok, tone: payload.key_presence_ok === true ? 'success' : 'warning' },
                { label: t(tmKey('fields.probeStatus')), value: runtimeProbe?.status },
                { label: t(tmKey('fields.probeReason')), value: runtimeProbe?.reason },
                { label: t(tmKey('fields.basis')), value: payload.usability_basis },
              ]),
              true
            )}
            {renderStringList(t(tmKey('sections.missingKeys')), missingKeys, 'remove')}
            {renderStringList(t(tmKey('sections.availableKeys')), availableKeys, 'add')}
            {renderStringList(t(tmKey('sections.requiredKeys')), requiredKeys)}
            {guideRows.length > 0 && renderDetailSection(t(tmKey('sections.guide')), renderItemRows(guideRows), false)}
          </div>
        )

        return {
          summary: missingKeys.length > 0
            ? t(tmKey('summaries.toolRequiresMoreKeys'), { tool: toolName, count: formatCount(missingKeys.length) })
            : t(tmKey('summaries.toolReady'), { tool: toolName }),
          metrics,
          detail,
          hasDetail: true,
        }
      }

      case 'env_keys': {
        const envKeys = toRecordArray(payload.env_keys)
        const categories = isRecord(payload.categories) ? payload.categories : {}
        const filter = isRecord(payload.filter) ? payload.filter : null
        const categoryRows = Object.entries(categories)
          .map(([name, value]) => ({
            title: name,
            subtitle: t(tmKey('summaries.keyCount'), { count: formatCount(value) }),
          }))
        const metrics: MetricChip[] = [
          { label: 'keys', value: formatCount(toNumber(payload.total_count) ?? envKeys.length) },
          { label: 'categories', value: formatCount(Object.keys(categories).length) },
        ]
        const filterStatus = toText(filter?.status)
        if (filterStatus) metrics.push({ label: 'filter', value: filterStatus, tone: filter?.fallback_all === true ? 'remove' : 'neutral' })

        const detail = (
          <div className={chrome.detailStackClassName}>
            {renderDetailSection(
              t(tmKey('sections.filter')),
              renderFieldGrid([
                { label: t(tmKey('fields.requested')), value: filter?.requested },
                { label: t(tmKey('fields.applied')), value: filter?.applied },
                { label: t(tmKey('fields.status')), value: filter?.status, tone: filter?.fallback_all === true ? 'warning' : 'success' },
                { label: t(tmKey('fields.exactMatch')), value: filter?.applied_exact },
              ]),
              true
            )}
            {renderDetailSection(t(tmKey('sections.registeredKeys')), renderItemRows(envKeys.map((entry) => summarizeEnvKeyRow(entry, t)), t(tmKey('empty.noEnvKeys'))), false)}
            {categoryRows.length > 0 && renderDetailSection(t(tmKey('sections.categories')), renderItemRows(categoryRows, t(tmKey('empty.noCategoryTotals'))), false)}
            {renderStringList(t(tmKey('sections.availableCategories')), uniqueStringArray(payload.available_categories))}
          </div>
        )

        return {
          summary: t(tmKey('summaries.envKeysAcrossCategories'), { keys: formatCount(toNumber(payload.total_count) ?? envKeys.length), categories: formatCount(Object.keys(categories).length) }),
          metrics,
          detail,
          hasDetail: true,
        }
      }

      default: {
        return {
          summary: parsed.rawText || t(tmKey('summaries.resultCaptured')),
          metrics: [],
          detail: renderPreSection(t(tmKey('sections.output')), parsed.rawText, true),
          hasDetail: Boolean(parsed.rawText),
        }
      }
    }
  }

  const actionView = buildActionView()
  const hasExpandableDetail = actionView.hasDetail || Boolean(parsed.warnings.length > 0 || payloadJson || envelopeJson)
  const family = 'token' as const
  const ActionIcon = actionMeta.icon
  const visibleMetrics = actionView.metrics.slice(0, actionMeta.group === 'environment' ? 4 : 3)
  const summarySignals = visibleMetrics.map((metric) => `${metricLabel(metric.label, t)} ${metric.value}`)
  const contextMeta = (
    actionMeta.group === 'structure'
      ? [
        toText(parsed.payload.scope),
        toText(parsed.payload.category),
        toText(parsed.payload.effective_profile),
        toText(parsed.payload.group),
      ]
      : actionMeta.group === 'info'
        ? [toText(parsed.payload.category), toText(parsed.payload.provider_type), toText(parsed.payload.source)]
        : actionMeta.group === 'environment'
          ? [toText(parsed.payload.tool_name), toText(parsed.payload.usability_basis)]
          : []
  ).filter((item): item is string => Boolean(item))

  return (
    <div
      className={buildToolCallFamilyRootClassName(chrome, family, status)}
      data-segment-family={family}
      data-segment-mode={mode}
      data-tool-manager-group={actionMeta.group}
    >
      <ToolCallSegmentHeader
        chrome={chrome}
        status={status}
        renderIcon={() => <ActionIcon size={chrome.iconGraphicSize} className="text-[var(--on-surface-control-muted)]" />}
        label={t(tmKey('identity'))}
        canExpand={status !== 'running' && hasExpandableDetail}
        expanded={expanded}
        onToggleExpanded={() => setExpanded(!expanded)}
        expandLabel={t(tmKey('aria.showDetails'))}
        collapseLabel={t(tmKey('aria.hideDetails'))}
      >
        <span className={clsx(buildToolCallBadgeClassName(chrome, actionMeta.badgeTone), 'text-[9px] px-1 py-0.5')}>
          {actionMeta.label.toUpperCase()}
        </span>
      </ToolCallSegmentHeader>

      <ToolCallFamilySignals family={family} items={summarySignals} />

      <div
        className={clsx(
          'mt-1 text-[11px] leading-5 break-words',
          status === 'error' ? 'text-[var(--status-danger-text)]' : ''
        )}
      >
        {actionView.summary}
      </div>

      {contextMeta.length > 0 && (
        <div className="mt-0.5 truncate text-[10px]">
          {contextMeta.join(' · ')}
        </div>
      )}

      <DisclosureMotion open={expanded && status !== 'running'} className="mt-1.5" bodyClassName="space-y-1.5">
        {actionView.detail}
        {parsed.warnings.length > 0 && renderStringList(t(tmKey('sections.warnings')), parsed.warnings, 'remove')}
        {payloadJson && renderJsonSection(t(tmKey('sections.payloadJson')), parsed.payload, false)}
        {envelopeJson && envelopeJson.text !== payloadJson?.text && renderJsonSection(t(tmKey('sections.envelopeJson')), parsed.envelope, false)}
      </DisclosureMotion>
    </div>
  )
}

export default memo(ToolManagerStyle)

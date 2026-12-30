import { memo, useMemo, useState, type Dispatch, type ReactNode, type SetStateAction } from 'react'
import {
  AlarmClock,
  AlertTriangle,
  BellRing,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  Loader2,
  Radio,
  Trash2,
  Webhook,
  Zap,
  type LucideIcon,
} from 'lucide-react'
import clsx from 'clsx'

import { useTranslation, type TranslationKey } from '../../../../locales'
import useStore from '../../../../stores/useStore'

type TriggerTranslator = (key: TranslationKey, params?: Record<string, string | number>) => string
const triggerKey = (suffix: string): TranslationKey => `toolSegments.trigger.${suffix}` as TranslationKey

interface TriggerToolBlock {
  toolName?: string
  status?: 'running' | 'completed' | 'error' | string
  completed?: boolean
  result?: unknown
  arguments?: Record<string, unknown>
  toolArgs?: Record<string, unknown>
  [key: string]: unknown
}

interface TriggerStyleProps {
  block: TriggerToolBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

type TriggerKind = 'api' | 'schedule' | 'event_bus' | 'webhook' | 'unknown'
type TriggerVisualStatus = 'running' | 'success' | 'warning' | 'error' | 'removed'
type TriggerAction = 'set' | 'list' | 'patch' | 'delete' | 'unknown'

interface TriggerRecord {
  trigger_id?: string
  type?: string
  requested_type?: string
  effective_type?: string
  enabled?: boolean
  max_invocations?: number | null
  remaining_invocations?: number | null
  is_exhausted?: boolean
  role?: string
  is_registered?: boolean
  registration?: Record<string, unknown> | null
  config?: Record<string, unknown>
  [key: string]: unknown
}

interface ParsedTriggerResult {
  envelope: Record<string, unknown>
  payload: Record<string, unknown>
  action: TriggerAction
  statusText: string
  success: boolean | null
  message: string | null
  errorText: string | null
  errorCode: string | null
  trigger: TriggerRecord | null
  triggers: TriggerRecord[]
  rawText: string | null
}

interface OpenTriggerPanelStore {
  openTriggerPanel?: (payload?: {
    triggerId?: string
    mode?: 'view' | 'edit'
    source?: 'tool_call_segment' | 'header' | 'external'
  }) => void
}

const ACTION_LABEL_KEY: Record<TriggerAction, TranslationKey> = {
  set: triggerKey('actions.saved'),
  list: triggerKey('actions.manager'),
  patch: triggerKey('actions.updated'),
  delete: triggerKey('actions.removed'),
  unknown: triggerKey('actions.result'),
}

function resolveActionTitle(action: TriggerAction, statusText: string, t: TriggerTranslator): string {
  if (action === 'set') {
    if (statusText === 'created') return t(triggerKey('actions.created'))
    if (statusText === 'updated') return t(triggerKey('actions.updated'))
  }
  if (statusText === 'removed') return t(triggerKey('actions.removed'))
  if (statusText === 'noop') return t(triggerKey('actions.noop'))
  return t(ACTION_LABEL_KEY[action])
}

const TYPE_LABEL_KEY: Record<TriggerKind, TranslationKey> = {
  api: triggerKey('types.api'),
  schedule: triggerKey('types.schedule'),
  event_bus: triggerKey('types.eventBus'),
  webhook: triggerKey('types.webhook'),
  unknown: triggerKey('types.trigger'),
}

const TYPE_ICON: Record<TriggerKind, LucideIcon> = {
  api: Zap,
  schedule: AlarmClock,
  event_bus: Radio,
  webhook: Webhook,
  unknown: BellRing,
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function toText(value: unknown): string | null {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed ? trimmed : null
  }
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return null
}

function toNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim()) {
    const parsed = Number(value)
    return Number.isFinite(parsed) ? parsed : null
  }
  return null
}

function toBoolean(value: unknown): boolean | undefined {
  if (typeof value === 'boolean') return value
  if (typeof value === 'string') {
    const normalized = value.trim().toLowerCase()
    if (normalized === 'true') return true
    if (normalized === 'false') return false
  }
  return undefined
}

function parseRawResult(raw: unknown): unknown {
  let current = raw
  for (let depth = 0; depth < 3; depth += 1) {
    if (typeof current !== 'string') return current
    const text = current.trim()
    if (!text) return ''
    const looksLikeJson =
      (text.startsWith('{') && text.endsWith('}'))
      || (text.startsWith('[') && text.endsWith(']'))
      || (text.startsWith('"') && text.endsWith('"'))
    if (!looksLikeJson) return text
    try {
      current = JSON.parse(text) as unknown
    } catch {
      return text
    }
  }
  return current
}

function normalizeAction(toolName: unknown, args: Record<string, unknown>, payload: Record<string, unknown>): TriggerAction {
  const rawToolName = String(toolName || '').trim().toLowerCase()
  const rawAction = String(args.action || payload.action || '').trim().toLowerCase()
  if (rawToolName === 'list_my_triggers' || rawAction === 'list') return 'list'
  if (rawToolName === 'set_my_trigger' || rawAction === 'set') return 'set'
  if (rawToolName === 'edit_my_trigger' || rawAction === 'patch') return 'patch'
  if (rawToolName === 'remove_my_trigger' || rawAction === 'delete') return 'delete'
  if (rawToolName === 'self_trigger') {
    if (rawAction === 'set') return 'set'
    if (rawAction === 'patch') return 'patch'
    if (rawAction === 'delete') return 'delete'
    return 'list'
  }
  return 'unknown'
}

function normalizeTriggerKind(value: unknown): TriggerKind {
  const normalized = String(value || '').trim().toLowerCase()
  if (normalized === 'schedule') return 'schedule'
  if (normalized === 'event_bus' || normalized === 'event') return 'event_bus'
  if (normalized === 'webhook') return 'webhook'
  if (normalized === 'api' || normalized === 'manual') return 'api'
  return 'unknown'
}

function normalizeTriggerRecord(raw: unknown, fallbackArgs?: Record<string, unknown>): TriggerRecord | null {
  if (!isRecord(raw) && !fallbackArgs) return null
  const source = isRecord(raw) ? raw : {}
  const args = fallbackArgs || {}
  const configFromSource = isRecord(source.config) ? source.config : null
  const configFromArgs = isRecord(args.trigger_config)
    ? args.trigger_config
    : (isRecord(args.config) ? args.config : null)
  const config = configFromSource || configFromArgs || {}
  const triggerId = toText(source.trigger_id) || toText(args.trigger_id) || undefined
  if (!triggerId && !toText(source.type) && !toText(args.trigger_type) && !toText(args.type)) {
    return null
  }

  const rawType = source.type ?? source.effective_type ?? args.trigger_type ?? args.type
  const maxInvocations = toNumber(source.max_invocations ?? args.max_invocations)
  const remainingInvocations = toNumber(source.remaining_invocations)
  const enabled = toBoolean(source.enabled ?? args.enabled)

  return {
    ...source,
    trigger_id: triggerId,
    type: toText(rawType) || undefined,
    requested_type: toText(source.requested_type) || undefined,
    effective_type: toText(source.effective_type) || toText(rawType) || undefined,
    enabled,
    max_invocations: maxInvocations,
    remaining_invocations: remainingInvocations,
    is_exhausted: toBoolean(source.is_exhausted),
    role: toText(source.role) || undefined,
    is_registered: toBoolean(source.is_registered),
    registration: isRecord(source.registration) ? source.registration : null,
    config,
  }
}

function toTriggerArray(value: unknown): TriggerRecord[] {
  if (!Array.isArray(value)) return []
  return value
    .map((item) => normalizeTriggerRecord(item))
    .filter((item): item is TriggerRecord => Boolean(item))
}

function resolvePayload(envelope: Record<string, unknown>): Record<string, unknown> {
  const candidates = [envelope.data, envelope.payload, envelope.result, envelope.output]
  for (const candidate of candidates) {
    if (isRecord(candidate)) return candidate
  }
  return envelope
}

function parseTriggerResult(block: TriggerToolBlock): ParsedTriggerResult {
  const parsed = parseRawResult(block.result)
  const args = isRecord(block.arguments) ? block.arguments : (isRecord(block.toolArgs) ? block.toolArgs : {})
  const envelope = isRecord(parsed) ? parsed : {}
  const payload = isRecord(parsed) ? resolvePayload(envelope) : {}
  const action = normalizeAction(block.toolName, args, payload)
  const success = typeof envelope.success === 'boolean'
    ? envelope.success
    : (typeof payload.success === 'boolean' ? payload.success : null)
  const statusText = String(payload.status || envelope.status || '').trim().toLowerCase()
  const message = toText(payload.message) || toText(envelope.message)
  const error = isRecord(payload.error) ? payload.error : (isRecord(envelope.error) ? envelope.error : null)
  const errorText = toText(payload.error) || toText(envelope.error) || toText(error?.message)
  const errorCode = toText(payload.error_code) || toText(envelope.error_code) || toText(error?.code)
  const trigger =
    normalizeTriggerRecord(payload.trigger, args)
    || normalizeTriggerRecord(payload.removed_trigger, args)
    || normalizeTriggerRecord(undefined, args)
  const payloadTriggers = toTriggerArray(payload.triggers)
  const triggers = payloadTriggers.length ? payloadTriggers : toTriggerArray(envelope.triggers)

  return {
    envelope,
    payload,
    action,
    statusText,
    success,
    message,
    errorText,
    errorCode,
    trigger,
    triggers,
    rawText: typeof parsed === 'string' ? parsed : null,
  }
}

function resolveVisualStatus(block: TriggerToolBlock, result: ParsedTriggerResult): TriggerVisualStatus {
  const blockStatus = String(block.status || '').trim().toLowerCase()
  if (blockStatus === 'running' || (!block.completed && blockStatus !== 'completed' && !result.errorText && result.success !== false)) {
    return 'running'
  }
  if (result.errorText || result.success === false || blockStatus === 'error') return 'error'
  if (result.action === 'delete' || result.statusText === 'removed') return 'removed'
  if (result.trigger?.enabled === false || result.trigger?.is_exhausted) return 'warning'
  return 'success'
}

function twoDigit(value: number): string {
  return String(value).padStart(2, '0')
}

function formatDuration(seconds: number): string {
  if (seconds < 60) return `${seconds}s`
  if (seconds % 3600 === 0) return `${seconds / 3600}h`
  if (seconds % 60 === 0) return `${seconds / 60}m`
  return `${seconds}s`
}

function formatCron(cron: string, t: TriggerTranslator): string {
  const parts = cron.trim().split(/\s+/)
  if (parts.length < 5) return t(triggerKey('schedule.cronValue'), { cron })
  const [minuteRaw, hourRaw, dayOfMonth, month, dayOfWeek] = parts
  const minute = Number(minuteRaw)
  const hour = Number(hourRaw)
  const hasTime = Number.isInteger(minute) && Number.isInteger(hour)
  const time = hasTime ? `${twoDigit(hour)}:${twoDigit(minute)}` : `${hourRaw}:${minuteRaw}`
  if (dayOfMonth === '*' && month === '*' && (dayOfWeek === '*' || dayOfWeek === '?')) return t(triggerKey('schedule.daily'), { time })
  if (dayOfMonth === '*' && month === '*' && /^(mon-fri|1-5)$/i.test(dayOfWeek)) return t(triggerKey('schedule.weekdays'), { time })
  if (dayOfMonth !== '*' && month === '*') return t(triggerKey('schedule.monthlyDay'), { day: dayOfMonth, time })
  return t(triggerKey('schedule.cronValue'), { cron })
}

function summarizeSchedule(trigger: TriggerRecord | null, t: TriggerTranslator): string {
  const config = isRecord(trigger?.config) ? trigger.config : {}
  const kind = normalizeTriggerKind(trigger?.type ?? trigger?.effective_type)
  if (kind === 'schedule') {
    const scheduleKind = String(config.schedule_kind || 'cron').trim().toLowerCase()
    if (scheduleKind === 'interval') {
      const seconds = toNumber(config.interval_seconds)
      return seconds ? t(triggerKey('schedule.everyDuration'), { duration: formatDuration(seconds) }) : t(triggerKey('schedule.interval'))
    }
    const cron = toText(config.cron)
    return cron ? formatCron(cron, t) : t(triggerKey('schedule.cron'))
  }
  if (kind === 'event_bus') return toText(config.topic) ? t(triggerKey('schedule.topic'), { topic: toText(config.topic) || '' }) : t(triggerKey('schedule.eventTopicSubscriber'))
  if (kind === 'webhook') return t(triggerKey('schedule.webhookReady'))
  return t(triggerKey('schedule.manualApiDispatch'))
}

function summarizeTriggerInput(trigger: TriggerRecord | null, t: TriggerTranslator): string | null {
  const payload = isRecord(trigger?.config?.input_payload) ? trigger?.config?.input_payload as Record<string, unknown> : null
  const input = toText(payload?.user_input)
  if (input) return input.length > 78 ? `${input.slice(0, 78)}…` : input
  const startNode = toText(trigger?.config?.start_node_id)
  if (startNode) return t(triggerKey('input.startsAt'), { node: startNode })
  return null
}

function summarizeSession(trigger: TriggerRecord | null, t: TriggerTranslator): string | null {
  const config = isRecord(trigger?.config) ? trigger.config : {}
  const binding = isRecord(config.session_binding) ? config.session_binding : null
  const bindingMode = toText(binding?.mode)
  if (bindingMode === 'named') return toText(binding?.display_name) || toText(binding?.name) || t(triggerKey('session.named'))
  if (bindingMode) return t(triggerKey('session.modeSession'), { mode: bindingMode })
  const sessionId = toText(config.session_id)
  if (sessionId) return t(triggerKey('session.sessionId'), { id: shortId(sessionId) })
  return t(triggerKey('session.auto'))
}

function shortId(value: string): string {
  if (value.length <= 18) return value
  return `${value.slice(0, 10)}…${value.slice(-4)}`
}

function resolveCount(result: ParsedTriggerResult): number | null {
  const count = toNumber(result.payload.count ?? result.envelope.count)
  if (count !== null) return count
  if (result.triggers.length > 0) return result.triggers.length
  return null
}

function statusToneClasses(status: TriggerVisualStatus): {
  root: string
  statusIcon: string
  statusBadge: string
  glow: string
  check: string
  action: string
} {
  const neutralRoot = 'border-ide-border/55 bg-ide-bg/[0.24] shadow-[0_14px_36px_rgba(0,0,0,0.10),inset_0_1px_0_rgba(255,255,255,0.035)]'
  if (status === 'running') {
    return {
      root: neutralRoot,
      statusIcon: 'border-[color-mix(in_oklch,var(--color-orange-700)_28%,transparent)] bg-[color-mix(in_oklch,var(--color-orange-100)_18%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_55%,var(--color-orange-700)_45%)]',
      statusBadge: 'border-[color-mix(in_oklch,var(--color-orange-700)_28%,transparent)] bg-[color-mix(in_oklch,var(--color-orange-100)_18%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_55%,var(--color-orange-700)_45%)]',
      glow: 'bg-amber-300/22',
      check: 'text-amber-200',
      action: 'border-[color-mix(in_oklch,var(--color-orange-700)_24%,transparent)] bg-[color-mix(in_oklch,var(--color-orange-100)_16%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_58%,var(--color-orange-700)_42%)] hover:bg-[color-mix(in_oklch,var(--color-orange-100)_24%,transparent)]',
    }
  }
  if (status === 'error') {
    return {
      root: neutralRoot,
      statusIcon: 'border-[color-mix(in_oklch,var(--color-red-700)_28%,transparent)] bg-[color-mix(in_oklch,var(--color-red-100)_16%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_55%,var(--color-red-700)_45%)]',
      statusBadge: 'border-[color-mix(in_oklch,var(--color-red-700)_28%,transparent)] bg-[color-mix(in_oklch,var(--color-red-100)_16%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_55%,var(--color-red-700)_45%)]',
      glow: 'bg-rose-300/24',
      check: 'text-rose-200',
      action: 'border-[color-mix(in_oklch,var(--color-red-700)_24%,transparent)] bg-[color-mix(in_oklch,var(--color-red-100)_14%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_58%,var(--color-red-700)_42%)] hover:bg-[color-mix(in_oklch,var(--color-red-100)_22%,transparent)]',
    }
  }
  if (status === 'removed') {
    return {
      root: neutralRoot,
      statusIcon: 'border-ide-border/55 bg-ide-bg/[0.18] text-ide-muted',
      statusBadge: 'border-ide-border/55 bg-ide-bg/[0.18] text-ide-muted',
      glow: 'bg-zinc-200/16',
      check: 'text-zinc-200',
      action: 'border-ide-border/55 bg-ide-bg/[0.18] text-ide-muted hover:bg-ide-hover/[0.12] hover:text-ide-text',
    }
  }
  if (status === 'warning') {
    return {
      root: neutralRoot,
      statusIcon: 'border-[color-mix(in_oklch,var(--color-orange-700)_28%,transparent)] bg-[color-mix(in_oklch,var(--color-orange-100)_18%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_55%,var(--color-orange-700)_45%)]',
      statusBadge: 'border-[color-mix(in_oklch,var(--color-orange-700)_28%,transparent)] bg-[color-mix(in_oklch,var(--color-orange-100)_18%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_55%,var(--color-orange-700)_45%)]',
      glow: 'bg-orange-300/22',
      check: 'text-orange-200',
      action: 'border-[color-mix(in_oklch,var(--color-orange-700)_24%,transparent)] bg-[color-mix(in_oklch,var(--color-orange-100)_16%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_58%,var(--color-orange-700)_42%)] hover:bg-[color-mix(in_oklch,var(--color-orange-100)_24%,transparent)]',
    }
  }
  return {
    root: neutralRoot,
    statusIcon: 'border-[color-mix(in_oklch,var(--color-green-700)_26%,transparent)] bg-[color-mix(in_oklch,var(--color-green-100)_18%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_58%,var(--color-green-700)_42%)]',
    statusBadge: 'border-[color-mix(in_oklch,var(--color-green-700)_26%,transparent)] bg-[color-mix(in_oklch,var(--color-green-100)_18%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_58%,var(--color-green-700)_42%)]',
    glow: 'bg-emerald-300/18',
    check: 'text-[color-mix(in_oklch,var(--text-primary)_58%,var(--color-green-700)_42%)]',
    action: 'border-[var(--accent-palette-border)] bg-ide-bg/[0.20] text-[color-mix(in_oklch,var(--text-primary)_58%,var(--accent-primary)_42%)] hover:bg-[var(--accent-palette-surface)]',
  }
}

function triggerKindClasses(kind: TriggerKind): {
  icon: string
  typeBadge: string
  schedule: string
  rowIcon: string
  rowType: string
} {
  if (kind === 'schedule') {
    return {
      icon: 'border-[color-mix(in_oklch,var(--color-blue-700)_25%,transparent)] bg-[color-mix(in_oklch,var(--color-blue-100)_16%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_62%,var(--color-blue-700)_38%)]',
      typeBadge: 'border-[color-mix(in_oklch,var(--color-blue-700)_20%,transparent)] bg-[color-mix(in_oklch,var(--color-blue-100)_14%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_64%,var(--color-blue-700)_36%)]',
      schedule: 'text-[color-mix(in_oklch,var(--text-primary)_70%,var(--color-blue-700)_30%)]',
      rowIcon: 'border-[color-mix(in_oklch,var(--color-blue-700)_20%,transparent)] bg-[color-mix(in_oklch,var(--color-blue-100)_13%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_62%,var(--color-blue-700)_38%)]',
      rowType: 'group-hover/trigger-row:border-[color-mix(in_oklch,var(--color-blue-700)_30%,transparent)] group-hover/trigger-row:bg-[color-mix(in_oklch,var(--color-blue-100)_20%,transparent)]',
    }
  }
  if (kind === 'event_bus') {
    return {
      icon: 'border-[color-mix(in_oklch,var(--color-purple-700)_25%,transparent)] bg-[color-mix(in_oklch,var(--color-purple-100)_14%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_62%,var(--color-purple-700)_38%)]',
      typeBadge: 'border-[color-mix(in_oklch,var(--color-purple-700)_20%,transparent)] bg-[color-mix(in_oklch,var(--color-purple-100)_12%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_64%,var(--color-purple-700)_36%)]',
      schedule: 'text-[color-mix(in_oklch,var(--text-primary)_70%,var(--color-purple-700)_30%)]',
      rowIcon: 'border-[color-mix(in_oklch,var(--color-purple-700)_20%,transparent)] bg-[color-mix(in_oklch,var(--color-purple-100)_12%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_62%,var(--color-purple-700)_38%)]',
      rowType: 'group-hover/trigger-row:border-[color-mix(in_oklch,var(--color-purple-700)_30%,transparent)] group-hover/trigger-row:bg-[color-mix(in_oklch,var(--color-purple-100)_18%,transparent)]',
    }
  }
  if (kind === 'webhook') {
    return {
      icon: 'border-[color-mix(in_oklch,var(--color-orange-700)_25%,transparent)] bg-[color-mix(in_oklch,var(--color-orange-100)_16%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_62%,var(--color-orange-700)_38%)]',
      typeBadge: 'border-[color-mix(in_oklch,var(--color-orange-700)_20%,transparent)] bg-[color-mix(in_oklch,var(--color-orange-100)_14%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_64%,var(--color-orange-700)_36%)]',
      schedule: 'text-[color-mix(in_oklch,var(--text-primary)_70%,var(--color-orange-700)_30%)]',
      rowIcon: 'border-[color-mix(in_oklch,var(--color-orange-700)_20%,transparent)] bg-[color-mix(in_oklch,var(--color-orange-100)_13%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_62%,var(--color-orange-700)_38%)]',
      rowType: 'group-hover/trigger-row:border-[color-mix(in_oklch,var(--color-orange-700)_30%,transparent)] group-hover/trigger-row:bg-[color-mix(in_oklch,var(--color-orange-100)_20%,transparent)]',
    }
  }
  if (kind === 'api') {
    return {
      icon: 'border-[color-mix(in_oklch,var(--color-cyan-700)_25%,transparent)] bg-[color-mix(in_oklch,var(--color-cyan-100)_16%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_62%,var(--color-cyan-700)_38%)]',
      typeBadge: 'border-[color-mix(in_oklch,var(--color-cyan-700)_20%,transparent)] bg-[color-mix(in_oklch,var(--color-cyan-100)_14%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_64%,var(--color-cyan-700)_36%)]',
      schedule: 'text-[color-mix(in_oklch,var(--text-primary)_70%,var(--color-cyan-700)_30%)]',
      rowIcon: 'border-[color-mix(in_oklch,var(--color-cyan-700)_20%,transparent)] bg-[color-mix(in_oklch,var(--color-cyan-100)_13%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_62%,var(--color-cyan-700)_38%)]',
      rowType: 'group-hover/trigger-row:border-[color-mix(in_oklch,var(--color-cyan-700)_30%,transparent)] group-hover/trigger-row:bg-[color-mix(in_oklch,var(--color-cyan-100)_20%,transparent)]',
    }
  }
  return {
    icon: 'border-ide-border/45 bg-ide-bg/[0.20] text-ide-muted',
    typeBadge: 'border-ide-border/40 bg-ide-bg/[0.12] text-ide-muted',
    schedule: 'text-ide-text',
    rowIcon: 'border-ide-border/42 bg-ide-bg/[0.16] text-ide-muted',
    rowType: 'group-hover/trigger-row:border-ide-border/65 group-hover/trigger-row:text-ide-text',
  }
}

function getOpenTriggerPanel(): OpenTriggerPanelStore['openTriggerPanel'] {
  const getState = (useStore as unknown as { getState?: () => unknown }).getState
  if (typeof getState !== 'function') return undefined
  const state = getState()
  return isRecord(state) && typeof state.openTriggerPanel === 'function'
    ? state.openTriggerPanel as OpenTriggerPanelStore['openTriggerPanel']
    : undefined
}

function DetailRow({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg border border-ide-border/40 bg-ide-bg/[0.14] px-2 py-1.5">
      <div className="text-[9px] font-semibold uppercase tracking-[0.14em]">{label}</div>
      <div className="mt-0.5 break-words text-[11px] leading-4">{value}</div>
    </div>
  )
}

function TriggerRow({ trigger, onOpen, t }: { trigger: TriggerRecord; onOpen: (triggerId?: string, mode?: 'view' | 'edit') => void; t: TriggerTranslator }) {
  const kind = normalizeTriggerKind(trigger.type ?? trigger.effective_type)
  const Icon = TYPE_ICON[kind]
  const kindTone = triggerKindClasses(kind)
  const triggerId = trigger.trigger_id || t(triggerKey('fallbacks.untitledTrigger'))
  const schedule = summarizeSchedule(trigger, t)
  return (
    <button
      type="button"
      onClick={() => onOpen(trigger.trigger_id, 'edit')}
      className="group/trigger-row flex w-full min-w-0 items-center gap-2 rounded-lg border bg-ide-bg/[0.12] px-2 py-1.5 text-left transition-colors hover:border-ide-border/70 hover:bg-ide-hover/[0.10]"
    >
      <span className={clsx('flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border transition-colors', kindTone.rowIcon, kindTone.rowType)}>
        <Icon size={14} />
      </span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[11px] font-semibold">{triggerId}</span>
        <span className="mt-0.5 block truncate text-[10px]">{schedule}</span>
      </span>
      <span className={clsx(
        'shrink-0 rounded-full border px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-[0.12em]',
        trigger.enabled === false
          ? 'border-[color-mix(in_oklch,var(--color-orange-700)_25%,transparent)] bg-[color-mix(in_oklch,var(--color-orange-100)_16%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_58%,var(--color-orange-700)_42%)]'
          : 'border-[color-mix(in_oklch,var(--color-green-700)_24%,transparent)] bg-[color-mix(in_oklch,var(--color-green-100)_16%,transparent)] text-[color-mix(in_oklch,var(--text-primary)_60%,var(--color-green-700)_40%)]'
      )}>
        {trigger.enabled === false ? t(triggerKey('states.off')) : t(triggerKey('states.on'))}
      </span>
    </button>
  )
}

function TriggerStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: TriggerStyleProps) {
  const { t } = useTranslation()
  const [localExpanded, setLocalExpanded] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded
  const result = useMemo(() => parseTriggerResult(block), [block])
  const visualStatus = resolveVisualStatus(block, result)
  const tone = statusToneClasses(visualStatus)
  const trigger = result.trigger
  const triggerKind = normalizeTriggerKind(trigger?.type ?? trigger?.effective_type)
  const kindTone = triggerKindClasses(triggerKind)
  const Icon = visualStatus === 'error'
    ? AlertTriangle
    : visualStatus === 'removed'
      ? Trash2
      : TYPE_ICON[triggerKind]
  const count = resolveCount(result)
  const title = result.errorText
    ? t(triggerKey('messages.actionFailed'))
    : result.action === 'list'
      ? count === null ? t(triggerKey('actions.manager')) : t(triggerKey('messages.triggersRegistered'), { count })
      : resolveActionTitle(result.action, result.statusText, t)
  const scheduleSummary = summarizeSchedule(trigger, t)
  const inputSummary = summarizeTriggerInput(trigger, t)
  const sessionSummary = summarizeSession(trigger, t)
  const triggerId = trigger?.trigger_id || toText(result.payload.trigger_id) || toText(result.envelope.trigger_id) || undefined
  const statusLabel = visualStatus === 'running'
    ? t(triggerKey('states.running'))
    : visualStatus === 'error'
      ? t(triggerKey('states.needsAttention'))
      : visualStatus === 'removed'
        ? t(triggerKey('states.removed'))
        : trigger?.enabled === false
          ? t(triggerKey('states.disabled'))
          : t(triggerKey('states.ready'))

  const openPanel = (targetTriggerId?: string, mode: 'view' | 'edit' = 'view') => {
    const opener = getOpenTriggerPanel()
    opener?.({
      triggerId: targetTriggerId || triggerId,
      mode,
      source: 'tool_call_segment',
    })
  }

  const showList = result.triggers.length > 0 && result.action === 'list'
  const hasDetails = Boolean(
    result.rawText
    || result.errorCode
    || result.message
    || trigger
    || result.triggers.length > 0
    || Object.keys(result.payload).length > 0
  )

  return (
    <div
      className={clsx(
        'group/tool relative overflow-hidden rounded-2xl border px-3 py-2.5 transition-colors',
        tone.root
      )}
      aria-live={visualStatus === 'running' ? 'polite' : 'off'}
    >
      <div aria-hidden="true" className="pointer-events-none absolute inset-x-3 top-0 h-px bg-white/[0.055]" />
      <div className={clsx('pointer-events-none absolute -left-12 top-[-34px] h-24 w-24 rounded-full blur-3xl', tone.glow)} />

      <div className="relative flex min-w-0 items-start gap-2.5">
        <div className={clsx(
          'relative flex h-9 w-9 shrink-0 items-center justify-center rounded-2xl border transition-colors',
          visualStatus === 'running' || visualStatus === 'error' || visualStatus === 'removed'
            ? tone.statusIcon
            : kindTone.icon
        )}>
          {visualStatus === 'running' ? <Loader2 size={17} className="animate-spin" /> : <Icon size={17} />}
          {visualStatus === 'success' && (
            <span className={clsx('absolute -bottom-1 -right-1 flex h-4 w-4 items-center justify-center rounded-full border border-ide-border/60 bg-ide-panel', tone.check)}>
              <CheckCircle2 size={10} />
            </span>
          )}
        </div>

        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
            <span className="truncate text-[12px] font-semibold">{title}</span>
            <span className={clsx('rounded-full border px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-[0.12em]', tone.statusBadge)}>
              {statusLabel}
            </span>
            <span className={clsx('rounded-full border px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-[0.12em]', kindTone.typeBadge)}>
              {t(TYPE_LABEL_KEY[triggerKind])}
            </span>
          </div>

          <div className="mt-1 min-w-0">
            {showList ? (
              <div className="text-[11px] leading-4">
                {t(triggerKey('messages.registrySynchronized'))}
              </div>
            ) : result.errorText ? (
              <div className="text-[11px] leading-4 text-[color-mix(in_oklch,var(--text-primary)_58%,var(--color-red-700)_42%)]">{result.errorText}</div>
            ) : (
              <>
                <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1">
                  <span className={clsx('text-[15px] font-semibold leading-5', kindTone.schedule)}>{scheduleSummary}</span>
                  {triggerId && <span className="font-mono text-[10px]">{shortId(triggerId)}</span>}
                </div>
                {(inputSummary || sessionSummary || result.message) && (
                  <div className="mt-1 line-clamp-2 text-[11px] leading-4">
                    {inputSummary || result.message || sessionSummary}
                  </div>
                )}
              </>
            )}
          </div>

          {showList && (
            <div className="mt-2 space-y-1.5">
              {result.triggers.slice(0, 3).map((item, index) => (
                <TriggerRow
                  key={`${item.trigger_id || 'trigger'}:${index}`}
                  trigger={item}
                  onOpen={openPanel}
                  t={t}
                />
              ))}
              {result.triggers.length > 3 && (
                <div className="pl-1 text-[10px]">{t(triggerKey('labels.moreTriggers'), { count: result.triggers.length - 3 })}</div>
              )}
            </div>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-1">
          <button
            type="button"
            onClick={() => openPanel(triggerId, 'edit')}
            className={clsx('inline-flex h-7 items-center gap-1 rounded-full border px-2 text-[10px] font-semibold transition-colors', tone.action)}
          >
            <ExternalLink size={12} />
            {t(triggerKey('actions.open'))}
          </button>
          {hasDetails && (
            <button
              type="button"
              onClick={() => setExpanded(!expanded)}
              className="inline-flex h-7 w-7 items-center justify-center rounded-full text-ide-muted transition-colors hover:bg-ide-hover/[0.10] hover:text-ide-text"
              aria-label={expanded ? t(triggerKey('aria.hideDetails')) : t(triggerKey('aria.showDetails'))}
            >
              {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
            </button>
          )}
        </div>
      </div>

      {expanded && hasDetails && (
        <div className="relative mt-2.5 grid gap-2 border-t border-ide-border/35 pt-2.5">
          <div className="grid gap-2 sm:grid-cols-2">
            {triggerId && <DetailRow label={t(triggerKey('details.triggerId'))} value={<span className="font-mono">{triggerId}</span>} />}
            <DetailRow label={t(triggerKey('details.schedule'))} value={scheduleSummary} />
            {sessionSummary && <DetailRow label={t(triggerKey('details.session'))} value={sessionSummary} />}
            {trigger?.max_invocations != null && (
              <DetailRow
                label={t(triggerKey('details.invocationLimit'))}
                value={`${trigger.remaining_invocations ?? trigger.max_invocations}/${trigger.max_invocations}`}
              />
            )}
            {trigger?.is_registered !== undefined && (
              <DetailRow label={t(triggerKey('details.runtime'))} value={trigger.is_registered ? t(triggerKey('states.registered')) : t(triggerKey('states.notRegistered'))} />
            )}
            {result.errorCode && <DetailRow label={t(triggerKey('details.errorCode'))} value={<span className="font-mono">{result.errorCode}</span>} />}
          </div>
          {result.message && !result.errorText && (
            <div className="rounded-lg border bg-ide-bg/[0.12] px-2 py-1.5 text-[11px] leading-4">
              {result.message}
            </div>
          )}
          {Object.keys(result.payload).length > 0 && (
            <pre className="max-h-48 overflow-auto rounded-lg border border-ide-border/35 bg-ide-bg/[0.18] p-2 text-[10px] leading-4 [scrollbar-width:thin]">
              {JSON.stringify(result.payload, null, 2)}
            </pre>
          )}
          {result.rawText && (
            <div className="rounded-lg border border-ide-border/35 bg-ide-bg/[0.14] p-2 text-[10.5px] leading-4">
              {result.rawText}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

export default memo(TriggerStyle)

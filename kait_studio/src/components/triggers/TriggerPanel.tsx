import {
  Fragment,
  memo,
  useState,
  useCallback,
  useMemo,
  useEffect,
  useRef,
  useLayoutEffect,
  type ElementType,
  type ChangeEvent,
  type MouseEvent,
} from 'react'
import { createPortal } from 'react-dom'
import {
  X,
  Zap,
  Clock,
  Radio,
  Webhook,
  Plus,
  Trash2,
  Play,
  ChevronRight,
  ChevronDown,
  RefreshCw,
  Loader2,
  AlertCircle,
  CheckCircle,
  Copy,
  Shield,
  Repeat,
  ListTree,
  Database,
  Paperclip,
  Image,
  FileText,
  LayoutTemplate,
  CalendarDays,
  List,
} from 'lucide-react'
import { shallow } from 'zustand/shallow'

import apiClient, {
  type Trigger,
  type TriggerStatus,
  type TriggerType,
  type Session,
  type SchedulerStatus,
  type TemplateCatalogEntry,
} from '../../api/client'
import type { TriggerDeliveryStatus, TriggerExecutionStatus } from '../../types/subscriptions'
import type { ProcessorConfigPreset } from '../../api/processorConfigPresets.contract'
import { useTranslation, type Locale, type TranslationKey } from '../../locales'
import useStore from '../../stores/useStore'
import MarkdownStudio from '../common/MarkdownStudio'
import ExpandedEditorModal, { ExpandEditorButton } from '../common/ExpandedEditorModal'
import { ConfirmModal, useConfirm } from '../ui'
import { SettingsSwitch } from '../settings/shared/SettingsSwitch'
import { fileToBase64 } from '../chat/utils/messageHelpers'
import { useViewportLocalBinding } from '../viewport/ViewportLocalProvider'
import { useOwnerScopedStateEvents } from '../../hooks/useOwnerScopedStateEvents'
import {
  buildDraftTriggerDefinition,
  buildTriggerFormState,
  normalizeTrigger,
  resolveTriggerInvocationLimitState,
  toTriggerDefinition,
  validateTriggerForm,
  type TriggerValidationMessages,
  type TriggerFormState,
} from './triggerSchema'
import {
  applyDateToCronModel,
  applyTimeToCronModel,
  buildCronExpression,
  buildTimeInputValue,
  CRON_DAY_VALUES,
  CRON_MONTH_VALUES,
  CRON_WEEKDAY_VALUES,
  inferCronBuilderModel,
  type CronBuilderModel,
  type CronBuilderMode,
} from './cronBuilder'

import { resolveManualFireSubscriptionCoordinates } from './manualFireSubscription'
import {
  TriggerPayloadContent,
  TriggerRawPayloadDisclosure,
} from './TriggerPayloadDetails'
import { buildTriggerPayloadPresentation } from './triggerPayloadPresentation'

import TriggerCalendarView from './TriggerCalendarView'
import {
  type ParsedTriggerCron,
  normalizeCronToken,
  isCronWildcard,
  parseExactInteger,
  parseTriggerCron,
  parseCronWeekdaySet,
  readRegistrationNextRun,
  computeNextCronRun,
} from './triggerScheduleModel'

import {
  buildTriggerCalendarProjection,
  fromMonthInputValue,
  shiftCalendarMonth,
  toLocalDateKey,
  toMonthInputValue,
} from './triggerCalendar'

const TRIGGER_PANEL_SESSION_LIST_LIMIT = 100

interface GraphNode {
  id: string
  data?: {
    label?: string
    [key: string]: unknown
  }
  [key: string]: unknown
}

interface AIInstance {
  ai_instance_id: string
  name: string
  profile_image_url?: string | null
  cognitive_pipeline?: unknown
  [key: string]: unknown
}

interface TriggerPanelStore {
  currentAI: AIInstance | null
  aiInstances: AIInstance[]
  nodes: GraphNode[]
  triggers: Trigger[]
  sessionId: string | null
  setTriggers: (triggers: Trigger[]) => void
  setCurrentAI: (ai: AIInstance) => void
  subscribeChatSession: (payload: {
    sessionKey: string
    sessionId: string | null
    sessionName?: string | null
    aiInstanceId: string
    aiName?: string
    profileImageUrl?: string | null
    source?: 'chat' | 'voice' | 'trigger' | (string & {})
    triggerId?: string
    executionId?: string
    eventsUrl?: string | null
    statusUrl?: string | null
    status?: 'idle' | 'streaming' | 'hitl' | 'completed' | 'error'
    executionStatus?: TriggerExecutionStatus
    deliveryStatus?: TriggerDeliveryStatus
    notify?: boolean
  }) => void
  triggerPanelOpenRequest: {
    requestId: number
    triggerId?: string
    mode?: 'view' | 'edit'
    source?: string
  } | null
  clearTriggerPanelOpenRequest: (requestId?: number) => void
}

const selectTriggerPanelStore = (state: TriggerPanelStore) => ({
  currentAI: state.currentAI,
  aiInstances: state.aiInstances,
  nodes: state.nodes,
  triggers: state.triggers,
  sessionId: state.sessionId,
  setTriggers: state.setTriggers,
  setCurrentAI: state.setCurrentAI,
  subscribeChatSession: state.subscribeChatSession,
  triggerPanelOpenRequest: state.triggerPanelOpenRequest,
  clearTriggerPanelOpenRequest: state.clearTriggerPanelOpenRequest,
})

interface TriggerPanelProps {
  onClose: () => void
  canvasNodeId?: string
  canvasBindMode?: 'global' | 'pinned'
  canvasTargetAiId?: string
  canvasTargetAiName?: string
}

interface TriggerItemProps {
  trigger: Trigger
  aiInstanceId: string
  expanded: boolean
  status?: TriggerStatus
  onToggle: (triggerId: string) => void
  onToggleEnabled: (triggerId: string, enabled: boolean) => void
  onFire: (trigger: Trigger) => void
  onEdit: (trigger: Trigger, focus?: TriggerEditorFocus) => void
  onDelete: (triggerId: string) => void
  firing: boolean
  interactionDisabled: boolean
  executionEnabled: boolean | null
  icon: ElementType
  focusHighlighted?: boolean
  rootRef?: (triggerId: string, element: HTMLDivElement | null) => void
  variant?: 'listener' | 'timeline'
  etaLabel?: string | null
  etaImminent?: boolean
}

interface TriggerEditorProps {
  canRun: boolean
  trigger: Trigger
  initialFocus?: TriggerEditorFocus
  aiInstanceId: string
  eventBusTopics: string[]
  sessions: Session[]
  nodes: GraphNode[]
  onSave: (trigger: Trigger) => Promise<void>
  onClose: () => void
}

type TriggerEditorMode = 'guided' | 'raw'
type TriggerPayloadEditorMode = 'chat' | 'json'
type TriggerEditorFocus = 'settings' | 'content'

type TriggerPanelView = 'list' | 'calendar'

interface TriggerEditorState {
  trigger: Trigger
  focus: TriggerEditorFocus
}
type TriggerPanelTranslator = ReturnType<typeof useTranslation>['t']

interface TriggerScheduleSummary {
  primary: string
  secondary?: string
  nextRun?: string
}

interface TriggerPayloadAttachment {
  filename?: string
  content_base64?: string
  mime?: string
  type?: string
  [key: string]: unknown
}

interface TriggerPayloadComposerState {
  userInput: string
  inputType: string
  attachments: TriggerPayloadAttachment[]
  extra: Record<string, unknown>
}

interface TriggerTypeOption {
  type: TriggerFormState['type']
  labelKey: TranslationKey
  descriptionKey: TranslationKey
}

interface SchedulePreset {
  id: string
  labelKey: TranslationKey
  descriptionKey: TranslationKey
  schedule_kind: TriggerFormState['schedule_kind']
  cron?: string
  interval_seconds?: string
}

const TRIGGER_TYPE_OPTIONS: TriggerTypeOption[] = [
  {
    type: 'api',
    labelKey: 'triggerPanel.editor.type.manualApi.label',
    descriptionKey: 'triggerPanel.editor.type.manualApi.description',
  },
  {
    type: 'schedule',
    labelKey: 'triggerPanel.editor.type.schedule.label',
    descriptionKey: 'triggerPanel.editor.type.schedule.description',
  },
  {
    type: 'event_bus',
    labelKey: 'triggerPanel.editor.type.eventBus.label',
    descriptionKey: 'triggerPanel.editor.type.eventBus.description',
  },
  {
    type: 'webhook',
    labelKey: 'triggerPanel.editor.type.webhook.label',
    descriptionKey: 'triggerPanel.editor.type.webhook.description',
  },
]

const SCHEDULE_PRESETS: SchedulePreset[] = [
  {
    id: 'interval_5m',
    labelKey: 'triggerPanel.editor.schedule.presets.everyFiveMinutes.label',
    descriptionKey: 'triggerPanel.editor.schedule.presets.everyFiveMinutes.description',
    schedule_kind: 'interval',
    interval_seconds: '300',
  },
  {
    id: 'interval_1h',
    labelKey: 'triggerPanel.editor.schedule.presets.everyHour.label',
    descriptionKey: 'triggerPanel.editor.schedule.presets.everyHour.description',
    schedule_kind: 'interval',
    interval_seconds: '3600',
  },
  {
    id: 'cron_weekdays_9am',
    labelKey: 'triggerPanel.editor.schedule.presets.weekdaysNine.label',
    descriptionKey: 'triggerPanel.editor.schedule.presets.weekdaysNine.description',
    schedule_kind: 'cron',
    cron: '0 9 * * MON-FRI',
  },
  {
    id: 'cron_daily_9am',
    labelKey: 'triggerPanel.editor.schedule.presets.dailyNine.label',
    descriptionKey: 'triggerPanel.editor.schedule.presets.dailyNine.description',
    schedule_kind: 'cron',
    cron: '0 9 * * *',
  },
]

const TRIGGER_INPUT_TYPE_SUGGESTIONS = ['text', 'multimodal']

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

const asRecord = (value: unknown): Record<string, unknown> | null => (
  value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
)

const extractGraphNodesFromPipeline = (pipeline: unknown): GraphNode[] => {
  const rawPipeline = asRecord(pipeline)
  if (!rawPipeline) return []
  const rawNodes = asRecord(rawPipeline.nodes)
  if (!rawNodes) return []
  const entryNodeId = normalizeText(rawPipeline.entry_node_id)
  return Object.entries(rawNodes)
    .map(([id, nodeValue]) => {
      const node = asRecord(nodeValue) || {}
      return {
        id,
        ...(node as Record<string, unknown>),
        ...(entryNodeId && id === entryNodeId ? { is_entry: true } : {}),
      }
    })
    .filter((node) => normalizeText(node.id).length > 0)
}

/* Node shape differs by scope: store nodes keep the processor ref at
   data.processorId, pipeline-flattened nodes at top-level processor_id. */
const readNodeProcessorId = (node: GraphNode | undefined): string => {
  if (!node) return ''
  const data = asRecord(node.data) || {}
  const candidates = [data.processorId, data.processor_id, node.processor_id]
  for (const candidate of candidates) {
    const value = normalizeText(candidate)
    if (value) return value
  }
  return ''
}

const readNodeIsEntry = (node: GraphNode): boolean => {
  const data = asRecord(node.data) || {}
  return data.isEntry === true || node.is_entry === true
}

/* Preset owner = the trigger's start-node processor, else the entry-node
   processor (same rule the backend resolves). */
const resolvePresetOwnerProcessorId = (
  nodes: GraphNode[],
  startNodeId: string,
): string => {
  const explicitStart = normalizeText(startNodeId)
  if (explicitStart) {
    const startNode = nodes.find((node) => normalizeText(node.id) === explicitStart)
    return readNodeProcessorId(startNode)
  }
  const entryNode = nodes.find(readNodeIsEntry)
  const entryProcessorId = readNodeProcessorId(entryNode)
  if (entryProcessorId) return entryProcessorId
  for (const node of nodes) {
    const processorId = readNodeProcessorId(node)
    if (processorId) return processorId
  }
  return ''
}

const getTriggerIcon = (type: TriggerType): ElementType => {
  const normalized = normalizeTrigger({ trigger_id: 'tmp', type, config: {} }).type
  switch (normalized) {
    case 'schedule':
      return Clock
    case 'event_bus':
      return Radio
    case 'webhook':
      return Webhook
    default:
      return Zap
  }
}

/* Literal class map so Tailwind's content scan sees these @layer components
   selectors — a template literal here gets the rules tree-shaken away. */
const TRIGGER_TYPE_ICON_CLASS: Record<string, string> = {
  api: 'trigger-icon--api',
  schedule: 'trigger-icon--schedule',
  event_bus: 'trigger-icon--event_bus',
  webhook: 'trigger-icon--webhook',
}

const triggerTypeClassName = (type: TriggerType): string => {
  const normalized = normalizeTrigger({ trigger_id: 'tmp', type, config: {} }).type
  return TRIGGER_TYPE_ICON_CLASS[normalized] ?? TRIGGER_TYPE_ICON_CLASS.api
}

const getTriggerRoleLabel = (trigger: Trigger, t: TriggerPanelTranslator): string => {
  const normalized = normalizeTrigger(trigger)
  if (normalized.type === 'schedule') {
    if (normalized.config.schedule_kind === 'interval') {
      return t('triggerPanel.roles.periodicIntervalDispatch')
    }
    return t('triggerPanel.roles.cronBasedDispatch')
  }
  if (normalized.type === 'event_bus') return t('triggerPanel.roles.eventTopicSubscriber')
  if (normalized.type === 'webhook') return t('triggerPanel.roles.externalHttpWebhookEntrypoint')
  return t('triggerPanel.roles.manualOrApiDispatch')
}

const getTriggerTypeLabel = (type: TriggerType, t: TriggerPanelTranslator): string => {
  const normalized = normalizeTrigger({ trigger_id: 'tmp', type, config: {} }).type
  if (normalized === 'schedule') return t('triggerPanel.types.schedule')
  if (normalized === 'event_bus') return t('triggerPanel.types.eventBus')
  if (normalized === 'webhook') return t('triggerPanel.types.webhook')
  return t('triggerPanel.types.api')
}

const JS_DAY_TO_WEEKDAY_VALUE: Record<number, string> = {
  0: 'SUN',
  1: 'MON',
  2: 'TUE',
  3: 'WED',
  4: 'THU',
  5: 'FRI',
  6: 'SAT',
}

const padTimeUnit = (value: number): string => String(value).padStart(2, '0')

const getWeekdayLabelFromJsDay = (day: number, t: TriggerPanelTranslator): string => {
  return getWeekdayLabel(JS_DAY_TO_WEEKDAY_VALUE[day] || '*', t)
}

const formatCronScheduleTime = (parts: ParsedTriggerCron): string | null => {
  const hour = parseExactInteger(parts.hour, 0, 23)
  const minute = parseExactInteger(parts.minute, 0, 59)
  const second = parseExactInteger(parts.second, 0, 59)
  if (hour === null || minute === null || second === null) return null
  return second > 0
    ? `${padTimeUnit(hour)}:${padTimeUnit(minute)}:${padTimeUnit(second)}`
    : `${padTimeUnit(hour)}:${padTimeUnit(minute)}`
}

const describeCronSchedule = (parts: ParsedTriggerCron, t: TriggerPanelTranslator): string => {
  const time = formatCronScheduleTime(parts)
  const dayOfMonth = normalizeCronToken(parts.dayOfMonth)
  const month = normalizeCronToken(parts.month)
  const dayOfWeek = normalizeCronToken(parts.dayOfWeek)

  if (!time) return t('triggerPanel.item.scheduleCronCustom')

  const dayNumber = parseExactInteger(dayOfMonth, 1, 31)
  const monthNumber = parseExactInteger(month, 1, 12)
  const weekdays = parseCronWeekdaySet(dayOfWeek)
  const isEveryDayOfMonth = isCronWildcard(dayOfMonth)
  const isEveryMonth = isCronWildcard(month)
  const isEveryWeekday = weekdays?.length === 7

  if (isEveryDayOfMonth && isEveryMonth && isEveryWeekday) {
    return t('triggerPanel.item.scheduleCronDaily', { time })
  }

  if (isEveryDayOfMonth && isEveryMonth && weekdays && weekdays.length > 0) {
    const weekdaysLabel = weekdays.length === 5 && weekdays.every((day) => day >= 1 && day <= 5)
      ? t('triggerPanel.item.scheduleWeekdays')
      : weekdays.map((day) => getWeekdayLabelFromJsDay(day, t)).join(', ')
    return t('triggerPanel.item.scheduleCronWeekly', { weekdays: weekdaysLabel, time })
  }

  if (dayNumber !== null && isEveryMonth && isCronWildcard(dayOfWeek)) {
    return t('triggerPanel.item.scheduleCronMonthly', { day: dayNumber, time })
  }

  if (dayNumber !== null && monthNumber !== null && isCronWildcard(dayOfWeek)) {
    return t('triggerPanel.item.scheduleCronYearly', { month: monthNumber, day: dayNumber, time })
  }

  return t('triggerPanel.item.scheduleCronCustom')
}

const getScheduleTimezone = (trigger: Trigger): string => {
  const normalized = normalizeTrigger(trigger)
  return normalizeText(normalized.config.timezone)
}

const formatScheduleDateTime = (date: Date, timezone: string, locale: Locale): string => {
  const localeCode = locale === 'ko' ? 'ko-KR' : 'en-US'
  try {
    return new Intl.DateTimeFormat(localeCode, {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      weekday: 'short',
      hour: '2-digit',
      minute: '2-digit',
      ...(timezone ? { timeZone: timezone } : {}),
    }).format(date)
  } catch {
    return new Intl.DateTimeFormat(localeCode, {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      weekday: 'short',
      hour: '2-digit',
      minute: '2-digit',
    }).format(date)
  }
}

const describeIntervalSeconds = (seconds: number, t: TriggerPanelTranslator): string => {
  if (seconds > 0 && seconds % 86400 === 0) {
    return t('triggerPanel.item.scheduleEveryDays', { count: seconds / 86400 })
  }
  if (seconds > 0 && seconds % 3600 === 0) {
    return t('triggerPanel.item.scheduleEveryHours', { count: seconds / 3600 })
  }
  if (seconds > 0 && seconds % 60 === 0) {
    return t('triggerPanel.item.scheduleEveryMinutes', { count: seconds / 60 })
  }
  return t('triggerPanel.item.scheduleEverySeconds', { seconds })
}

const buildTriggerScheduleSummary = (
  trigger: Trigger,
  status: TriggerStatus | undefined,
  t: TriggerPanelTranslator,
  locale: Locale
): TriggerScheduleSummary | null => {
  const normalized = normalizeTrigger(trigger)
  if (normalized.type !== 'schedule') return null

  const timezone = getScheduleTimezone(normalized)
  const timezoneLabel = timezone || t('triggerPanel.item.scheduleLocalTimezone')
  const registeredNextRun = readRegistrationNextRun(status)

  if (normalized.config.schedule_kind === 'interval') {
    const seconds = Number(normalized.config.interval_seconds)
    const primary = Number.isFinite(seconds) && seconds > 0
      ? describeIntervalSeconds(Math.trunc(seconds), t)
      : t('triggerPanel.item.scheduleIntervalNotSet')
    return {
      primary,
      secondary: Number.isFinite(seconds) && seconds > 0
        ? t('triggerPanel.item.scheduleTechnicalInterval', { seconds: Math.trunc(seconds), timezone: timezoneLabel })
        : undefined,
      nextRun: registeredNextRun ? formatScheduleDateTime(registeredNextRun, timezone, locale) : undefined,
    }
  }

  const cronExpression = typeof normalized.config.cron === 'string' ? normalized.config.cron : ''
  const parts = parseTriggerCron(cronExpression)
  const nextRun = registeredNextRun || (parts ? computeNextCronRun(parts, new Date(), timezone) : null)

  return {
    primary: parts ? describeCronSchedule(parts, t) : t('triggerPanel.item.scheduleCronNotSet'),
    secondary: cronExpression
      ? t('triggerPanel.item.scheduleTechnicalCron', { cron: cronExpression, timezone: timezoneLabel })
      : undefined,
    nextRun: nextRun ? formatScheduleDateTime(nextRun, timezone, locale) : undefined,
  }
}

/* Next-run resolution for the timeline rail: prefer the scheduler-registered
   next fire time, fall back to a candidate in the configured schedule timezone. Interval
   schedules without a registration have no resolvable next run. */
const resolveTriggerNextRunDate = (trigger: Trigger, status?: TriggerStatus): Date | null => {
  const normalized = normalizeTrigger(trigger)
  if (normalized.type !== 'schedule') return null
  const registered = readRegistrationNextRun(status)
  if (registered) return registered
  if (normalized.config.schedule_kind === 'interval') return null
  const cronExpression = typeof normalized.config.cron === 'string' ? normalized.config.cron : ''
  const parts = parseTriggerCron(cronExpression)
  return parts ? computeNextCronRun(parts, new Date(), getScheduleTimezone(normalized)) : null
}

const formatTriggerEta = (
  nextRun: Date | null,
  t: TriggerPanelTranslator
): { label: string; imminent: boolean } | null => {
  if (!nextRun) return null
  const diffMs = nextRun.getTime() - Date.now()
  if (diffMs <= 0) return { label: t('triggerPanel.timeline.etaSoon' as TranslationKey), imminent: true }
  const minutes = Math.round(diffMs / 60000)
  if (minutes < 1) return { label: t('triggerPanel.timeline.etaSoon' as TranslationKey), imminent: true }
  if (minutes < 60) {
    return {
      label: t('triggerPanel.timeline.etaMinutes' as TranslationKey, { count: minutes }),
      imminent: true,
    }
  }
  const hours = Math.round(minutes / 60)
  if (hours < 24) {
    return {
      label: t('triggerPanel.timeline.etaHours' as TranslationKey, { count: hours }),
      imminent: false,
    }
  }
  const days = Math.round(hours / 24)
  if (days <= 1) return { label: t('triggerPanel.timeline.etaTomorrow' as TranslationKey), imminent: false }
  return { label: t('triggerPanel.timeline.etaDays' as TranslationKey, { count: days }), imminent: false }
}

const formatTimelineTickTime = (nextRun: Date, locale: Locale): string => {
  const localeCode = locale === 'ko' ? 'ko-KR' : 'en-US'
  return new Intl.DateTimeFormat(localeCode, { hour: '2-digit', minute: '2-digit' }).format(nextRun)
}

const formatTimelineTickDay = (nextRun: Date, t: TriggerPanelTranslator, locale: Locale): string => {
  const now = new Date()
  const startOfDay = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
  const dayDiff = Math.round((startOfDay(nextRun) - startOfDay(now)) / 86400000)
  if (dayDiff <= 0) return t('triggerPanel.timeline.today' as TranslationKey)
  if (dayDiff === 1) return t('triggerPanel.timeline.tomorrow' as TranslationKey)
  const localeCode = locale === 'ko' ? 'ko-KR' : 'en-US'
  return new Intl.DateTimeFormat(localeCode, { month: 'short', day: 'numeric' }).format(nextRun)
}

const summarizeSessionBinding = (trigger: Trigger, t: TriggerPanelTranslator): string => {
  const normalized = normalizeTrigger(trigger)
  const binding = asRecord(normalized.config.session_binding)
  const mode = normalizeText(binding?.mode).toLowerCase()
  if (mode === 'named') {
    const displayName = normalizeText(binding?.display_name) || normalizeText(binding?.name)
    return displayName
      ? t('triggerPanel.item.details.namedSession' as TranslationKey, { name: displayName })
      : t('triggerPanel.item.details.namedSessionFallback' as TranslationKey)
  }
  const explicitSessionId = normalizeText(normalized.config.session_id)
  if (explicitSessionId) {
    return explicitSessionId
  }
  return t('triggerPanel.item.details.autoSession')
}

const toPersistedTriggerDefinition = (trigger: Trigger): Trigger => {
  const normalized = normalizeTrigger(trigger)
  return {
    trigger_id: normalized.trigger_id,
    type: normalized.type,
    enabled: normalized.enabled !== false,
    ...(normalized.max_invocations != null
      ? {
          max_invocations: normalized.max_invocations,
          remaining_invocations: normalized.remaining_invocations,
          is_exhausted: normalized.is_exhausted ?? false,
        }
      : {}),
    config: normalized.config,
  }
}

const stringifyRenderSignature = (value: unknown): string => {
  try {
    return JSON.stringify(value) ?? ''
  } catch {
    return String(value)
  }
}

const getTriggerDefinitionRenderSignature = (trigger: Trigger): string => {
  const normalized = toPersistedTriggerDefinition(trigger)
  return stringifyRenderSignature({
    trigger_id: normalized.trigger_id,
    type: normalized.type,
    enabled: normalized.enabled !== false,
    max_invocations: normalized.max_invocations ?? null,
    remaining_invocations: normalized.remaining_invocations ?? null,
    is_exhausted: normalized.is_exhausted ?? false,
    config: normalized.config,
  })
}

const areTriggerDefinitionsRenderEqual = (previous: Trigger, next: Trigger): boolean => (
  previous === next || getTriggerDefinitionRenderSignature(previous) === getTriggerDefinitionRenderSignature(next)
)

const reuseStableTriggerDefinitions = (previous: Trigger[], next: Trigger[]): Trigger[] => {
  if (previous.length === 0 || next.length === 0) return next

  const previousById = new Map(previous.map((trigger) => [trigger.trigger_id, trigger]))
  let matchesPreviousOrder = previous.length === next.length
  const merged = next.map((trigger, index) => {
    const previousTrigger = previousById.get(trigger.trigger_id)
    if (previousTrigger && areTriggerDefinitionsRenderEqual(previousTrigger, trigger)) {
      if (previous[index] !== previousTrigger) {
        matchesPreviousOrder = false
      }
      return previousTrigger
    }
    matchesPreviousOrder = false
    return trigger
  })

  return matchesPreviousOrder ? previous : merged
}

const getTriggerStatusRenderSignature = (status?: TriggerStatus): string => {
  if (!status) return ''
  return stringifyRenderSignature({
    trigger_id: status.trigger_id,
    type: status.type,
    role: status.role,
    enabled: status.enabled,
    max_invocations: status.max_invocations ?? null,
    remaining_invocations: status.remaining_invocations ?? null,
    is_exhausted: status.is_exhausted ?? false,
    is_registered: status.is_registered,
    registration: status.registration ?? null,
    config: status.config,
  })
}

const areTriggerStatusesRenderEqual = (previous?: TriggerStatus, next?: TriggerStatus): boolean => (
  previous === next || getTriggerStatusRenderSignature(previous) === getTriggerStatusRenderSignature(next)
)

const reuseTriggerStatusMap = (previous: Record<string, TriggerStatus>, next: Record<string, TriggerStatus>) => {
  const previousKeys = Object.keys(previous)
  const nextKeys = Object.keys(next)
  let changed = previousKeys.length !== nextKeys.length
  const merged: Record<string, TriggerStatus> = {}

  for (const [triggerId, status] of Object.entries(next)) {
    const previousStatus = previous[triggerId]
    if (previousStatus && areTriggerStatusesRenderEqual(previousStatus, status)) {
      merged[triggerId] = previousStatus
    } else {
      changed = true
      merged[triggerId] = status
    }
  }

  return changed ? merged : previous
}

const applyTriggerEnableTransition = (trigger: Trigger, enabled: boolean): Trigger => {
  const normalized = toPersistedTriggerDefinition(trigger)
  if (!enabled) {
    return toPersistedTriggerDefinition({ ...normalized, enabled: false })
  }
  if (typeof normalized.max_invocations === 'number') {
    const remaining = typeof normalized.remaining_invocations === 'number'
      ? normalized.remaining_invocations
      : normalized.max_invocations
    if (remaining <= 0) {
      return toPersistedTriggerDefinition({
        ...normalized,
        enabled: true,
        remaining_invocations: normalized.max_invocations,
        is_exhausted: false,
      })
    }
  }
  return toPersistedTriggerDefinition({ ...normalized, enabled: true })
}

const shortenId = (id?: string): string => {
  if (!id) return '-'
  if (id.length <= 14) return id
  return `${id.slice(0, 8)}...${id.slice(-4)}`
}

const buildWebhookPath = (aiInstanceId: string, triggerId: string): string => {
  const safeTriggerId = (triggerId || '').trim()
  if (!safeTriggerId) return ''
  return `/api/v1/webhooks/${aiInstanceId}/${safeTriggerId}`
}

const buildWebhookUrl = (aiInstanceId: string, triggerId: string): string => {
  if (typeof window === 'undefined') return ''
  const path = buildWebhookPath(aiInstanceId, triggerId)
  if (!path) return ''
  return `${window.location.origin}${path}`
}

const tryParseJsonObject = (rawText: string): Record<string, unknown> | null => {
  if (!rawText.trim()) return {}
  try {
    const parsed = JSON.parse(rawText)
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>
    }
  } catch {
    return null
  }
  return null
}

const DEFAULT_TRIGGER_INPUT_TYPE = 'text'

const inferAttachmentType = (mime?: string, filename?: string): string => {
  if (mime?.startsWith('image/')) return 'image'
  if (mime?.startsWith('audio/')) return 'audio'
  if (mime?.startsWith('video/')) return 'video'

  const lowerFilename = (filename || '').toLowerCase()
  if (/\.(png|jpe?g|gif|webp|bmp|svg|ico|heic|heif)$/.test(lowerFilename)) return 'image'
  if (/\.(mp3|wav|m4a|aac|ogg|flac|weba)$/.test(lowerFilename)) return 'audio'
  if (/\.(mp4|mov|avi|mkv|webm|m4v)$/.test(lowerFilename)) return 'video'
  return 'file'
}

const normalizePayloadAttachments = (value: unknown): TriggerPayloadAttachment[] => {
  if (!Array.isArray(value)) return []

  return value
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === 'object' && !Array.isArray(item)))
    .map((item) => {
      const filename = typeof item.filename === 'string' ? item.filename : undefined
      const mime = typeof item.mime === 'string' ? item.mime : undefined
      const declaredType = typeof item.type === 'string' ? item.type.trim() : ''
      const type = declaredType || inferAttachmentType(mime, filename)

      return {
        ...item,
        ...(filename ? { filename } : {}),
        ...(mime ? { mime } : {}),
        ...(type ? { type } : {}),
      }
    })
}

const extractPayloadComposerState = (payload: Record<string, unknown>): TriggerPayloadComposerState => {
  const extra = { ...payload }
  const userInput = typeof extra.user_input === 'string' ? extra.user_input : ''
  const inputTypeRaw = typeof extra.input_type === 'string' ? extra.input_type.trim() : ''
  const attachments = normalizePayloadAttachments(extra.attachments)

  delete extra.user_input
  delete extra.input_type
  delete extra.attachments
  delete extra.session_id
  delete extra.world_session_id

  return {
    userInput,
    inputType: inputTypeRaw || DEFAULT_TRIGGER_INPUT_TYPE,
    attachments,
    extra,
  }
}

const parsePayloadComposerState = (rawPayloadText: string): TriggerPayloadComposerState => {
  const payload = tryParseJsonObject(rawPayloadText)
  if (!payload) {
    return {
      userInput: '',
      inputType: DEFAULT_TRIGGER_INPUT_TYPE,
      attachments: [],
      extra: {},
    }
  }
  return extractPayloadComposerState(payload)
}

const buildPayloadFromComposerState = (state: TriggerPayloadComposerState): Record<string, unknown> => {
  const payload: Record<string, unknown> = { ...state.extra }
  const userInput = state.userInput
  const normalizedInputType = state.inputType.trim() || DEFAULT_TRIGGER_INPUT_TYPE
  const attachments = normalizePayloadAttachments(state.attachments)
  const hasUserInput = userInput.trim().length > 0

  if (hasUserInput) payload.user_input = userInput
  if (attachments.length > 0) payload.attachments = attachments

  if (normalizedInputType !== DEFAULT_TRIGGER_INPUT_TYPE) {
    payload.input_type = normalizedInputType
  }

  delete payload.session_id
  delete payload.world_session_id
  return payload
}

const buildWebhookCurlExample = (webhookUrl: string, signatureHeader: string): string => {
  const lines = [
    `curl -X POST "${webhookUrl}"`,
    '  -H "Content-Type: application/json"',
    `  -H "${signatureHeader}: sha256=<hex-signature>"`,
    "  -d '{\"event\":\"demo\",\"source\":\"trigger_editor\"}'",
  ]
  return lines.join(' \\\n')
}

const toDateInputValue = (model: CronBuilderModel): string => {
  const year = new Date().getFullYear()
  const monthNumber =
    model.month === '*'
      ? new Date().getMonth() + 1
      : Number.isFinite(Number(model.month))
        ? Number(model.month)
        : new Date().getMonth() + 1
  const dayNumber =
    model.dayOfMonth === '*'
      ? new Date().getDate()
      : Number.isFinite(Number(model.dayOfMonth))
        ? Number(model.dayOfMonth)
        : new Date().getDate()

  const month = String(Math.min(Math.max(monthNumber, 1), 12)).padStart(2, '0')
  const day = String(Math.min(Math.max(dayNumber, 1), 31)).padStart(2, '0')
  return `${year}-${month}-${day}`
}

const getWeekdayLabel = (value: string, t: TriggerPanelTranslator): string => {
  const normalized = (value || '').trim().toUpperCase()
  if (normalized === 'SUN') return t('triggerPanel.editor.schedule.weekdays.sun')
  if (normalized === 'MON') return t('triggerPanel.editor.schedule.weekdays.mon')
  if (normalized === 'TUE') return t('triggerPanel.editor.schedule.weekdays.tue')
  if (normalized === 'WED') return t('triggerPanel.editor.schedule.weekdays.wed')
  if (normalized === 'THU') return t('triggerPanel.editor.schedule.weekdays.thu')
  if (normalized === 'FRI') return t('triggerPanel.editor.schedule.weekdays.fri')
  if (normalized === 'SAT') return t('triggerPanel.editor.schedule.weekdays.sat')
  return t('triggerPanel.editor.schedule.weekdays.every')
}

const buildCronPreviewText = (model: CronBuilderModel, t: TriggerPanelTranslator): string => {
  const time = buildTimeInputValue(model)
  const dayOfMonth = model.dayOfMonth === '*' ? '1' : model.dayOfMonth
  const month = model.month === '*' ? '1' : model.month

  if (model.mode === 'daily') {
    return t('triggerPanel.editor.schedule.preview.daily', { time })
  }
  if (model.mode === 'weekly') {
    return t('triggerPanel.editor.schedule.preview.weekly', {
      weekday: getWeekdayLabel(model.dayOfWeek, t),
      time,
    })
  }
  if (model.mode === 'monthly') {
    return t('triggerPanel.editor.schedule.preview.monthly', { day: dayOfMonth, time })
  }
  if (model.mode === 'yearly') {
    return t('triggerPanel.editor.schedule.preview.yearly', {
      month,
      day: dayOfMonth,
      time,
    })
  }

  const customCron = buildCronExpression(model)
  return t('triggerPanel.editor.schedule.preview.custom', { cron: customCron || '-' })
}

const toSixFieldCronParts = (cronExpression: string): string[] | null => {
  const normalized = (cronExpression || '').trim().replace(/\s+/g, ' ')
  if (!normalized) return null
  const parts = normalized.split(' ')
  if (parts.length === 6) return parts
  if (parts.length === 5) return ['0', ...parts]
  return null
}

const buildCronFieldGuideText = (cronExpression: string, t: TriggerPanelTranslator): string => {
  const parts = toSixFieldCronParts(cronExpression)
  if (!parts) return t('triggerPanel.editor.schedule.fieldGuideInvalid')
  const [second, minute, hour, day, month, weekday] = parts
  return t('triggerPanel.editor.schedule.fieldGuideValue', {
    second,
    minute,
    hour,
    day,
    month,
    weekday,
  })
}

const buildFireRequest = (trigger: Trigger): Record<string, unknown> => {
  const config = normalizeTrigger(trigger).config
  const payload =
    config.input_payload && typeof config.input_payload === 'object' && !Array.isArray(config.input_payload)
      ? { ...config.input_payload }
      : {}

  const hasUserInput = Object.prototype.hasOwnProperty.call(payload, 'user_input')
  const userInput = hasUserInput ? payload.user_input : ''
  const inputType =
    typeof payload.input_type === 'string' && payload.input_type.trim().length > 0 ? payload.input_type.trim() : undefined
  const attachments = Array.isArray(payload.attachments) ? payload.attachments : undefined

  delete payload.user_input
  delete payload.input_type
  delete payload.attachments

  if (typeof config.session_id === 'string' && config.session_id.trim()) {
    payload.session_id = config.session_id.trim()
  }
  if (typeof config.world_session_id === 'string' && config.world_session_id.trim()) {
    payload.world_session_id = config.world_session_id.trim()
  }

  const request: Record<string, unknown> = { user_input: userInput }

  if (inputType) {
    request.input_type = inputType
  }

  if (attachments && attachments.length > 0) {
    request.attachments = attachments
  }

  if (typeof payload.session_id === 'string') {
    request.session_id = payload.session_id
    delete payload.session_id
  }
  if (typeof payload.world_session_id === 'string') {
    request.world_session_id = payload.world_session_id
    delete payload.world_session_id
  }

  if (Object.keys(payload).length > 0) {
    request.extra = payload
  }

  return request
}

function TriggerPanel({
  onClose,
  canvasNodeId,
  canvasBindMode,
  canvasTargetAiId,
  canvasTargetAiName,
}: TriggerPanelProps) {
  const { t, locale } = useTranslation()
  const localBinding = useViewportLocalBinding()
  const effectiveCanvasBindMode: 'global' | 'pinned' = (
    canvasBindMode ?? localBinding.bindMode
  ) === 'pinned'
    ? 'pinned'
    : 'global'
  const effectiveCanvasTargetAiId = normalizeText(canvasTargetAiId || localBinding.aiId)
  const effectiveCanvasTargetAiName = normalizeText(canvasTargetAiName || localBinding.aiName)
  const isCanvasScoped = Boolean(canvasNodeId || localBinding.canvasNodeId || localBinding.isCanvasScoped)
  const isPinnedCanvasScope = isCanvasScoped && effectiveCanvasBindMode === 'pinned'
  const loadFailedMessage = t('triggerPanel.messages.loadFailed')
  const {
    currentAI,
    aiInstances,
    nodes,
    triggers,
    sessionId,
    setTriggers,
    setCurrentAI,
    subscribeChatSession,
    triggerPanelOpenRequest,
    clearTriggerPanelOpenRequest,
  } = useStore(selectTriggerPanelStore as any, shallow) as unknown as TriggerPanelStore

  const scopedAI = useMemo<AIInstance | null>(() => {
    if (!isPinnedCanvasScope) return null
    if (effectiveCanvasTargetAiId) {
      const byId = aiInstances.find((ai) => normalizeText(ai.ai_instance_id) === effectiveCanvasTargetAiId)
      if (byId) return byId
    }
    if (!effectiveCanvasTargetAiId && effectiveCanvasTargetAiName) {
      const lowerName = effectiveCanvasTargetAiName.toLowerCase()
      const byName = aiInstances.find((ai) => normalizeText(ai.name).toLowerCase() === lowerName)
      if (byName) return byName
    }
    if (!effectiveCanvasTargetAiId) return null
    return {
      ai_instance_id: effectiveCanvasTargetAiId,
      name: effectiveCanvasTargetAiName || 'Bound AI',
      cognitive_pipeline: null,
    }
  }, [aiInstances, effectiveCanvasTargetAiId, effectiveCanvasTargetAiName, isPinnedCanvasScope])

  const activeAI = isPinnedCanvasScope ? scopedAI : currentAI
  const activeAiInstanceId = normalizeText(activeAI?.ai_instance_id) || null

  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [gateEnabled, setGateEnabled] = useState<boolean | null>(null)
  const [gateSaving, setGateSaving] = useState(false)
  const [gateNotice, setGateNotice] = useState<'syncFailed' | 'saveFailed' | null>(null)
  const executionEnabled = gateSaving ? null : gateEnabled
  const scopeRef = useRef<{
    aiId: string | null
    read: number
    status: number
    writing: boolean
  } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)
  const [expandedTrigger, setExpandedTrigger] = useState<string | null>(null)
  const [editingTrigger, setEditingTrigger] = useState<TriggerEditorState | null>(null)
  const [firingTrigger, setFiringTrigger] = useState<string | null>(null)
  const [schedulerStatus, setSchedulerStatus] = useState<SchedulerStatus | null>(null)
  const [triggerStatuses, setTriggerStatuses] = useState<Record<string, TriggerStatus>>({})
  const [sessions, setSessions] = useState<Session[]>([])
  const [eventBusTopics, setEventBusTopics] = useState<string[]>([])
  const [scopedNodes, setScopedNodes] = useState<GraphNode[]>([])
  const [scopedTriggers, setScopedTriggers] = useState<Trigger[]>([])
  const [focusHighlightedTriggerId, setFocusHighlightedTriggerId] = useState<string | null>(null)

  const [panelView, setPanelView] = useState<TriggerPanelView>('list')
  const [calendarMonth, setCalendarMonth] = useState(() => {
    const now = new Date()
    return new Date(now.getFullYear(), now.getMonth(), 1)
  })
  const [selectedCalendarDateKey, setSelectedCalendarDateKey] = useState(() => toLocalDateKey(new Date()))
  const scopedRefreshTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const triggerCardRefs = useRef<Record<string, HTMLDivElement | null>>({})
  const triggerFocusTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const normalizedTriggersRef = useRef<Trigger[]>([])
  const triggerStatusesRef = useRef<Record<string, TriggerStatus>>({})

  // A → B → A is a new scope, even though the ID matches the first request.
  useLayoutEffect(() => {
    scopeRef.current = { aiId: activeAiInstanceId, read: 0, status: 0, writing: false }
    setGateEnabled(null)
    setGateSaving(false)
    setGateNotice(null)
    setTriggerStatuses({})
    setScopedTriggers([])
    setEditingTrigger(null)
    setExpandedTrigger(null)
    setSaving(false)
    setFiringTrigger(null)
    setSuccess(null)
    setError(null)
    return () => {
      scopeRef.current = null
      if (scopedRefreshTimerRef.current) clearTimeout(scopedRefreshTimerRef.current)
    }
  }, [activeAiInstanceId, isPinnedCanvasScope])
  const [confirmDelete, confirmModalProps] = useConfirm()

  const effectiveNodes = isPinnedCanvasScope ? scopedNodes : nodes
  const effectiveTriggers = isPinnedCanvasScope ? scopedTriggers : triggers

  const setEffectiveTriggers = useCallback((nextTriggers: Trigger[]) => {
    if (isPinnedCanvasScope) {
      setScopedTriggers(nextTriggers)
      return
    }
    setTriggers(nextTriggers)
  }, [isPinnedCanvasScope, setTriggers])

  const normalizedTriggers = useMemo(() => {
    const nextTriggers = (Array.isArray(effectiveTriggers) ? effectiveTriggers : [])
      .map((trigger) => toPersistedTriggerDefinition(trigger))
    return reuseStableTriggerDefinitions(normalizedTriggersRef.current, nextTriggers)
  }, [effectiveTriggers])

  /* Timeline projection: always-armed listeners (webhook/event/manual) on the
     shelf, schedule triggers docked to the time rail sorted by next run.
     etaRefreshTick re-derives countdown labels once a minute. */
  const [etaRefreshTick, setEtaRefreshTick] = useState(0)
  useEffect(() => {
    const timer = window.setInterval(() => setEtaRefreshTick((tick) => tick + 1), 60000)
    return () => window.clearInterval(timer)
  }, [])

  const listenerTriggers = useMemo(
    () => normalizedTriggers.filter((trigger) => normalizeTrigger(trigger).type !== 'schedule'),
    [normalizedTriggers]
  )

  const timelineEntries = useMemo(() => {
    void etaRefreshTick
    return normalizedTriggers
      .filter((trigger) => normalizeTrigger(trigger).type === 'schedule')
      .map((trigger) => ({
        trigger,
        nextRun: executionEnabled && (triggerStatuses[trigger.trigger_id]?.enabled ?? trigger.enabled !== false)
          ? resolveTriggerNextRunDate(trigger, triggerStatuses[trigger.trigger_id])
          : null,
      }))
      .sort((a, b) => {
        const aTime = a.nextRun ? a.nextRun.getTime() : Number.POSITIVE_INFINITY
        const bTime = b.nextRun ? b.nextRun.getTime() : Number.POSITIVE_INFINITY
        return aTime - bTime
      })
  }, [normalizedTriggers, triggerStatuses, etaRefreshTick, executionEnabled])


  const scheduleTriggers = useMemo(
    () => normalizedTriggers.filter((trigger) => normalizeTrigger(trigger).type === 'schedule'),
    [normalizedTriggers]
  )

  const calendarProjection = useMemo(() => (
    buildTriggerCalendarProjection(scheduleTriggers, triggerStatuses, calendarMonth)
  ), [calendarMonth, scheduleTriggers, triggerStatuses, etaRefreshTick])


  const resolveCalendarScheduleSummary = useCallback((trigger: Trigger, status?: TriggerStatus) => (
    buildTriggerScheduleSummary(trigger, status, t, locale)?.primary || null
  ), [locale, t])

  useEffect(() => {
    normalizedTriggersRef.current = normalizedTriggers
  }, [normalizedTriggers])

  useEffect(() => {
    triggerStatusesRef.current = triggerStatuses
  }, [triggerStatuses])

  useEffect(() => {
    if (!triggerPanelOpenRequest) return

    const { requestId, triggerId, mode } = triggerPanelOpenRequest
    const normalizedTriggerId = normalizeText(triggerId)
    if (!normalizedTriggerId) {
      clearTriggerPanelOpenRequest(requestId)
      return
    }

    const targetTrigger = normalizedTriggers.find((trigger) => trigger.trigger_id === normalizedTriggerId)
    if (!targetTrigger) return

    setPanelView('list')
    setExpandedTrigger(normalizedTriggerId)
    setFocusHighlightedTriggerId(normalizedTriggerId)
    const targetElement = triggerCardRefs.current[normalizedTriggerId]
    if (targetElement) {
      targetElement.scrollIntoView({ block: 'center', behavior: 'smooth' })
    }
    if (mode === 'edit') {
      setEditingTrigger({ trigger: targetTrigger, focus: 'settings' })
    }

    if (triggerFocusTimerRef.current) {
      clearTimeout(triggerFocusTimerRef.current)
    }
    triggerFocusTimerRef.current = setTimeout(() => {
      setFocusHighlightedTriggerId((current) => (current === normalizedTriggerId ? null : current))
      triggerFocusTimerRef.current = null
    }, 2400)

    clearTriggerPanelOpenRequest(requestId)
  }, [clearTriggerPanelOpenRequest, normalizedTriggers, triggerPanelOpenRequest])

  const loadTriggerStatuses = useCallback(
    async (aiInstanceId: string, triggerList: Trigger[]) => {
      const scope = scopeRef.current
      if (!scope || scope.aiId !== aiInstanceId) return
      const request = ++scope.status
      const entries = await Promise.all(
        triggerList.map(async (trigger) => {
          try {
            const status = await apiClient.getTriggerStatus(aiInstanceId, trigger.trigger_id)
            return [trigger.trigger_id, status] as const
          } catch {
            return null
          }
        })
      )

      if (scope !== scopeRef.current || request !== scope.status) return
      const next: Record<string, TriggerStatus> = {}
      entries.forEach((entry) => {
        if (!entry) return
        next[entry[0]] = entry[1]
      })
      setTriggerStatuses((previous) => reuseTriggerStatusMap(previous, next))
    },
    []
  )

  const refreshAll = useCallback(async () => {
    const scope = scopeRef.current
    if (!activeAiInstanceId || !scope || scope.aiId !== activeAiInstanceId || scope.writing) return
    const request = ++scope.read
    const isCurrent = () => scopeRef.current === scope && request === scope.read

    setLoading(true)
    setError(null)

    const aiInstanceId = activeAiInstanceId

    try {
      const details = Promise.all([
        apiClient.getSchedulerStatus().catch(() => null),
        apiClient.listSessions(aiInstanceId, {
          limit: TRIGGER_PANEL_SESSION_LIST_LIMIT,
          includeDisplayMessageCounts: false,
          includeRuntimeSummary: false,
        }).catch(() => []),
        apiClient.getEventBusSubscriptions().catch(() => null),
        isPinnedCanvasScope
          ? apiClient.getAIInstance(aiInstanceId).catch(() => null)
          : Promise.resolve(null),
      ])

      const list = await apiClient.listTriggers(aiInstanceId)
      if (!isCurrent()) return
      if (list.ai_instance_id !== aiInstanceId) throw new Error('Mismatched trigger list owner')
      const normalized = list.triggers.map((trigger) => toPersistedTriggerDefinition(trigger))
      const stableNormalized = reuseStableTriggerDefinitions(normalizedTriggersRef.current, normalized)
      setEffectiveTriggers(stableNormalized)
      setGateEnabled(typeof list.triggers_enabled === 'boolean' ? list.triggers_enabled : null)
      const [[schedulerRes, sessionsRes, eventBusRes, scopedAiSnapshot]] = await Promise.all([
        details,
        loadTriggerStatuses(aiInstanceId, stableNormalized),
      ])
      if (!isCurrent()) return
      setSchedulerStatus(schedulerRes)
      setSessions(Array.isArray(sessionsRes) ? sessionsRes : [])
      setEventBusTopics(Array.isArray(eventBusRes?.topics) ? eventBusRes.topics : [])
      if (isPinnedCanvasScope) {
        const scopedPipeline = scopedAiSnapshot?.cognitive_pipeline ?? activeAI?.cognitive_pipeline
        setScopedNodes(extractGraphNodesFromPipeline(scopedPipeline))
      }
    } catch (err) {
      if (!isCurrent()) return
      console.error('Failed to refresh trigger panel data:', err)
      setError(loadFailedMessage)
    } finally {
      if (isCurrent()) setLoading(false)
    }
  }, [
    activeAI?.cognitive_pipeline,
    activeAiInstanceId,
    isPinnedCanvasScope,
    loadFailedMessage,
    loadTriggerStatuses,
    setEffectiveTriggers,
  ])

  const scheduleScopedRefresh = useCallback(() => {
    if (scopedRefreshTimerRef.current) {
      clearTimeout(scopedRefreshTimerRef.current)
    }
    scopedRefreshTimerRef.current = setTimeout(() => {
      scopedRefreshTimerRef.current = null
      void refreshAll()
    }, 120)
  }, [refreshAll])

  const applyTriggerInvocationState = useCallback(
    (payload: Record<string, unknown>) => {
      const triggerId = normalizeText(payload.trigger_id)
      if (!triggerId) return

      const maxInvocations = typeof payload.max_invocations === 'number'
        ? Math.max(0, Math.trunc(payload.max_invocations))
        : null
      const remainingInvocations = typeof payload.remaining_invocations === 'number'
        ? Math.max(0, Math.trunc(payload.remaining_invocations))
        : null
      const enabled = typeof payload.enabled === 'boolean' ? payload.enabled : null
      const isExhausted = typeof payload.is_exhausted === 'boolean'
        ? payload.is_exhausted
        : remainingInvocations !== null && remainingInvocations <= 0

      const currentTriggers = normalizedTriggersRef.current
      let changed = false
      const nextTriggers = currentTriggers.map((trigger) => {
        if (trigger.trigger_id !== triggerId) return trigger
        changed = true
        return toPersistedTriggerDefinition({
          ...trigger,
          ...(enabled !== null ? { enabled } : {}),
          ...(maxInvocations !== null ? { max_invocations: maxInvocations } : {}),
          ...(remainingInvocations !== null ? { remaining_invocations: remainingInvocations } : {}),
          is_exhausted: isExhausted,
        })
      })
      if (changed) {
        setEffectiveTriggers(reuseStableTriggerDefinitions(currentTriggers, nextTriggers))
      }

      setTriggerStatuses((previous) => {
        const current = previous[triggerId]
        if (!current) return previous
        return {
          ...previous,
          [triggerId]: {
            ...current,
            ...(enabled !== null ? { enabled } : {}),
            ...(maxInvocations !== null ? { max_invocations: maxInvocations } : {}),
            ...(remainingInvocations !== null ? { remaining_invocations: remainingInvocations } : {}),
            is_exhausted: isExhausted,
          },
        }
      })
    },
    [setEffectiveTriggers]
  )

  useEffect(() => {
    return () => {
      if (scopedRefreshTimerRef.current) {
        clearTimeout(scopedRefreshTimerRef.current)
        scopedRefreshTimerRef.current = null
      }
      if (triggerFocusTimerRef.current) {
        clearTimeout(triggerFocusTimerRef.current)
        triggerFocusTimerRef.current = null
      }
    }
  }, [])

  useOwnerScopedStateEvents({
    ownerId: activeAiInstanceId,
    enabled: Boolean(activeAiInstanceId),
    onEvent: ({ event, data }) => {
      if (!activeAiInstanceId) return
      if (event === 'heartbeat' || event === 'connected') return

      const payload = asRecord(data) || {}
      const eventAiId = normalizeText(payload.ai_instance_id || payload.owner_profile_id || payload.owner_id)
      if (eventAiId && eventAiId !== activeAiInstanceId) return

      if (event === 'trigger_exhausted') {
        const exhaustedTriggerId = normalizeText(payload.trigger_id)
        const remaining = typeof payload.remaining_invocations === 'number' ? payload.remaining_invocations : 0
        applyTriggerInvocationState(payload)
        scheduleScopedRefresh()
        setSuccess(
          t('triggerPanel.messages.triggerExhausted' as TranslationKey, {
            triggerId: exhaustedTriggerId || t('triggerPanel.currentAi'),
            remaining,
          })
        )
        setTimeout(() => setSuccess(null), 2600)
        return
      }

      if (event === 'session_updated') {
        scheduleScopedRefresh()
        return
      }

      if (event === 'state_update') {
        const target = normalizeText(payload.target)
        if (target === 'triggers') {
          applyTriggerInvocationState(payload)
          scheduleScopedRefresh()
          return
        }
        if (target && target !== 'sessions') return
        scheduleScopedRefresh()
      }
    },
  })

  useEffect(() => {
    if (!activeAiInstanceId) return
    refreshAll()
  }, [activeAiInstanceId, refreshAll])

  const handleGateChange = useCallback(async (enabled: boolean) => {
    const scope = scopeRef.current
    if (!activeAiInstanceId || scope?.aiId !== activeAiInstanceId || scope.writing || gateEnabled === null) return
    scope.writing = true
    ++scope.read
    ++scope.status
    setGateSaving(true)
    setGateNotice(null)
    setSuccess(null)
    setError(null)
    try {
      const result = await apiClient.setTriggerGate(activeAiInstanceId, enabled)
      if (scope !== scopeRef.current) return
      if (result.ai_instance_id !== activeAiInstanceId || typeof result.triggers_enabled !== 'boolean') {
        throw new Error('Invalid trigger gate response')
      }
      setGateEnabled(result.triggers_enabled)
      setGateNotice(result.runtime_synced ? null : 'syncFailed')
    } catch {
      if (scope !== scopeRef.current) return
      // A lost response is not proof of a rollback. Read the stored value again.
      setGateEnabled(null)
      setGateNotice('saveFailed')
    } finally {
      scope.writing = false
      if (scope === scopeRef.current) setGateSaving(false)
      if (scopeRef.current?.aiId === activeAiInstanceId) void refreshAll()
    }
  }, [activeAiInstanceId, gateEnabled, refreshAll])
  const saveTriggersToPipeline = useCallback(
    async (nextTriggers: Trigger[]) => {
      const scope = scopeRef.current
      if (!activeAiInstanceId || scope?.aiId !== activeAiInstanceId) return

      setSaving(true)
      setError(null)
      setSuccess(null)

      try {
        const persistedTriggers = reuseStableTriggerDefinitions(
          normalizedTriggersRef.current,
          nextTriggers.map((trigger) => toPersistedTriggerDefinition(trigger))
        )
        const synchronized = await apiClient.replaceTriggerDefinitions(activeAiInstanceId, persistedTriggers)
        if (scope !== scopeRef.current) return
        const stableSynchronized = reuseStableTriggerDefinitions(persistedTriggers, synchronized)

        setEffectiveTriggers(stableSynchronized)
        if (!isPinnedCanvasScope && activeAI) {
          const currentPipeline = asRecord(activeAI.cognitive_pipeline) || {}
          setCurrentAI({
            ...activeAI,
            cognitive_pipeline: {
              ...currentPipeline,
              triggers: stableSynchronized,
            },
          } as unknown as AIInstance)
        }

        setSuccess(t('triggerPanel.messages.saved'))
        setTimeout(() => setSuccess(null), 2200)

        await loadTriggerStatuses(activeAiInstanceId, stableSynchronized)
        try {
          const schedulerRes = await apiClient.getSchedulerStatus()
          if (scope === scopeRef.current) setSchedulerStatus(schedulerRes)
        } catch {
          // Ignore runtime status refresh failure.
        }
      } catch (err) {
        if (scope !== scopeRef.current) return
        console.error('Failed to save triggers:', err)
        const apiError = err as { response?: { data?: { detail?: string } }; message?: string }
        setError(apiError.response?.data?.detail || apiError.message || t('triggerPanel.messages.saveFailed'))
      } finally {
        if (scope === scopeRef.current) setSaving(false)
      }
    },
    [
      activeAI,
      activeAiInstanceId,
      isPinnedCanvasScope,
      loadTriggerStatuses,
      setCurrentAI,
      setEffectiveTriggers,
      t,
    ]
  )

  const handleFireTrigger = useCallback(
    async (trigger: Trigger) => {
      if (!activeAiInstanceId || !activeAI || !executionEnabled || scopeRef.current?.writing) return
      const normalizedTrigger = toPersistedTriggerDefinition(trigger)
      const enabledState =
        triggerStatusesRef.current[normalizedTrigger.trigger_id]?.enabled ?? normalizedTrigger.enabled !== false
      if (!enabledState) {
        setError(t('triggerPanel.messages.disabledTriggerCannotRun'))
        return
      }

      const requestPayload = buildFireRequest(normalizedTrigger)
      setFiringTrigger(normalizedTrigger.trigger_id)
      setError(null)

      try {
        const result = await apiClient.fireTrigger(activeAiInstanceId, normalizedTrigger.trigger_id, requestPayload)
        const requestedSessionId =
          typeof requestPayload.session_id === 'string' && requestPayload.session_id.trim()
            ? requestPayload.session_id.trim()
            : null
        const resolvedSessionId =
          typeof result.session_id === 'string' && result.session_id.trim()
            ? result.session_id.trim()
            : requestedSessionId
        const subscriptionCoordinates = resolveManualFireSubscriptionCoordinates(result)
        if (subscriptionCoordinates) {
          const fallbackSessionKey = `trigger:${activeAiInstanceId}:${normalizedTrigger.trigger_id}`
          const profileImageUrl =
            typeof activeAI.profile_image_url === 'string' ? activeAI.profile_image_url : null
          subscribeChatSession({
            sessionKey: resolvedSessionId || fallbackSessionKey,
            sessionId: resolvedSessionId || null,
            sessionName:
              (typeof result.session_name === 'string' && result.session_name.trim()) ||
              (typeof result.name === 'string' && result.name.trim()) ||
              null,
            aiInstanceId: activeAiInstanceId,
            aiName: activeAI.name,
            profileImageUrl,
            source: 'trigger',
            triggerId: normalizedTrigger.trigger_id,
            executionId: subscriptionCoordinates.executionId,
            eventsUrl: subscriptionCoordinates.eventsUrl,
            statusUrl: subscriptionCoordinates.statusUrl,
            status: subscriptionCoordinates.subscriptionStatus,
            executionStatus: subscriptionCoordinates.executionStatus,
            deliveryStatus: subscriptionCoordinates.deliveryStatus,
            notify: false,
          })
        }
        setSuccess(result.message || t('triggerPanel.messages.fireRequested'))
        setTimeout(() => setSuccess(null), 2200)
        await loadTriggerStatuses(activeAiInstanceId, normalizedTriggersRef.current)
      } catch (err) {
        console.error('Failed to fire trigger:', err)
        const apiError = err as { response?: { data?: { detail?: string } }; message?: string }
        setError(apiError.response?.data?.detail || apiError.message || t('triggerPanel.messages.fireFailed'))
      } finally {
        setFiringTrigger(null)
      }
    },
    [activeAI, activeAiInstanceId, executionEnabled, loadTriggerStatuses, subscribeChatSession, t]
  )

  const handleToggleTriggerEnabled = useCallback(
    async (triggerId: string, enabled: boolean) => {
      const currentTriggers = normalizedTriggersRef.current
      const nextTriggers = currentTriggers.map((trigger) =>
        trigger.trigger_id === triggerId ? applyTriggerEnableTransition(trigger, enabled) : trigger
      )
      const stableNextTriggers = reuseStableTriggerDefinitions(currentTriggers, nextTriggers)
      setEffectiveTriggers(stableNextTriggers)
      setEditingTrigger((prev) =>
        prev && prev.trigger.trigger_id === triggerId
          ? { ...prev, trigger: applyTriggerEnableTransition(prev.trigger, enabled) }
          : prev
      )
      await saveTriggersToPipeline(stableNextTriggers)
    },
    [saveTriggersToPipeline, setEffectiveTriggers]
  )

  const handleReloadTriggers = useCallback(async () => {
    const scope = scopeRef.current
    if (!activeAiInstanceId || scope?.aiId !== activeAiInstanceId || scope.writing) return

    setLoading(true)
    setError(null)

    try {
      const result = await apiClient.reloadTriggers(activeAiInstanceId)
      if (scope !== scopeRef.current || result.ai_instance_id !== activeAiInstanceId) return
      setGateNotice(result.runtime_synced ? null : 'syncFailed')
      await refreshAll()
      if (scope !== scopeRef.current || !result.runtime_synced) return
      setSuccess(t('triggerPanel.messages.reloadSuccess'))
      setTimeout(() => setSuccess(null), 2200)
    } catch (err) {
      if (scope !== scopeRef.current) return
      console.error('Failed to reload triggers:', err)
      const apiError = err as { response?: { data?: { detail?: string } }; message?: string }
      setError(apiError.response?.data?.detail || apiError.message || t('triggerPanel.messages.reloadFailed'))
    } finally {
      if (scope === scopeRef.current) setLoading(false)
    }
  }, [activeAiInstanceId, refreshAll, t])

  const handleAddTrigger = useCallback(() => {
    const draftTrigger = buildDraftTriggerDefinition({
      triggerId: `trigger_${Date.now()}`,
      type: 'api',
      enabled: true,
      startNodeId: effectiveNodes[0]?.id || null,
      currentSessionId: sessionId,
    })
    setEditingTrigger({ trigger: draftTrigger, focus: 'settings' })
  }, [effectiveNodes, sessionId])

  const handleSaveTrigger = useCallback(
    async (trigger: Trigger) => {
      const currentTriggers = normalizedTriggersRef.current
      const normalized = toPersistedTriggerDefinition(trigger)
      const existingIndex = currentTriggers.findIndex((item) => item.trigger_id === normalized.trigger_id)

      let nextTriggers: Trigger[]
      if (existingIndex >= 0) {
        nextTriggers = currentTriggers.map((item) =>
          item.trigger_id === normalized.trigger_id ? normalized : item
        )
      } else {
        nextTriggers = [...currentTriggers, normalized]
      }

      const stableNextTriggers = reuseStableTriggerDefinitions(currentTriggers, nextTriggers)
      setEffectiveTriggers(stableNextTriggers)
      setEditingTrigger(null)
      await saveTriggersToPipeline(stableNextTriggers)
    },
    [saveTriggersToPipeline, setEffectiveTriggers]
  )

  const handleDeleteTrigger = useCallback(
    async (triggerId: string) => {
      const confirmed = await confirmDelete({
        title: t('triggerPanel.confirm.deleteTitle'),
        message: t('triggerPanel.confirm.deleteMessage'),
        variant: 'danger',
        confirmText: t('common.delete'),
        cancelText: t('common.cancel'),
      })

      if (!confirmed) return

      const currentTriggers = normalizedTriggersRef.current
      const nextTriggers = currentTriggers.filter((trigger) => trigger.trigger_id !== triggerId)
      setEffectiveTriggers(nextTriggers)
      await saveTriggersToPipeline(nextTriggers)
    },
    [confirmDelete, saveTriggersToPipeline, setEffectiveTriggers, t]
  )

  const handleToggleTrigger = useCallback((triggerId: string) => {
    setExpandedTrigger((current) => (current === triggerId ? null : triggerId))
  }, [])

  const handleEditTrigger = useCallback((trigger: Trigger, focus: TriggerEditorFocus = 'settings') => {
    setEditingTrigger({ trigger, focus })
  }, [])


  const handleCalendarTriggerOpen = useCallback((trigger: Trigger) => {
    const triggerId = normalizeText(trigger.trigger_id)
    if (!triggerId) return
    setPanelView('list')
    setExpandedTrigger(triggerId)
    setFocusHighlightedTriggerId(triggerId)
    window.setTimeout(() => {
      triggerCardRefs.current[triggerId]?.scrollIntoView({ block: 'center', behavior: 'smooth' })
    }, 0)
    if (triggerFocusTimerRef.current) clearTimeout(triggerFocusTimerRef.current)
    triggerFocusTimerRef.current = setTimeout(() => {
      setFocusHighlightedTriggerId((current) => (current === triggerId ? null : current))
      triggerFocusTimerRef.current = null
    }, 2400)
  }, [])

  const handleCalendarMonthChange = useCallback((value: string) => {
    const nextMonth = fromMonthInputValue(value)
    if (!nextMonth) return
    setCalendarMonth(nextMonth)
    setSelectedCalendarDateKey(toLocalDateKey(nextMonth))
  }, [])

  const handleCalendarMonthStep = useCallback((delta: number) => {
    setCalendarMonth((current) => {
      const nextMonth = shiftCalendarMonth(current, delta)
      setSelectedCalendarDateKey(toLocalDateKey(nextMonth))
      return nextMonth
    })
  }, [])

  const handleCalendarToday = useCallback(() => {
    const today = new Date()
    setCalendarMonth(new Date(today.getFullYear(), today.getMonth(), 1))
    setSelectedCalendarDateKey(toLocalDateKey(today))
  }, [])

  const handleTriggerRootRef = useCallback((triggerId: string, element: HTMLDivElement | null) => {
    if (element) {
      triggerCardRefs.current[triggerId] = element
      return
    }
    delete triggerCardRefs.current[triggerId]
  }, [])

  if (!activeAI) {
    return (
      <div className="trigger-panel-root trigger-panel-shell">
        <div className="trigger-panel-header">
          <div className="trigger-panel-header-copy">
            <div className="trigger-panel-title-row">
              <div className="trigger-panel-title-pill">
                <Zap size={15} className="text-ide-accent" />
                <span>{t('triggerPanel.title')}</span>
              </div>
            </div>
            <p className="trigger-panel-subtitle">Create schedules, event listeners, and webhooks for the selected AI.</p>
          </div>
          <div className="trigger-panel-toolbar">
            <button onClick={onClose} className="btn-icon-sm" aria-label={t('triggerPanel.actions.closePanel')}>
              <X size={14} />
            </button>
          </div>
        </div>
        <div className="trigger-panel-empty flex-1">
          <div className="text-center">
            <AlertCircle size={34} className="text-ide-muted mx-auto mb-3" />
            <p className="text-sm text-ide-muted">{t('triggerPanel.messages.selectAiFirst')}</p>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="trigger-panel-root trigger-panel-shell">
      <div className="trigger-panel-header">
        <div className="trigger-panel-header-copy">
          <div className="trigger-panel-title-row">
            <div className="trigger-panel-title-pill">
              <Zap size={15} className="text-ide-accent" />
              <span>{t('triggerPanel.title')}</span>
            </div>
            <span className="trigger-panel-context-badge" title={activeAI.name}>
              <span className="trigger-panel-context-name">{activeAI.name}</span>
              <span className="trigger-panel-context-count">{normalizedTriggers.length}</span>
            </span>
          </div>
        </div>
        <div className="trigger-panel-toolbar">
          <button
            onClick={handleAddTrigger}
            disabled={saving}
            className="trigger-panel-add-btn"
            title={t('triggerPanel.actions.addTrigger')}
            aria-label={t('triggerPanel.actions.addTrigger')}
          >
            <Plus size={14} />
            <span className="trigger-panel-add-label">{t('triggerPanel.actions.addTrigger')}</span>
          </button>
          <button
            onClick={handleReloadTriggers}
            disabled={loading || saving || gateSaving}
            className="btn-icon-sm"
            title={t('triggerPanel.actions.reload')}
            aria-label={t('triggerPanel.actions.reload')}
          >
            <RefreshCw size={14} className={loading ? 'loading-spinner' : ''} />
          </button>
          <button onClick={onClose} className="btn-icon-sm" aria-label={t('triggerPanel.actions.closePanel')}>
            <X size={14} />
          </button>
        </div>
      </div>

      <div className="trigger-panel-overview">
        <div className="trigger-gate" data-paused={gateEnabled === false}>
          <div className="trigger-gate-copy">
            <div className="trigger-gate-title">
              <span className="trigger-gate-ai" title={activeAI.name}>{activeAI.name}</span>
              {t('triggerPanel.gate.label')}
            </div>
            {gateEnabled !== null && (
              <p>{t(gateEnabled ? 'triggerPanel.gate.enabledHint' : 'triggerPanel.gate.pausedHint')}</p>
            )}
          </div>
          <span className="trigger-gate-state" role="status">
            {gateSaving ? t('triggerPanel.gate.saving') : gateEnabled === null
              ? t(loading ? 'triggerPanel.gate.loading' : 'triggerPanel.gate.unknown')
              : t(gateEnabled ? 'triggerPanel.gate.enabled' : 'triggerPanel.gate.paused')}
          </span>
          {gateEnabled !== null && (
            <SettingsSwitch
              checked={gateEnabled}
              disabled={gateSaving || saving}
              onChange={handleGateChange}
              ariaLabel={t('triggerPanel.gate.ariaLabel', { name: activeAI.name })}
            />
          )}
        </div>
        {gateNotice && (
          <div className="trigger-gate-notice" role="alert">
            <span>{t(gateNotice === 'syncFailed' ? 'triggerPanel.gate.syncFailed' : 'triggerPanel.gate.saveFailed')}</span>
            <button type="button" disabled={loading || gateSaving || saving}
              onClick={gateNotice === 'syncFailed' ? handleReloadTriggers : () => {
                setGateNotice(null)
                void refreshAll()
              }}>
              {t('triggerPanel.gate.retry')}
            </button>
          </div>
        )}

        <div className="trigger-overview-grid">
        <OverviewCard
          icon={ListTree}
          label={t('triggerPanel.overview.registeredTriggers')}
          value={`${normalizedTriggers.length}`}
          tone="default"
        />
        <OverviewCard
          icon={Repeat}
          label={t('triggerPanel.overview.scheduleJobs')}
          value={`${schedulerStatus?.job_count ?? 0}`}
          tone="default"
        />
        <OverviewCard
          icon={Shield}
          label={t('triggerPanel.overview.schedulerStatus')}
          value={
            schedulerStatus?.scheduler_available
              ? t('triggerPanel.overview.schedulerStatusActive')
              : t('triggerPanel.overview.schedulerStatusInactive')
          }
          tone={schedulerStatus?.scheduler_available ? 'success' : 'warning'}
        />
        <OverviewCard
          icon={Database}
          label={t('triggerPanel.overview.sessions')}
          value={`${sessions.length}`}
          tone="default"
        />
        </div>
      </div>

      {normalizedTriggers.length > 0 && (
        <div className="trigger-view-switch-row">
          <div className="trigger-view-switch" role="group" aria-label={t('triggerPanel.view.ariaLabel')}>
            <button
              type="button"
              className={`trigger-view-switch-btn ${panelView === 'list' ? 'is-active' : ''}`}
              onClick={() => setPanelView('list')}
              aria-pressed={panelView === 'list'}
            >
              <List size={14} />
              <span>{t('triggerPanel.view.list')}</span>
            </button>
            <button
              type="button"
              className={`trigger-view-switch-btn ${panelView === 'calendar' ? 'is-active' : ''}`}
              onClick={() => setPanelView('calendar')}
              aria-pressed={panelView === 'calendar'}
            >
              <CalendarDays size={14} />
              <span>{t('triggerPanel.view.calendar')}</span>
            </button>
          </div>
        </div>
      )}

      {(saving || success || error) && (
        <div className="trigger-panel-status-stack">
          {saving && (
            <div className="info-box text-xs flex items-center gap-2">
              <Loader2 size={12} className="loading-spinner" />
              {t('triggerPanel.messages.saving')}
            </div>
          )}
          {success && (
            <div className="success-box text-xs flex items-center gap-2">
              <CheckCircle size={12} />
              {success}
            </div>
          )}
          {error && <div className="error-box text-xs">{error}</div>}
        </div>
      )}

      <div className="trigger-list trigger-list-scroll flex-1 overflow-y-auto scrollbar-thin p-3">
        {loading && normalizedTriggers.length === 0 ? (
          <div className="flex items-center justify-center py-8">
            <Loader2 className="loading-spinner text-ide-muted" size={24} />
          </div>
        ) : normalizedTriggers.length === 0 ? (
          <div className="trigger-empty-state">
            <div className="trigger-empty-icon">
              <Zap />
            </div>
            <p className="trigger-empty-title">{t('triggerPanel.empty.title')}</p>
            <p className="trigger-empty-desc">{t('triggerPanel.empty.description')}</p>
            <button onClick={handleAddTrigger} className="btn-primary text-sm">
              <Plus size={14} />
              {t('triggerPanel.actions.addTrigger')}
            </button>
          </div>
        ) : panelView === 'calendar' ? (
          <TriggerCalendarView
            month={calendarMonth}
            selectedDateKey={selectedCalendarDateKey}
            projection={calendarProjection}
            executionEnabled={executionEnabled === true}
            triggerStatuses={triggerStatuses}
            onMonthChange={handleCalendarMonthChange}
            onMonthStep={handleCalendarMonthStep}
            onToday={handleCalendarToday}
            onSelectDate={setSelectedCalendarDateKey}
            onOpenTrigger={handleCalendarTriggerOpen}

            resolveScheduleSummary={resolveCalendarScheduleSummary}
          />
        ) : (
          <>
            {listenerTriggers.length > 0 && (
              <section className="trigger-shelf-section">
                <div className="trigger-section-label">
                  {t(executionEnabled ? 'triggerPanel.timeline.listeners' : 'triggerPanel.gate.listeners')}
                  <span className="trigger-section-count">{listenerTriggers.length}</span>
                </div>
                <div className="trigger-shelf">
                  {listenerTriggers.map((trigger) => (
                    <MemoizedTriggerItem
                      key={trigger.trigger_id}
                      trigger={trigger}
                      aiInstanceId={activeAI.ai_instance_id}
                      expanded={expandedTrigger === trigger.trigger_id}
                      status={triggerStatuses[trigger.trigger_id]}
                      onToggle={handleToggleTrigger}
                      onToggleEnabled={handleToggleTriggerEnabled}
                      onFire={handleFireTrigger}
                      onEdit={handleEditTrigger}
                      onDelete={handleDeleteTrigger}
                      firing={firingTrigger === trigger.trigger_id}
                      interactionDisabled={saving || gateSaving}
                      executionEnabled={executionEnabled}
                      icon={getTriggerIcon(trigger.type)}
                      focusHighlighted={focusHighlightedTriggerId === trigger.trigger_id}
                      rootRef={handleTriggerRootRef}
                      variant="listener"
                    />
                  ))}
                </div>
              </section>
            )}
            {timelineEntries.length > 0 && (
              <section className="trigger-timeline-section">
                <div className="trigger-section-label">
                  {t(executionEnabled ? 'triggerPanel.timeline.scheduled' : 'triggerPanel.gate.schedules')}
                  <span className="trigger-section-count">{timelineEntries.length}</span>
                </div>
                <div className="trigger-timeline">
                  {timelineEntries.map(({ trigger, nextRun }, index) => {
                    const eta = formatTriggerEta(nextRun, t)
                    return (
                      <Fragment key={trigger.trigger_id}>
                        <div className={`trigger-tick ${index === 0 && nextRun ? 'is-now' : ''}`}>
                          <div className="trigger-tick-time">
                            {nextRun
                              ? formatTimelineTickTime(nextRun, locale)
                              : executionEnabled ? t('triggerPanel.timeline.etaUnknown') : '—'}
                          </div>
                          <div className="trigger-tick-day">
                            {nextRun ? formatTimelineTickDay(nextRun, t, locale) : '—'}
                          </div>
                        </div>
                        <MemoizedTriggerItem
                          trigger={trigger}
                          aiInstanceId={activeAI.ai_instance_id}
                          expanded={expandedTrigger === trigger.trigger_id}
                          status={triggerStatuses[trigger.trigger_id]}
                          onToggle={handleToggleTrigger}
                          onToggleEnabled={handleToggleTriggerEnabled}
                          onFire={handleFireTrigger}
                          onEdit={handleEditTrigger}
                          onDelete={handleDeleteTrigger}
                          firing={firingTrigger === trigger.trigger_id}
                          interactionDisabled={saving || gateSaving}
                          executionEnabled={executionEnabled}
                          icon={getTriggerIcon(trigger.type)}
                          focusHighlighted={focusHighlightedTriggerId === trigger.trigger_id}
                          rootRef={handleTriggerRootRef}
                          variant="timeline"
                          etaLabel={eta ? eta.label : null}
                          etaImminent={eta ? eta.imminent : false}
                        />
                      </Fragment>
                    )
                  })}
                </div>
              </section>
            )}
          </>
        )}
      </div>

      {editingTrigger && (
        <TriggerEditor
          key={`${editingTrigger.trigger.trigger_id}:${editingTrigger.focus}`}
          trigger={editingTrigger.trigger}
          initialFocus={editingTrigger.focus}
          canRun={executionEnabled === true}
          aiInstanceId={activeAI.ai_instance_id}
          eventBusTopics={eventBusTopics}
          nodes={effectiveNodes}
          sessions={sessions}
          onSave={handleSaveTrigger}
          onClose={() => setEditingTrigger(null)}
        />
      )}

      <ConfirmModal {...confirmModalProps} />
    </div>
  )
}

function TriggerItem({
  trigger,
  aiInstanceId,
  expanded,
  status,
  onToggle,
  onToggleEnabled,
  onFire,
  onEdit,
  onDelete,
  firing,
  interactionDisabled,
  icon: Icon,
  executionEnabled,
  focusHighlighted = false,
  rootRef,
  variant,
  etaLabel = null,
  etaImminent = false,
}: TriggerItemProps) {
  const { t, locale } = useTranslation()
  const normalized = toPersistedTriggerDefinition(trigger)
  const iconClass = triggerTypeClassName(normalized.type)
  const enabledState = status?.enabled ?? normalized.enabled !== false
  const canRun = enabledState && executionEnabled === true
  const registrationState = canRun && Boolean(status?.is_registered)
  const invocationState = resolveTriggerInvocationLimitState(normalized, status)
  const statusToneClass = !canRun ? 'is-offline' : registrationState ? 'is-online' : 'is-standby'
  const registrationLabel = executionEnabled === null
    ? t('triggerPanel.gate.unknown')
    : !executionEnabled ? t('triggerPanel.gate.paused')
      : t(registrationState ? 'triggerPanel.item.registered' : 'triggerPanel.item.notRegistered')
  const statusLabel = enabledState ? registrationLabel : t('triggerPanel.item.disabled')
  const fireLabel = !enabledState ? t('triggerPanel.actions.runDisabledTrigger')
    : executionEnabled === false ? t('triggerPanel.gate.blocked') : t('triggerPanel.actions.runTrigger')
  const scheduleSummary = buildTriggerScheduleSummary(normalized, status, t, locale)
  const payloadPresentation = buildTriggerPayloadPresentation(normalized.config.input_payload)
  const contentSummary = payloadPresentation.summary || (
    payloadPresentation.state === 'invalid'
      ? t('triggerPanel.item.content.invalid')
      : payloadPresentation.state === 'raw-only'
        ? t('triggerPanel.item.content.rawOnly')
        : t('triggerPanel.item.content.empty')
  )

  const handleCopyWebhookPath = () => {
    const url = buildWebhookUrl(aiInstanceId, normalized.trigger_id)
    if (!url) return
    navigator.clipboard.writeText(url)
  }

  return (
    <div
      ref={(element) => rootRef?.(normalized.trigger_id, element)}
      className={`trigger-card ${variant === 'listener' ? 'trigger-card--listener' : ''} ${variant === 'timeline' ? 'trigger-card--timeline' : ''} ${expanded ? 'is-expanded' : ''} ${focusHighlighted ? 'is-focus-highlighted' : ''}`}
    >
      <div className="trigger-card-header group" onClick={() => onToggle(normalized.trigger_id)}>
        <button className="text-ide-muted flex-shrink-0" aria-label={t('triggerPanel.item.expand')}>
          {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        </button>
        <Icon size={16} className={iconClass} />
        <div className="trigger-card-copy">
          <div className="trigger-card-topline">
            <div className="trigger-card-title">{normalized.trigger_id}</div>
            <span className={`trigger-status-dot ${statusToneClass}`} title={statusLabel}>
              <span className="sr-only">{statusLabel}</span>
            </span>
            <span className="trigger-role-badge">{getTriggerRoleLabel(normalized, t)}</span>
          </div>
          <div className="trigger-card-purpose">{contentSummary}</div>
          <div className="trigger-card-meta">
            <span className="trigger-type-badge">{getTriggerTypeLabel(normalized.type, t)}</span>
            <span className={`trigger-registration-badge ${enabledState ? 'is-online' : 'is-offline'}`}>
              {enabledState ? t('triggerPanel.item.enabled') : t('triggerPanel.item.disabled')}
            </span>
            {enabledState && (
              <span className={`trigger-registration-badge ${registrationState ? 'is-online' : 'is-offline'}`}>
                {registrationLabel}
              </span>
            )}
            {invocationState.limited && (
              <span className={`trigger-registration-badge ${invocationState.exhausted ? 'is-offline' : 'is-online'}`}>
                {invocationState.exhausted
                  ? t('triggerPanel.item.invocationExhausted' as TranslationKey)
                  : t('triggerPanel.item.invocationRemainingBadge' as TranslationKey, {
                      remaining: invocationState.remainingInvocations ?? 0,
                      max: invocationState.maxInvocations ?? 0,
                    })}
              </span>
            )}
          </div>
        </div>

        {etaLabel && (
          <span className={`trigger-eta ${etaImminent ? 'is-imminent' : ''}`}>{etaLabel}</span>
        )}
        <div className="trigger-card-actions">
          <label
            className={`settings-toggle trigger-toggle-compact ${interactionDisabled ? 'opacity-60' : ''}`}
            onClick={(event) => event.stopPropagation()}
            title={
              enabledState ? t('triggerPanel.actions.disableTrigger') : t('triggerPanel.actions.enableTrigger')
            }
          >
            <input
              type="checkbox"
              checked={enabledState}
              disabled={interactionDisabled}
              onClick={(event: MouseEvent<HTMLInputElement>) => event.stopPropagation()}
              onChange={(event: ChangeEvent<HTMLInputElement>) => {
                event.stopPropagation()
                onToggleEnabled(normalized.trigger_id, event.target.checked)
              }}
              aria-label={
                enabledState ? t('triggerPanel.actions.disableTrigger') : t('triggerPanel.actions.enableTrigger')
              }
            />
            <span className="settings-toggle-knob" />
          </label>
          <button
            onClick={(event: MouseEvent<HTMLButtonElement>) => {
              event.stopPropagation()
              onFire(normalized)
            }}
            disabled={firing || interactionDisabled || !canRun}
            className="trigger-fire-btn"
            title={fireLabel}
            aria-label={fireLabel}
          >
            {firing ? <Loader2 size={14} className="loading-spinner" /> : <Play size={14} />}
          </button>
          <button
            onClick={(event: MouseEvent<HTMLButtonElement>) => {
              event.stopPropagation()
              onDelete(normalized.trigger_id)
            }}
            className="btn-icon-sm trigger-delete-btn hover-danger"
            title={t('triggerPanel.actions.deleteTrigger')}
            aria-label={t('triggerPanel.actions.deleteTrigger')}
          >
            <Trash2 size={14} />
          </button>
        </div>
      </div>

      {expanded && (
        <div className="trigger-card-detail">
          <TriggerPayloadContent presentation={payloadPresentation} />

          <section className="trigger-settings-section">
            <div className="trigger-settings-title">{t('triggerPanel.item.settings.title')}</div>
            {scheduleSummary && <ScheduleReadout summary={scheduleSummary} showNextRun={canRun} />}

            <div className="trigger-detail-grid">
              <DetailItem
                label={t('triggerPanel.item.details.status')}
                value={enabledState ? t('triggerPanel.item.enabled') : t('triggerPanel.item.disabled')}
              />
              {enabledState && (
                <DetailItem
                  label={t('triggerPanel.item.details.registration')}
                  value={registrationLabel}
                />
              )}
              <DetailItem
                label={t('triggerPanel.item.details.startNode')}
                value={normalized.config.start_node_id || t('triggerPanel.item.details.entryNode')}
              />
              <DetailItem
                label={t('triggerPanel.item.details.session')}
                value={summarizeSessionBinding(normalized, t)}
              />
              {invocationState.limited && (
                <DetailItem
                  label={t('triggerPanel.item.details.invocationBudget' as TranslationKey)}
                  value={invocationState.exhausted
                    ? t('triggerPanel.item.invocationExhaustedDetail' as TranslationKey, {
                        remaining: invocationState.remainingInvocations ?? 0,
                        max: invocationState.maxInvocations ?? 0,
                      })
                    : t('triggerPanel.item.invocationRemainingDetail' as TranslationKey, {
                        remaining: invocationState.remainingInvocations ?? 0,
                        max: invocationState.maxInvocations ?? 0,
                      })}
                />
              )}
              {normalized.type === 'event_bus' && (
                <DetailItem
                  label={t('triggerPanel.item.details.topic')}
                  value={normalized.config.topic || t('triggerPanel.common.notSet')}
                />
              )}
              {normalized.type === 'webhook' && (
                <DetailItem
                  label={t('triggerPanel.item.details.webhook')}
                  value={buildWebhookPath(aiInstanceId, normalized.trigger_id) || t('triggerPanel.common.notSet')}
                  copyable
                  onCopy={handleCopyWebhookPath}
                />
              )}
            </div>
          </section>

          <TriggerRawPayloadDisclosure presentation={payloadPresentation} />

          <div className="trigger-card-detail-footer">
            <button
              onClick={() => onEdit(normalized, 'content')}
              className="btn-primary text-xs trigger-card-content-edit-btn"
            >
              {t('triggerPanel.item.editContent')}
            </button>
            <button
              onClick={() => onEdit(normalized, 'settings')}
              className="btn-secondary text-xs trigger-card-edit-btn"
            >
              {t('triggerPanel.item.openSettings')}
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

const MemoizedTriggerItem = memo(TriggerItem, (previous, next) => (
  previous.aiInstanceId === next.aiInstanceId &&
  previous.expanded === next.expanded &&
  previous.firing === next.firing &&
  previous.interactionDisabled === next.interactionDisabled &&
  previous.executionEnabled === next.executionEnabled &&
  previous.icon === next.icon &&
  previous.focusHighlighted === next.focusHighlighted &&
  previous.variant === next.variant &&
  previous.etaLabel === next.etaLabel &&
  previous.etaImminent === next.etaImminent &&
  previous.onToggle === next.onToggle &&
  previous.onToggleEnabled === next.onToggleEnabled &&
  previous.onFire === next.onFire &&
  previous.onEdit === next.onEdit &&
  previous.onDelete === next.onDelete &&
  previous.rootRef === next.rootRef &&
  areTriggerDefinitionsRenderEqual(previous.trigger, next.trigger) &&
  areTriggerStatusesRenderEqual(previous.status, next.status)
))

function ScheduleReadout({ summary, showNextRun }: { summary: TriggerScheduleSummary; showNextRun: boolean }) {
  const { t } = useTranslation()

  return (
    <div className="trigger-schedule-readout">
      <div className="trigger-schedule-icon" aria-hidden="true">
        <Clock size={15} />
      </div>
      <div className="trigger-schedule-copy">
        <div className="trigger-schedule-eyebrow">{t('triggerPanel.item.details.schedule')}</div>
        <div className="trigger-schedule-primary">{summary.primary}</div>
        {showNextRun && summary.nextRun && (
          <div className="trigger-schedule-next">
            {t('triggerPanel.item.scheduleNextRun', { value: summary.nextRun })}
          </div>
        )}
        {summary.secondary && <div className="trigger-schedule-secondary">{summary.secondary}</div>}
      </div>
    </div>
  )
}

function DetailItem({
  label,
  value,
  copyable = false,
  onCopy,
}: {
  label: string
  value: string
  copyable?: boolean
  onCopy?: () => void
}) {
  const { t } = useTranslation()
  const handleCopy = () => {
    if (onCopy) {
      onCopy()
      return
    }
    navigator.clipboard.writeText(value)
  }

  return (
    <div className="trigger-detail-item">
      <div className="trigger-detail-label">{label}</div>
      <div className="trigger-detail-value-wrap">
        <div className="trigger-detail-value">{value}</div>
        {copyable && (
          <button
            onClick={handleCopy}
            className="btn-icon !p-0.5 flex-shrink-0"
            title={t('triggerPanel.actions.copyValue')}
            aria-label={t('triggerPanel.actions.copyValue')}
          >
            <Copy size={10} />
          </button>
        )}
      </div>
    </div>
  )
}

function OverviewCard({
  icon: Icon,
  label,
  value,
  tone,
}: {
  icon: ElementType
  label: string
  value: string
  tone: 'default' | 'success' | 'warning'
}) {
  return (
    <div className={`trigger-overview-card tone-${tone}`}>
      <div className="trigger-overview-icon">
        <Icon size={14} />
      </div>
      <div className="trigger-overview-content">
        <div className="trigger-overview-label">{label}</div>
        <div className="trigger-overview-value">{value}</div>
      </div>
    </div>
  )
}

function readTemplateRecord(payload: Record<string, unknown>, key: string): Record<string, unknown> {
  const raw = payload[key]
  return raw && typeof raw === 'object' && !Array.isArray(raw) ? { ...(raw as Record<string, unknown>) } : {}
}

function buildTriggerDefinitionFromTemplate(template: TemplateCatalogEntry, currentForm: TriggerFormState): Trigger {
  const payload = template.payload || {}
  const config = readTemplateRecord(payload, 'config')
  const inputPayload = readTemplateRecord(payload, 'input_payload')
  if (Object.keys(inputPayload).length > 0) {
    config.input_payload = inputPayload
  }

  const triggerType = typeof payload.trigger_type === 'string'
    ? payload.trigger_type
    : typeof payload.type === 'string'
      ? payload.type
      : currentForm.type

  const maxInvocations = typeof payload.max_invocations === 'number' || typeof payload.max_invocations === 'string'
    ? payload.max_invocations
    : null

  return normalizeTrigger({
    trigger_id: currentForm.trigger_id.trim() || template.slug || 'template-trigger',
    type: triggerType as TriggerType,
    enabled: currentForm.enabled,
    max_invocations: maxInvocations,
    config,
  } as Trigger)
}

function TriggerEditor({
  canRun,
  trigger,
  initialFocus = 'settings',
  aiInstanceId,
  eventBusTopics,
  sessions,
  nodes,
  onSave,
  onClose,
}: TriggerEditorProps) {
  const { t } = useTranslation()
  const [form, setForm] = useState<TriggerFormState>(() => buildTriggerFormState(trigger))
  const [errors, setErrors] = useState<string[]>([])
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [editorMode, setEditorMode] = useState<TriggerEditorMode>('guided')
  const [payloadEditorMode, setPayloadEditorMode] = useState<TriggerPayloadEditorMode>('chat')
  const [payloadComposer, setPayloadComposer] = useState<TriggerPayloadComposerState>(() =>
    parsePayloadComposerState(buildTriggerFormState(trigger).input_payload_text)
  )
  const [payloadAttachmentError, setPayloadAttachmentError] = useState<string | null>(null)
  const [rawDefinitionText, setRawDefinitionText] = useState<string>(() =>
    JSON.stringify(toPersistedTriggerDefinition(trigger), null, 2)
  )
  const [payloadMessageExpanded, setPayloadMessageExpanded] = useState(initialFocus === 'content')
  const [payloadJsonExpanded, setPayloadJsonExpanded] = useState(false)
  const [rawDefinitionExpanded, setRawDefinitionExpanded] = useState(false)
  const [rawParseError, setRawParseError] = useState<string | null>(null)
  const [eventTestLoading, setEventTestLoading] = useState(false)
  const [eventTestStatus, setEventTestStatus] = useState<'idle' | 'success' | 'error'>('idle')
  const [eventTestMessage, setEventTestMessage] = useState<string | null>(null)
  const [webhookTestLoading, setWebhookTestLoading] = useState(false)
  const [webhookTestStatus, setWebhookTestStatus] = useState<'idle' | 'success' | 'error'>('idle')
  const [webhookTestMessage, setWebhookTestMessage] = useState<string | null>(null)
  const [webhookEndpoint, setWebhookEndpoint] = useState<string>(() => buildWebhookUrl(aiInstanceId, trigger.trigger_id))
  const [webhookInfoLoading, setWebhookInfoLoading] = useState(false)
  const attachmentInputRef = useRef<HTMLInputElement>(null)
  const [cronBuilder, setCronBuilder] = useState<CronBuilderModel>(() =>
    inferCronBuilderModel(buildTriggerFormState(trigger).cron)
  )
  const [configPresets, setConfigPresets] = useState<ProcessorConfigPreset[]>([])
  const [configPresetsLoading, setConfigPresetsLoading] = useState(false)
  const [triggerTemplates, setTriggerTemplates] = useState<TemplateCatalogEntry[]>([])
  const [triggerTemplatesLoading, setTriggerTemplatesLoading] = useState(false)
  const [triggerTemplateMessage, setTriggerTemplateMessage] = useState<string | null>(null)
  const [applyingTriggerTemplateId, setApplyingTriggerTemplateId] = useState<string | null>(null)

  const isSchedule = form.type === 'schedule'
  const isEventBus = form.type === 'event_bus'
  const isWebhook = form.type === 'webhook'

  const presetOwnerProcessorId = useMemo(
    () => resolvePresetOwnerProcessorId(nodes, form.start_node_id),
    [nodes, form.start_node_id],
  )
  const showConfigPreset = !form.runtime_wake_enabled

  useEffect(() => {
    if (!showConfigPreset || !presetOwnerProcessorId) {
      setConfigPresets([])
      setConfigPresetsLoading(false)
      return
    }
    let cancelled = false
    setConfigPresetsLoading(true)
    apiClient
      .listProcessorConfigPresets(presetOwnerProcessorId)
      .then((collection) => {
        if (!cancelled) setConfigPresets(Array.isArray(collection?.presets) ? collection.presets : [])
      })
      .catch(() => {
        if (!cancelled) setConfigPresets([])
      })
      .finally(() => {
        if (!cancelled) setConfigPresetsLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [presetOwnerProcessorId, showConfigPreset])

  useEffect(() => {
    let cancelled = false
    setTriggerTemplatesLoading(true)
    apiClient
      .listTemplateFamily('trigger', { scope: 'all', status: 'active' })
      .then((templates) => {
        if (!cancelled) setTriggerTemplates(templates)
      })
      .catch(() => {
        if (!cancelled) setTriggerTemplates([])
      })
      .finally(() => {
        if (!cancelled) setTriggerTemplatesLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [])

  const validationMessages = useMemo<TriggerValidationMessages>(
    () => ({
      triggerIdRequired: t('triggerPanel.validation.triggerIdRequired'),
      cronRequired: t('triggerPanel.validation.cronRequired'),
      intervalSecondsInvalid: t('triggerPanel.validation.intervalSecondsInvalid'),
      maxInvocationsInvalid: t('triggerPanel.validation.maxInvocationsInvalid'),
      eventBusTopicRequired: t('triggerPanel.validation.eventBusTopicRequired'),
      inputPayloadObjectRequired: t('triggerPanel.validation.inputPayloadObjectRequired'),
      inputPayloadJsonInvalid: t('triggerPanel.validation.inputPayloadJsonInvalid'),
      runtimeWakeTargetRequired: t('triggerPanel.validation.runtimeWakeTargetRequired'),
      namedSessionNameRequired: t('triggerPanel.validation.namedSessionNameRequired' as TranslationKey),
    }),
    [t]
  )

  const validationErrors = useMemo(() => validateTriggerForm(form, validationMessages), [form, validationMessages])
  const payloadExtraCount = useMemo(() => Object.keys(payloadComposer.extra).length, [payloadComposer.extra])
  const payloadJsonParseFailed = useMemo(
    () => payloadEditorMode === 'json' && tryParseJsonObject(form.input_payload_text) === null,
    [payloadEditorMode, form.input_payload_text]
  )

  const roleText = useMemo(
    () =>
      getTriggerRoleLabel(
        {
          trigger_id: form.trigger_id || 'draft',
          type: form.type,
          config: {
            schedule_kind: form.schedule_kind,
          },
        },
        t
      ),
    [form.trigger_id, form.type, form.schedule_kind, t]
  )

  const invocationPreviewText = useMemo(() => {
    const rawMax = form.max_invocations.trim()
    if (!rawMax) {
      return t('triggerPanel.editor.maxInvocationsUnlimited')
    }

    const parsedMax = Number(rawMax)
    if (!Number.isFinite(parsedMax) || parsedMax <= 0) {
      return t('triggerPanel.editor.maxInvocationsPreviewInvalid')
    }

    const max = Math.trunc(parsedMax)
    const rawRemaining = form.remaining_invocations.trim()
    if (!rawRemaining) {
      return t('triggerPanel.editor.maxInvocationsPreviewFirstSave', {
        remaining: max,
        max,
      })
    }

    const parsedRemaining = Number(rawRemaining)
    const remaining = Number.isFinite(parsedRemaining)
      ? Math.max(0, Math.min(Math.trunc(parsedRemaining), max))
      : max
    return t('triggerPanel.editor.maxInvocationsPreviewPreserve', {
      remaining,
      max,
    })
  }, [form.max_invocations, form.remaining_invocations, t])

  const cronModeOptions = useMemo(
    () => [
      { value: 'daily' as CronBuilderMode, label: t('triggerPanel.editor.schedule.modeOptions.daily') },
      { value: 'weekly' as CronBuilderMode, label: t('triggerPanel.editor.schedule.modeOptions.weekly') },
      { value: 'monthly' as CronBuilderMode, label: t('triggerPanel.editor.schedule.modeOptions.monthly') },
      { value: 'yearly' as CronBuilderMode, label: t('triggerPanel.editor.schedule.modeOptions.yearly') },
      { value: 'custom' as CronBuilderMode, label: t('triggerPanel.editor.schedule.modeOptions.custom') },
    ],
    [t]
  )

  const cronPreviewText = useMemo(() => buildCronPreviewText(cronBuilder, t), [cronBuilder, t])
  const cronFieldGuideText = useMemo(() => buildCronFieldGuideText(form.cron, t), [form.cron, t])
  const customCronFieldGuideText = useMemo(
    () => buildCronFieldGuideText(cronBuilder.customCron, t),
    [cronBuilder.customCron, t]
  )
  const scheduleDateValue = useMemo(() => toDateInputValue(cronBuilder), [cronBuilder])

  const selectedTypeOption = useMemo(() => {
    return TRIGGER_TYPE_OPTIONS.find((option) => option.type === form.type) ?? TRIGGER_TYPE_OPTIONS[0]
  }, [form.type])

  const eventBusTopicOptions = useMemo(() => {
    const merged = [...eventBusTopics, form.topic]
      .map((topic) => topic.trim())
      .filter((topic) => topic.length > 0)
    return Array.from(new Set(merged))
  }, [eventBusTopics, form.topic])

  const fallbackWebhookUrl = useMemo(() => {
    const path = buildWebhookPath(aiInstanceId, form.trigger_id) || '/api/v1/webhooks/{ai_instance_id}/{trigger_id}'
    if (typeof window === 'undefined') return path
    return `${window.location.origin}${path}`
  }, [aiInstanceId, form.trigger_id])

  const resolvedWebhookEndpoint = webhookEndpoint || fallbackWebhookUrl

  const webhookCurlExample = useMemo(
    () => buildWebhookCurlExample(resolvedWebhookEndpoint, form.signature_header || 'X-Webhook-Signature'),
    [resolvedWebhookEndpoint, form.signature_header]
  )

  useEffect(() => {
    if (editorMode !== 'guided') return
    setRawDefinitionText(JSON.stringify(toPersistedTriggerDefinition(toTriggerDefinition(form)), null, 2))
    setRawParseError(null)
  }, [editorMode, form])

  useEffect(() => {
    if (editorMode !== 'guided') return
    if (!isSchedule || form.schedule_kind !== 'cron') return

    const inferred = inferCronBuilderModel(form.cron)
    setCronBuilder((prev) => {
      const prevExpression = buildCronExpression(prev)
      const nextExpression = buildCronExpression(inferred)
      if (prevExpression === nextExpression && prev.mode === inferred.mode) {
        return prev
      }
      return inferred
    })
  }, [editorMode, form.cron, form.schedule_kind, isSchedule])

  useEffect(() => {
    if (!isWebhook) {
      setWebhookInfoLoading(false)
      return
    }

    const triggerId = form.trigger_id.trim()
    if (!triggerId) {
      setWebhookEndpoint('')
      return
    }

    let cancelled = false
    setWebhookInfoLoading(true)

    apiClient
      .getWebhookInfo(aiInstanceId, triggerId)
      .then((info) => {
        if (cancelled) return
        setWebhookEndpoint(info.endpoint_url || buildWebhookUrl(aiInstanceId, triggerId))
      })
      .catch(() => {
        if (cancelled) return
        setWebhookEndpoint(buildWebhookUrl(aiInstanceId, triggerId))
      })
      .finally(() => {
        if (cancelled) return
        setWebhookInfoLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [aiInstanceId, form.trigger_id, isWebhook])

  useEffect(() => {
    if (payloadEditorMode !== 'chat') return
    const payload = buildPayloadFromComposerState(payloadComposer)
    const nextPayloadText = JSON.stringify(payload, null, 2)
    setForm((prev) => (prev.input_payload_text === nextPayloadText ? prev : { ...prev, input_payload_text: nextPayloadText }))
  }, [payloadComposer, payloadEditorMode])

  const handleChange = <K extends keyof TriggerFormState>(key: K, value: TriggerFormState[K]) => {
    setForm((prev) => ({ ...prev, [key]: value }))
  }

  const handleApplyTriggerTemplate = useCallback((template: TemplateCatalogEntry) => {
    setApplyingTriggerTemplateId(template.template_id)
    setTriggerTemplateMessage(null)
    try {
      const nextTrigger = buildTriggerDefinitionFromTemplate(template, form)
      const nextForm = buildTriggerFormState(nextTrigger)
      setForm(nextForm)
      setPayloadComposer(parsePayloadComposerState(nextForm.input_payload_text))
      setPayloadEditorMode('chat')
      setEditorMode('guided')
      setCronBuilder(inferCronBuilderModel(nextForm.cron))
      setRawDefinitionText(JSON.stringify(toPersistedTriggerDefinition(nextTrigger), null, 2))
      setErrors([])
      setTriggerTemplateMessage(`${template.name} applied. Save to persist this trigger definition.`)
    } catch (err) {
      setTriggerTemplateMessage(err instanceof Error ? err.message : 'Failed to apply trigger template.')
    } finally {
      setApplyingTriggerTemplateId(null)
    }
  }, [form])

  const updatePayloadComposer = (updater: (prev: TriggerPayloadComposerState) => TriggerPayloadComposerState) => {
    setPayloadComposer((prev) => {
      const next = updater(prev)
      return {
        ...next,
        attachments: normalizePayloadAttachments(next.attachments),
      }
    })
  }

  const handlePayloadModeChange = (nextMode: TriggerPayloadEditorMode) => {
    if (nextMode === payloadEditorMode) return
    if (nextMode === 'chat') {
      const payload = tryParseJsonObject(form.input_payload_text)
      if (payload === null) {
        setErrors([t('triggerPanel.validation.inputPayloadJsonInvalid')])
        return
      }

      const sessionId = typeof payload.session_id === 'string' ? payload.session_id : ''
      const worldSessionId = typeof payload.world_session_id === 'string' ? payload.world_session_id : ''
      setForm((prev) => ({
        ...prev,
        session_id: sessionId || prev.session_id,
        world_session_id: worldSessionId || prev.world_session_id,
      }))

      setPayloadComposer(extractPayloadComposerState(payload))
    }

    setErrors([])
    setPayloadAttachmentError(null)
    setPayloadEditorMode(nextMode)
  }

  const handlePayloadJsonChange = (event: ChangeEvent<HTMLTextAreaElement>) => {
    const rawText = event.target.value
    handleChange('input_payload_text', rawText)
    setPayloadAttachmentError(null)
    const parsed = tryParseJsonObject(rawText)
    if (parsed) {
      setErrors([])
      setPayloadComposer(extractPayloadComposerState(parsed))
    }
  }

  const handlePayloadAttachmentSelect = async (event: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files || [])
    if (files.length === 0) return

    setPayloadAttachmentError(null)

    try {
      const nextAttachments: TriggerPayloadAttachment[] = await Promise.all(
        files.map(async (file) => ({
          filename: file.name,
          mime: file.type || 'application/octet-stream',
          type: inferAttachmentType(file.type || undefined, file.name),
          content_base64: await fileToBase64(file),
        }))
      )

      updatePayloadComposer((prev) => ({
        ...prev,
        attachments: [...prev.attachments, ...nextAttachments],
      }))
    } catch {
      setPayloadAttachmentError(t('triggerPanel.editor.payload.fileReadFailed'))
    } finally {
      event.target.value = ''
    }
  }

  const removePayloadAttachment = (index: number) => {
    updatePayloadComposer((prev) => ({
      ...prev,
      attachments: prev.attachments.filter((_, itemIndex) => itemIndex !== index),
    }))
  }

  const updateCronBuilder = (updater: (prev: CronBuilderModel) => CronBuilderModel) => {
    setCronBuilder((prev) => {
      const next = updater(prev)
      const nextExpression = buildCronExpression(next)
      handleChange('cron', nextExpression)
      if (next.mode === 'custom') {
        return {
          ...next,
          customCron: next.customCron,
        }
      }
      return {
        ...next,
        customCron: nextExpression,
      }
    })
  }

  const handleCronModeChange = (mode: CronBuilderMode) => {
    updateCronBuilder((prev) => {
      const next: CronBuilderModel = {
        ...prev,
        mode,
      }

      if (mode === 'daily') {
        next.dayOfMonth = '*'
        next.month = '*'
        next.dayOfWeek = '*'
      } else if (mode === 'weekly') {
        next.dayOfMonth = '*'
        next.month = '*'
        if (next.dayOfWeek === '*') next.dayOfWeek = 'MON'
      } else if (mode === 'monthly') {
        next.month = '*'
        next.dayOfWeek = '*'
        if (next.dayOfMonth === '*') next.dayOfMonth = '1'
      } else if (mode === 'yearly') {
        next.dayOfWeek = '*'
        if (next.month === '*') next.month = '1'
        if (next.dayOfMonth === '*') next.dayOfMonth = '1'
      } else {
        next.customCron = form.cron.trim() || buildCronExpression(prev)
      }

      return next
    })
  }

  const handleCronExpressionInput = (nextExpression: string) => {
    handleChange('cron', nextExpression)
    setCronBuilder(inferCronBuilderModel(nextExpression))
  }

  const applySchedulePreset = (preset: SchedulePreset) => {
    setForm((prev) => {
      if (preset.schedule_kind === 'interval') {
        return {
          ...prev,
          schedule_kind: 'interval',
          interval_seconds: preset.interval_seconds || prev.interval_seconds,
          cron: '',
        }
      }
      return {
        ...prev,
        schedule_kind: 'cron',
        cron: preset.cron || prev.cron,
        interval_seconds: '',
      }
    })

    if (preset.schedule_kind === 'cron') {
      setCronBuilder(inferCronBuilderModel(preset.cron || form.cron))
    }
  }

  const parseRawTriggerDefinition = useCallback((): Trigger | null => {
    let parsed: unknown
    try {
      parsed = JSON.parse(rawDefinitionText)
    } catch {
      setRawParseError(t('triggerPanel.editor.raw.errors.invalidJson'))
      return null
    }

    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      setRawParseError(t('triggerPanel.editor.raw.errors.objectRequired'))
      return null
    }

    const payload = parsed as Record<string, unknown>
    const configRaw = payload.config
    const normalized = normalizeTrigger({
      trigger_id: typeof payload.trigger_id === 'string' ? payload.trigger_id : '',
      type: typeof payload.type === 'string' ? payload.type : 'api',
      enabled: payload.enabled,
      config:
        configRaw && typeof configRaw === 'object' && !Array.isArray(configRaw)
          ? (configRaw as Record<string, unknown>)
          : {},
    } as Trigger)

    if (!normalized.trigger_id.trim()) {
      setRawParseError(t('triggerPanel.editor.raw.errors.triggerIdRequired'))
      return null
    }

    setRawParseError(null)
    return normalized
  }, [rawDefinitionText, t])

  const handleModeChange = (nextMode: TriggerEditorMode) => {
    if (nextMode === editorMode) return
    if (nextMode === 'guided') {
      const parsed = parseRawTriggerDefinition()
      if (!parsed) return
      const parsedForm = buildTriggerFormState(parsed)
      setForm(parsedForm)
      setPayloadComposer(parsePayloadComposerState(parsedForm.input_payload_text))
      setPayloadEditorMode('chat')
    }
    setErrors([])
    setEditorMode(nextMode)
  }

  const handleTestEvent = async () => {
    if (!canRun) return
    const topic = form.topic.trim()
    if (!topic) {
      setEventTestStatus('error')
      setEventTestMessage(t('triggerPanel.editor.eventBus.testTopicRequired'))
      return
    }

    const payload = tryParseJsonObject(form.input_payload_text)
    if (payload === null) {
      setEventTestStatus('error')
      setEventTestMessage(t('triggerPanel.editor.eventBus.testPayloadInvalid'))
      return
    }

    setEventTestLoading(true)
    setEventTestStatus('idle')
    setEventTestMessage(null)
    try {
      const result = await apiClient.emitEvent(topic, payload)
      setEventTestStatus('success')
      setEventTestMessage(
        t('triggerPanel.editor.eventBus.testSuccess', { count: result.subscribers_notified })
      )
    } catch (err) {
      const apiError = err as { response?: { data?: { detail?: string } }; message?: string }
      setEventTestStatus('error')
      setEventTestMessage(
        apiError.response?.data?.detail || apiError.message || t('triggerPanel.editor.eventBus.testFailed')
      )
    } finally {
      setEventTestLoading(false)
    }
  }

  const handleCopyWebhookEndpoint = () => {
    if (!resolvedWebhookEndpoint) return
    navigator.clipboard.writeText(resolvedWebhookEndpoint)
    setWebhookTestStatus('success')
    setWebhookTestMessage(t('triggerPanel.editor.webhook.copied'))
  }

  const handleTestWebhook = async () => {
    if (!canRun) return
    const triggerId = form.trigger_id.trim()
    if (!triggerId) {
      setWebhookTestStatus('error')
      setWebhookTestMessage(t('triggerPanel.editor.webhook.testTriggerIdRequired'))
      return
    }

    const payload = tryParseJsonObject(form.input_payload_text)
    if (payload === null) {
      setWebhookTestStatus('error')
      setWebhookTestMessage(t('triggerPanel.editor.webhook.testPayloadInvalid'))
      return
    }

    setWebhookTestLoading(true)
    setWebhookTestStatus('idle')
    setWebhookTestMessage(null)
    try {
      const result = await apiClient.testWebhook(aiInstanceId, triggerId, payload)
      setWebhookTestStatus('success')
      setWebhookTestMessage(result.message || t('triggerPanel.editor.webhook.testSuccess'))
    } catch (err) {
      const apiError = err as { response?: { data?: { detail?: string } }; message?: string }
      setWebhookTestStatus('error')
      setWebhookTestMessage(
        apiError.response?.data?.detail || apiError.message || t('triggerPanel.editor.webhook.testFailed')
      )
    } finally {
      setWebhookTestLoading(false)
    }
  }

  const handleSave = async () => {
    const nextErrors =
      editorMode === 'guided'
        ? validationErrors
        : (() => {
            const parsed = parseRawTriggerDefinition()
            if (!parsed) return []
            const parsedForm = buildTriggerFormState(parsed)
            return validateTriggerForm(parsedForm, validationMessages)
          })()

    if (nextErrors.length > 0) {
      setErrors(nextErrors)
      return
    }

    let nextTrigger: Trigger
    if (editorMode === 'guided') {
      nextTrigger = toTriggerDefinition(form)
    } else {
      const parsed = parseRawTriggerDefinition()
      if (!parsed) return
      const parsedForm = buildTriggerFormState(parsed)
      setForm(parsedForm)
      nextTrigger = toPersistedTriggerDefinition(parsed)
    }

    setErrors([])
    setIsSubmitting(true)
    try {
      await onSave(nextTrigger)
    } finally {
      setIsSubmitting(false)
    }
  }

  const saveDisabled = isSubmitting || (editorMode === 'guided' && validationErrors.length > 0)

  const modalContent = (
    <div className="modal-overlay modal-overlay-responsive modal-overlay-sheet trigger-editor-overlay">
      <div className="trigger-editor-modal modal-shell-responsive modal-shell-sheet">
        <div className="trigger-editor-header">
          <div className="trigger-editor-header-copy">
            <h2 className="text-base font-semibold text-ide-text sm:text-lg">{t('triggerPanel.editor.title')}</h2>
            <p className="trigger-editor-description text-xs text-ide-muted">
              Configure trigger identity, delivery method, and payload behavior.
            </p>
          </div>
          <button
            onClick={onClose}
            className="btn-icon !p-2 trigger-editor-close-btn"
            aria-label={t('triggerPanel.editor.close')}
          >
            <X size={18} />
          </button>
        </div>

        <div className="trigger-editor-body">
          {(triggerTemplatesLoading || triggerTemplates.length > 0 || triggerTemplateMessage) && (
            <section className="trigger-editor-section">
              <div className="flex items-center justify-between gap-3">
                <h3 className="trigger-editor-section-title flex items-center gap-2">
                  <LayoutTemplate size={14} className="text-ide-accent" />
                  Trigger Templates
                </h3>
                {triggerTemplatesLoading && (
                  <span className="inline-flex items-center gap-1 text-xs text-ide-muted">
                    <Loader2 size={12} className="animate-spin" /> Loading
                  </span>
                )}
              </div>
              <div className="trigger-role-hint">
                Reuse catalog trigger payloads without moving trigger runtime ownership away from the AI instance.
              </div>
              {triggerTemplates.length > 0 && (
                <div className="mt-3 flex flex-wrap gap-2">
                  {triggerTemplates.map((template) => (
                    <button
                      key={template.template_id}
                      type="button"
                      onClick={() => handleApplyTriggerTemplate(template)}
                      disabled={Boolean(applyingTriggerTemplateId)}
                      className="btn-secondary inline-flex items-center gap-1.5 text-xs disabled:cursor-wait disabled:opacity-60"
                      title={template.description || template.name}
                    >
                      {applyingTriggerTemplateId === template.template_id ? (
                        <Loader2 size={12} className="animate-spin" />
                      ) : (
                        <LayoutTemplate size={12} />
                      )}
                      {template.name}
                      <span className="text-ide-muted">· {template.scope}</span>
                    </button>
                  ))}
                </div>
              )}
              {triggerTemplateMessage && (
                <div className="info-box mt-3 text-xs">{triggerTemplateMessage}</div>
              )}
            </section>
          )}

          <section className="trigger-editor-section">
            <h3 className="trigger-editor-section-title">{t('triggerPanel.editor.mode.title')}</h3>
            <div className="trigger-editor-mode-switch trigger-editor-segmented">
              <button
                type="button"
                className={`text-xs ${editorMode === 'guided' ? 'btn-primary' : 'btn-secondary'}`}
                onClick={() => handleModeChange('guided')}
              >
                {t('triggerPanel.editor.mode.guided')}
              </button>
              <button
                type="button"
                className={`text-xs ${editorMode === 'raw' ? 'btn-primary' : 'btn-secondary'}`}
                onClick={() => handleModeChange('raw')}
              >
                {t('triggerPanel.editor.mode.raw')}
              </button>
            </div>
            <div className="trigger-role-hint">
              {editorMode === 'guided'
                ? t('triggerPanel.editor.mode.guidedDescription')
                : t('triggerPanel.editor.mode.rawDescription')}
            </div>
          </section>

          {rawParseError && <div className="error-box text-xs">{rawParseError}</div>}
          {errors.length > 0 && (
            <div className="error-box text-xs">
              {errors.map((message) => (
                <div key={message}>{message}</div>
              ))}
            </div>
          )}
          {editorMode === 'guided' && validationErrors.length > 0 && (
            <div className="info-box text-xs">
              <div className="font-medium mb-1">{t('triggerPanel.editor.validation.title')}</div>
              {validationErrors.map((message) => (
                <div key={message}>{message}</div>
              ))}
            </div>
          )}

          {editorMode === 'guided' ? (
            <>
              <section className="trigger-editor-section">
                <h3 className="trigger-editor-section-title">{t('triggerPanel.editor.sections.basic')}</h3>
                <div className="trigger-editor-grid">
                  <div className="field">
                    <label className="field-label">{t('triggerPanel.editor.fields.triggerId')}</label>
                    <input
                      type="text"
                      value={form.trigger_id}
                      onChange={(event: ChangeEvent<HTMLInputElement>) => handleChange('trigger_id', event.target.value)}
                      placeholder={t('triggerPanel.editor.placeholders.triggerId')}
                      className="input-sm"
                    />
                  </div>

                  <div className="field">
                    <label className="field-label">{t('triggerPanel.editor.fields.type')}</label>
                    <select
                      value={form.type}
                      onChange={(event: ChangeEvent<HTMLSelectElement>) =>
                        handleChange('type', event.target.value as TriggerFormState['type'])
                      }
                      className="select-sm"
                    >
                      {TRIGGER_TYPE_OPTIONS.map((option) => (
                        <option key={option.type} value={option.type}>
                          {t(option.labelKey)}
                        </option>
                      ))}
                    </select>
                    <div className="trigger-editor-field-helper">{t(selectedTypeOption.descriptionKey)}</div>
                  </div>

                  <div className="field">
                    <label className="field-label">{t('triggerPanel.editor.fields.maxInvocations')}</label>
                    <input
                      type="number"
                      min="1"
                      step="1"
                      inputMode="numeric"
                      value={form.max_invocations}
                      onChange={(event: ChangeEvent<HTMLInputElement>) =>
                        handleChange('max_invocations', event.target.value)
                      }
                      placeholder={t('triggerPanel.editor.placeholders.maxInvocations')}
                      className="input-sm"
                    />
                    <div className="trigger-editor-field-helper">{t('triggerPanel.editor.maxInvocationsHint')}</div>
                    <div className="trigger-editor-field-helper">{invocationPreviewText}</div>
                  </div>
                </div>
                <div className="settings-row trigger-editor-toggle-row">
                  <div className="settings-row-content">
                    <div className="settings-row-label">
                      <div className="settings-row-title">{t('triggerPanel.editor.fields.enabled')}</div>
                      <div className="settings-row-subtitle">{t('triggerPanel.editor.enabledHint')}</div>
                    </div>
                  </div>
                  <div className="settings-row-control">
                    <label className="settings-toggle">
                      <input
                        type="checkbox"
                        checked={form.enabled}
                        onChange={(event: ChangeEvent<HTMLInputElement>) => handleChange('enabled', event.target.checked)}
                      />
                      <span className="settings-toggle-knob" />
                    </label>
                  </div>
                </div>
                <div className="trigger-role-hint">{t('triggerPanel.editor.roleHint', { role: roleText })}</div>
              </section>

              <section className="trigger-editor-section">
                <h3 className="trigger-editor-section-title">{t('triggerPanel.editor.sections.target')}</h3>
                <div className="trigger-editor-grid">
                  <div className="field">
                    <label className="field-label">{t('triggerPanel.editor.fields.startNode')}</label>
                    <select
                      value={form.start_node_id}
                      onChange={(event: ChangeEvent<HTMLSelectElement>) => handleChange('start_node_id', event.target.value)}
                      className="select-sm"
                    >
                      <option value="">{t('triggerPanel.editor.options.entryNodeDefault')}</option>
                      {nodes.map((node) => (
                        <option key={node.id} value={node.id}>
                          {node.data?.label || node.id}
                        </option>
                      ))}
                    </select>
                  </div>

                  {showConfigPreset && (
                    <div className="field">
                      <label className="field-label">{t('triggerPanel.editor.fields.configPreset' as TranslationKey)}</label>
                      <select
                        value={form.config_preset_id}
                        onChange={(event: ChangeEvent<HTMLSelectElement>) =>
                          handleChange('config_preset_id', event.target.value)
                        }
                        className="select-sm"
                        disabled={configPresetsLoading}
                      >
                        <option value="">{t('triggerPanel.editor.options.configPresetDefault' as TranslationKey)}</option>
                        {form.config_preset_id && !configPresets.some((preset) => preset.preset_id === form.config_preset_id) && (
                          <option value={form.config_preset_id}>{form.config_preset_id}</option>
                        )}
                        {configPresets.map((preset) => (
                          <option key={preset.preset_id} value={preset.preset_id}>
                            {preset.name || preset.preset_id}
                          </option>
                        ))}
                      </select>
                      <div className="trigger-editor-field-helper">
                        {!configPresetsLoading && configPresets.length === 0
                          ? t('triggerPanel.editor.configPresetEmpty' as TranslationKey)
                          : t('triggerPanel.editor.configPresetHint' as TranslationKey)}
                      </div>
                    </div>
                  )}

                  <div className="field">
                    <label className="field-label">{t('triggerPanel.editor.fields.sessionBinding' as TranslationKey)}</label>
                    <select
                      value={form.session_binding_mode}
                      onChange={(event: ChangeEvent<HTMLSelectElement>) =>
                        handleChange('session_binding_mode', event.target.value as TriggerFormState['session_binding_mode'])
                      }
                      className="select-sm"
                    >
                      <option value="new">{t('triggerPanel.editor.options.sessionBindingNew' as TranslationKey)}</option>
                      <option value="explicit">{t('triggerPanel.editor.options.sessionBindingExplicit' as TranslationKey)}</option>
                      <option value="named">{t('triggerPanel.editor.options.sessionBindingNamed' as TranslationKey)}</option>
                    </select>
                    <div className="trigger-editor-field-helper">
                      {form.session_binding_mode === 'named'
                        ? t('triggerPanel.editor.sessionBindingNamedHint' as TranslationKey)
                        : form.session_binding_mode === 'explicit'
                          ? t('triggerPanel.editor.sessionBindingExplicitHint' as TranslationKey)
                          : t('triggerPanel.editor.sessionBindingNewHint' as TranslationKey)}
                    </div>
                  </div>

                  {form.session_binding_mode === 'explicit' && (
                    <div className="field">
                      <label className="field-label">{t('triggerPanel.editor.fields.chatSession')}</label>
                      <select
                        value={form.session_id}
                        onChange={(event: ChangeEvent<HTMLSelectElement>) => handleChange('session_id', event.target.value)}
                        className="select-sm"
                      >
                        <option value="">{t('triggerPanel.editor.options.autoSession')}</option>
                        {sessions.map((session) => (
                          <option key={session.session_id} value={session.session_id}>
                            {(session.name || t('triggerPanel.editor.options.sessionFallback'))} ({shortenId(session.session_id)})
                          </option>
                        ))}
                      </select>
                    </div>
                  )}

                  {form.session_binding_mode === 'named' && (
                    <>
                      <div className="field">
                        <label className="field-label">{t('triggerPanel.editor.fields.namedSessionName' as TranslationKey)}</label>
                        <input
                          type="text"
                          value={form.named_session_name}
                          onChange={(event: ChangeEvent<HTMLInputElement>) =>
                            handleChange('named_session_name', event.target.value)
                          }
                          placeholder={t('triggerPanel.editor.placeholders.namedSessionName' as TranslationKey)}
                          className="input-sm"
                        />
                      </div>
                      <div className="field">
                        <label className="field-label">{t('triggerPanel.editor.fields.namedSessionDisplayName' as TranslationKey)}</label>
                        <input
                          type="text"
                          value={form.named_session_display_name}
                          onChange={(event: ChangeEvent<HTMLInputElement>) =>
                            handleChange('named_session_display_name', event.target.value)
                          }
                          placeholder={t('triggerPanel.editor.placeholders.namedSessionDisplayName' as TranslationKey)}
                          className="input-sm"
                        />
                      </div>
                      <div className="field">
                        <label className="field-label">{t('triggerPanel.editor.fields.namedSessionReusePolicy' as TranslationKey)}</label>
                        <select
                          value={form.named_session_reuse_policy}
                          onChange={(event: ChangeEvent<HTMLSelectElement>) =>
                            handleChange('named_session_reuse_policy', event.target.value as TriggerFormState['named_session_reuse_policy'])
                          }
                          className="select-sm"
                        >
                          <option value="skip_if_active">{t('triggerPanel.editor.options.namedSessionSkipIfActive' as TranslationKey)}</option>
                          <option value="allow_parallel">{t('triggerPanel.editor.options.namedSessionAllowParallel' as TranslationKey)}</option>
                        </select>
                      </div>
                    </>
                  )}

                  <div className="field">
                    <label className="field-label">{t('triggerPanel.editor.fields.worldSession')}</label>
                    <input
                      type="text"
                      value={form.world_session_id}
                      onChange={(event: ChangeEvent<HTMLInputElement>) =>
                        handleChange('world_session_id', event.target.value)
                      }
                      placeholder={t('triggerPanel.editor.placeholders.worldSession')}
                      className="input-sm font-mono"
                    />
                  </div>
                </div>

                {form.session_binding_mode === 'named' && (
                  <div className="settings-row trigger-editor-toggle-row mt-3">
                    <div>
                      <div className="settings-row-title">{t('triggerPanel.editor.fields.namedSessionCreateIfMissing' as TranslationKey)}</div>
                      <div className="settings-row-subtitle">{t('triggerPanel.editor.namedSessionCreateIfMissingHint' as TranslationKey)}</div>
                    </div>
                    <label className="settings-toggle">
                      <input
                        type="checkbox"
                        checked={form.named_session_create_if_missing}
                        onChange={(event: ChangeEvent<HTMLInputElement>) =>
                          handleChange('named_session_create_if_missing', event.target.checked)
                        }
                      />
                      <span className="settings-toggle-knob" />
                    </label>
                  </div>
                )}

                <div className="settings-row trigger-editor-toggle-row mt-3">
                  <div>
                    <div className="settings-row-title">{t('triggerPanel.editor.fields.runtimeWake')}</div>
                    <div className="settings-row-subtitle">{t('triggerPanel.editor.runtimeWakeHint')}</div>
                  </div>
                  <label className="settings-toggle">
                    <input
                      type="checkbox"
                      checked={form.runtime_wake_enabled}
                      onChange={(event: ChangeEvent<HTMLInputElement>) =>
                        handleChange('runtime_wake_enabled', event.target.checked)
                      }
                    />
                    <span className="settings-toggle-knob" />
                  </label>
                </div>

                {form.runtime_wake_enabled && (
                  <div className="trigger-editor-grid mt-3">
                    <div className="field">
                      <label className="field-label">{t('triggerPanel.editor.fields.runtimeWakeTargetExecution')}</label>
                      <input
                        type="text"
                        value={form.runtime_wake_target_execution_id}
                        onChange={(event: ChangeEvent<HTMLInputElement>) =>
                          handleChange('runtime_wake_target_execution_id', event.target.value)
                        }
                        placeholder={t('triggerPanel.editor.placeholders.runtimeWakeTargetExecution')}
                        className="input-sm font-mono"
                      />
                    </div>
                    <div className="field">
                      <label className="field-label">{t('triggerPanel.editor.fields.runtimeWakeFallback')}</label>
                      <select
                        value={form.runtime_wake_fallback}
                        onChange={(event: ChangeEvent<HTMLSelectElement>) =>
                          handleChange('runtime_wake_fallback', event.target.value as TriggerFormState['runtime_wake_fallback'])
                        }
                        className="select-sm"
                      >
                        <option value="new_execution">{t('triggerPanel.editor.options.runtimeWakeFallbackNew')}</option>
                        <option value="fail_closed">{t('triggerPanel.editor.options.runtimeWakeFallbackFailClosed')}</option>
                      </select>
                    </div>
                  </div>
                )}
              </section>

              {isSchedule && (
                <section className="trigger-editor-section">
                  <h3 className="trigger-editor-section-title">{t('triggerPanel.editor.sections.schedule')}</h3>
                  <div className="field trigger-editor-preset-field">
                    <label className="field-label">{t('triggerPanel.editor.schedule.quickPresets')}</label>
                    <div className="trigger-editor-preset-row">
                      {SCHEDULE_PRESETS.map((preset) => (
                        <button
                          key={preset.id}
                          type="button"
                          className="btn-secondary text-xs trigger-editor-chip-btn"
                          onClick={() => applySchedulePreset(preset)}
                          title={t(preset.descriptionKey)}
                        >
                          {t(preset.labelKey)}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="trigger-editor-grid">
                    <div className="field">
                      <label className="field-label">{t('triggerPanel.editor.fields.scheduleKind')}</label>
                      <select
                        value={form.schedule_kind}
                        onChange={(event: ChangeEvent<HTMLSelectElement>) =>
                          handleChange('schedule_kind', event.target.value as TriggerFormState['schedule_kind'])
                        }
                        className="select-sm"
                      >
                        <option value="cron">{t('triggerPanel.editor.options.cron')}</option>
                        <option value="interval">{t('triggerPanel.editor.options.intervalSeconds')}</option>
                      </select>
                    </div>

                    {form.schedule_kind === 'cron' ? (
                      <>
                        <div className="field">
                          <label className="field-label">{t('triggerPanel.editor.schedule.modeLabel')}</label>
                          <select
                            value={cronBuilder.mode}
                            onChange={(event: ChangeEvent<HTMLSelectElement>) =>
                              handleCronModeChange(event.target.value as CronBuilderMode)
                            }
                            className="select-sm"
                          >
                            {cronModeOptions.map((option) => (
                              <option key={option.value} value={option.value}>
                                {option.label}
                              </option>
                            ))}
                          </select>
                        </div>

                        <div className="field">
                          <label className="field-label">{t('triggerPanel.editor.schedule.calendarDateLabel')}</label>
                          <input
                            type="date"
                            value={scheduleDateValue}
                            onChange={(event: ChangeEvent<HTMLInputElement>) =>
                              updateCronBuilder((prev) => applyDateToCronModel(prev, event.target.value))
                            }
                            className="input-sm font-mono"
                            disabled={cronBuilder.mode === 'custom'}
                          />
                          <div className="trigger-editor-field-helper">
                            {t('triggerPanel.editor.schedule.calendarDateHint')}
                          </div>
                        </div>

                        <div className="field">
                          <label className="field-label">{t('triggerPanel.editor.schedule.timeLabel')}</label>
                          <input
                            type="time"
                            step={1}
                            value={buildTimeInputValue(cronBuilder)}
                            onChange={(event: ChangeEvent<HTMLInputElement>) =>
                              updateCronBuilder((prev) => applyTimeToCronModel(prev, event.target.value))
                            }
                            className="input-sm font-mono"
                            disabled={cronBuilder.mode === 'custom'}
                          />
                        </div>

                        {cronBuilder.mode === 'weekly' && (
                          <div className="field">
                            <label className="field-label">{t('triggerPanel.editor.schedule.weekdayLabel')}</label>
                            <select
                              value={cronBuilder.dayOfWeek}
                              onChange={(event: ChangeEvent<HTMLSelectElement>) =>
                                updateCronBuilder((prev) => ({
                                  ...prev,
                                  dayOfWeek: event.target.value,
                                }))
                              }
                              className="select-sm"
                            >
                              {CRON_WEEKDAY_VALUES.map((weekday) => (
                                <option key={weekday} value={weekday}>
                                  {getWeekdayLabel(weekday, t)}
                                </option>
                              ))}
                            </select>
                          </div>
                        )}

                        {cronBuilder.mode === 'monthly' && (
                          <div className="field">
                            <label className="field-label">{t('triggerPanel.editor.schedule.dayOfMonthLabel')}</label>
                            <select
                              value={cronBuilder.dayOfMonth}
                              onChange={(event: ChangeEvent<HTMLSelectElement>) =>
                                updateCronBuilder((prev) => ({
                                  ...prev,
                                  dayOfMonth: event.target.value,
                                }))
                              }
                              className="select-sm"
                            >
                              {CRON_DAY_VALUES.map((dayValue) => (
                                <option key={dayValue} value={dayValue}>
                                  {dayValue === '*'
                                    ? t('triggerPanel.editor.schedule.everyLabel')
                                    : t('triggerPanel.editor.schedule.dayLabel', { day: dayValue })}
                                </option>
                              ))}
                            </select>
                          </div>
                        )}

                        {cronBuilder.mode === 'yearly' && (
                          <>
                            <div className="field">
                              <label className="field-label">{t('triggerPanel.editor.schedule.monthLabel')}</label>
                              <select
                                value={cronBuilder.month}
                                onChange={(event: ChangeEvent<HTMLSelectElement>) =>
                                  updateCronBuilder((prev) => ({
                                    ...prev,
                                    month: event.target.value,
                                  }))
                                }
                                className="select-sm"
                              >
                                {CRON_MONTH_VALUES.map((monthValue) => (
                                  <option key={monthValue} value={monthValue}>
                                    {monthValue === '*'
                                      ? t('triggerPanel.editor.schedule.everyLabel')
                                      : t('triggerPanel.editor.schedule.monthNumberLabel', { month: monthValue })}
                                  </option>
                                ))}
                              </select>
                            </div>
                            <div className="field">
                              <label className="field-label">{t('triggerPanel.editor.schedule.dayOfMonthLabel')}</label>
                              <select
                                value={cronBuilder.dayOfMonth}
                                onChange={(event: ChangeEvent<HTMLSelectElement>) =>
                                  updateCronBuilder((prev) => ({
                                    ...prev,
                                    dayOfMonth: event.target.value,
                                  }))
                                }
                                className="select-sm"
                              >
                                {CRON_DAY_VALUES.map((dayValue) => (
                                  <option key={dayValue} value={dayValue}>
                                    {dayValue === '*'
                                      ? t('triggerPanel.editor.schedule.everyLabel')
                                      : t('triggerPanel.editor.schedule.dayLabel', { day: dayValue })}
                                  </option>
                                ))}
                              </select>
                            </div>
                          </>
                        )}

                        {cronBuilder.mode === 'custom' && (
                          <div className="field">
                            <label className="field-label">{t('triggerPanel.editor.fields.cronExpression')}</label>
                            <input
                              type="text"
                              value={cronBuilder.customCron}
                              onChange={(event: ChangeEvent<HTMLInputElement>) =>
                                updateCronBuilder((prev) => ({
                                  ...prev,
                                  mode: 'custom',
                                  customCron: event.target.value,
                                }))
                              }
                              placeholder={t('triggerPanel.editor.placeholders.cronExpression')}
                              className="input-sm font-mono"
                            />
                            <div className="trigger-editor-helper-stack">
                              <div className="trigger-editor-field-helper">
                                {t('triggerPanel.editor.schedule.formatHint')}
                              </div>
                              <div className="trigger-editor-field-helper">
                                {t('triggerPanel.editor.schedule.fieldGuideLabel')}: {customCronFieldGuideText}
                              </div>
                            </div>
                          </div>
                        )}

                        <div className="field">
                          <label className="field-label">{t('triggerPanel.editor.schedule.previewLabel')}</label>
                          <div className="input-sm trigger-editor-preview-readout">
                            {cronPreviewText}
                          </div>
                        </div>

                        <div className="field">
                          <label className="field-label">{t('triggerPanel.editor.fields.cronExpression')}</label>
                          <input
                            type="text"
                            value={form.cron}
                            onChange={(event: ChangeEvent<HTMLInputElement>) =>
                              handleCronExpressionInput(event.target.value)
                            }
                            placeholder={t('triggerPanel.editor.placeholders.cronExpression')}
                            className="input-sm font-mono"
                          />
                          <div className="trigger-editor-helper-stack">
                            <div className="trigger-editor-field-helper">
                              {t('triggerPanel.editor.schedule.cronAutoSyncHint')}
                            </div>
                            <div className="trigger-editor-field-helper">
                              {t('triggerPanel.editor.schedule.formatHint')}
                            </div>
                            <div className="trigger-editor-field-helper">
                              {t('triggerPanel.editor.schedule.fieldGuideLabel')}: {cronFieldGuideText}
                            </div>
                          </div>
                        </div>
                      </>
                    ) : (
                      <div className="field">
                        <label className="field-label">{t('triggerPanel.editor.fields.intervalSeconds')}</label>
                        <input
                          type="number"
                          min={1}
                          value={form.interval_seconds}
                          onChange={(event: ChangeEvent<HTMLInputElement>) =>
                            handleChange('interval_seconds', event.target.value)
                          }
                          placeholder={t('triggerPanel.editor.placeholders.intervalSeconds')}
                          className="input-sm font-mono"
                        />
                      </div>
                    )}

                    <div className="field">
                      <label className="field-label">{t('triggerPanel.editor.fields.timezone')}</label>
                      <input
                        type="text"
                        value={form.timezone}
                        onChange={(event: ChangeEvent<HTMLInputElement>) => handleChange('timezone', event.target.value)}
                        placeholder={t('triggerPanel.editor.placeholders.timezone')}
                        className="input-sm font-mono"
                      />
                    </div>
                  </div>
                </section>
              )}

              {isEventBus && (
                <section className="trigger-editor-section">
                  <h3 className="trigger-editor-section-title">{t('triggerPanel.editor.sections.eventBus')}</h3>
                  <div className="trigger-editor-inline-action-group">
                    <div className="field">
                      <label className="field-label">{t('triggerPanel.editor.fields.eventTopic')}</label>
                      <input
                        type="text"
                        value={form.topic}
                        onChange={(event: ChangeEvent<HTMLInputElement>) => handleChange('topic', event.target.value)}
                        placeholder={t('triggerPanel.editor.placeholders.eventTopic')}
                        className="input-sm font-mono"
                        list="trigger-event-topic-options"
                      />
                      {eventBusTopicOptions.length > 0 && (
                        <datalist id="trigger-event-topic-options">
                          {eventBusTopicOptions.map((topic) => (
                            <option key={topic} value={topic} />
                          ))}
                        </datalist>
                      )}
                      <div className="trigger-editor-field-helper">{t('triggerPanel.editor.eventBus.topicHint')}</div>
                    </div>
                    <div className="trigger-editor-action-row">
                      <button
                        type="button"
                        onClick={handleTestEvent}
                        disabled={eventTestLoading || !canRun}
                        title={canRun ? undefined : t('triggerPanel.gate.blocked')}
                        className="btn-secondary text-xs trigger-editor-action-btn"
                      >
                        {eventTestLoading ? (
                          <>
                            <Loader2 size={14} className="loading-spinner" />
                            {t('triggerPanel.editor.eventBus.testing')}
                          </>
                        ) : (
                          t('triggerPanel.editor.eventBus.testButton')
                        )}
                      </button>
                    </div>
                  </div>
                  {eventTestMessage && (
                    <div className={`${eventTestStatus === 'error' ? 'error-box' : 'success-box'} text-xs`}>
                      {eventTestMessage}
                    </div>
                  )}
                </section>
              )}

              {isWebhook && (
                <section className="trigger-editor-section">
                  <h3 className="trigger-editor-section-title">{t('triggerPanel.editor.sections.webhook')}</h3>
                  <div className="field trigger-editor-webhook-endpoint">
                    <label className="field-label">{t('triggerPanel.editor.fields.webhookUrl')}</label>
                    <div className="trigger-editor-inline-split">
                      <input
                        type="text"
                        value={resolvedWebhookEndpoint}
                        readOnly
                        className="input-sm font-mono trigger-editor-inline-split-input"
                        placeholder={t('triggerPanel.editor.placeholders.webhookUrl')}
                      />
                      <button
                        type="button"
                        className="btn-secondary text-xs trigger-editor-inline-split-action"
                        onClick={handleCopyWebhookEndpoint}
                        disabled={!resolvedWebhookEndpoint}
                      >
                        {t('triggerPanel.editor.webhook.copyButton')}
                      </button>
                    </div>
                    <div className="trigger-editor-field-helper">
                      {webhookInfoLoading
                        ? t('triggerPanel.editor.webhook.loadingInfo')
                        : t('triggerPanel.editor.webhook.urlHint')}
                    </div>
                  </div>

                  <div className="trigger-editor-grid">
                    <div className="field">
                      <label className="field-label">{t('triggerPanel.editor.fields.webhookSecret')}</label>
                      <input
                        type="password"
                        value={form.secret}
                        onChange={(event: ChangeEvent<HTMLInputElement>) => handleChange('secret', event.target.value)}
                        placeholder={t('triggerPanel.editor.placeholders.webhookSecret')}
                        className="input-sm font-mono"
                      />
                    </div>
                    <div className="field">
                      <label className="field-label">{t('triggerPanel.editor.fields.signatureHeader')}</label>
                      <input
                        type="text"
                        value={form.signature_header}
                        onChange={(event: ChangeEvent<HTMLInputElement>) =>
                          handleChange('signature_header', event.target.value)
                        }
                        placeholder="X-Webhook-Signature"
                        className="input-sm font-mono"
                      />
                    </div>
                    <div className="field">
                      <label className="field-label">{t('triggerPanel.editor.fields.signatureAlgorithm')}</label>
                      <select
                        value={form.signature_algorithm}
                        onChange={(event: ChangeEvent<HTMLSelectElement>) =>
                          handleChange('signature_algorithm', event.target.value)
                        }
                        className="select-sm"
                      >
                        <option value="sha256">sha256</option>
                        <option value="sha1">sha1</option>
                      </select>
                    </div>
                  </div>

                  <div className="field trigger-editor-webhook-example">
                    <label className="field-label">{t('triggerPanel.editor.webhook.curlExample')}</label>
                    <pre className="trigger-payload-pre trigger-editor-code-block whitespace-pre-wrap">{webhookCurlExample}</pre>
                  </div>
                  <div className="trigger-editor-action-row">
                    <button
                      type="button"
                      onClick={handleTestWebhook}
                      disabled={webhookTestLoading || !canRun}
                      title={canRun ? undefined : t('triggerPanel.gate.blocked')}
                      className="btn-secondary text-xs trigger-editor-action-btn"
                    >
                      {webhookTestLoading ? (
                        <>
                          <Loader2 size={14} className="loading-spinner" />
                          {t('triggerPanel.editor.webhook.testing')}
                        </>
                      ) : (
                        t('triggerPanel.editor.webhook.testButton')
                      )}
                    </button>
                  </div>
                  {webhookTestMessage && (
                    <div className={`${webhookTestStatus === 'error' ? 'error-box' : 'success-box'} text-xs`}>
                      {webhookTestMessage}
                    </div>
                  )}
                </section>
              )}

                <section className="trigger-editor-section">
                  <h3 className="trigger-editor-section-title">{t('triggerPanel.editor.sections.inputPayload')}</h3>
                  <div className="trigger-editor-mode-switch trigger-editor-segmented">
                    <button
                      type="button"
                      className={`text-xs ${payloadEditorMode === 'chat' ? 'btn-primary' : 'btn-secondary'}`}
                      onClick={() => handlePayloadModeChange('chat')}
                    >
                      {t('triggerPanel.editor.payload.mode.chat')}
                    </button>
                    <button
                      type="button"
                      className={`text-xs ${payloadEditorMode === 'json' ? 'btn-primary' : 'btn-secondary'}`}
                      onClick={() => handlePayloadModeChange('json')}
                    >
                      {t('triggerPanel.editor.payload.mode.json')}
                    </button>
                  </div>

                  {payloadEditorMode === 'chat' ? (
                    <>
                      <div className="field">
                        <div className="trigger-editor-field-header">
                          <label className="field-label !mb-0">{t('triggerPanel.editor.payload.messageLabel')}</label>
                          <ExpandEditorButton
                            onClick={() => setPayloadMessageExpanded(true)}
                            title={t('common.expandEditor')}
                          />
                        </div>
                        <textarea
                          value={payloadComposer.userInput}
                          onChange={(event: ChangeEvent<HTMLTextAreaElement>) => {
                            setPayloadAttachmentError(null)
                            updatePayloadComposer((prev) => ({ ...prev, userInput: event.target.value }))
                          }}
                          rows={4}
                          placeholder={t('triggerPanel.editor.payload.messagePlaceholder')}
                          className="input-sm trigger-editor-message-input"
                        />
                      </div>

                      <div className="trigger-editor-grid trigger-editor-composer-grid">
                        <div className="field">
                          <label className="field-label">{t('triggerPanel.editor.payload.inputTypeLabel')}</label>
                          <input
                            type="text"
                            value={payloadComposer.inputType}
                            onChange={(event: ChangeEvent<HTMLInputElement>) => {
                              setPayloadAttachmentError(null)
                              updatePayloadComposer((prev) => ({ ...prev, inputType: event.target.value }))
                            }}
                            list="trigger-payload-input-type-options"
                            placeholder={t('triggerPanel.editor.payload.inputTypePlaceholder')}
                            className="input-sm font-mono"
                          />
                          <datalist id="trigger-payload-input-type-options">
                            {TRIGGER_INPUT_TYPE_SUGGESTIONS.map((option) => (
                              <option key={option} value={option} />
                            ))}
                          </datalist>
                          <div className="trigger-editor-field-helper">{t('triggerPanel.editor.payload.inputTypeHint')}</div>
                        </div>

                        <div className="field">
                          <label className="field-label">{t('triggerPanel.editor.payload.attachmentsLabel')}</label>
                          <input
                            ref={attachmentInputRef}
                            type="file"
                            multiple
                            className="hidden"
                            onChange={handlePayloadAttachmentSelect}
                          />
                          <button
                            type="button"
                            className="btn-secondary text-xs w-full justify-center trigger-editor-attachment-trigger"
                            onClick={() => attachmentInputRef.current?.click()}
                          >
                            <Paperclip size={13} />
                            {t('triggerPanel.editor.payload.addAttachmentButton')}
                          </button>
                          <div className="trigger-editor-field-helper">{t('triggerPanel.editor.payload.attachmentsHint')}</div>
                        </div>
                      </div>

                      {payloadComposer.attachments.length > 0 ? (
                        <div className="trigger-editor-attachment-list">
                          {payloadComposer.attachments.map((attachment, index) => {
                            const attachmentName =
                              typeof attachment.filename === 'string' && attachment.filename.trim().length > 0
                                ? attachment.filename
                                : t('triggerPanel.editor.payload.attachmentNameFallback', { index: index + 1 })
                            const attachmentMime = typeof attachment.mime === 'string' ? attachment.mime : ''
                            const isImageAttachment =
                              attachmentMime.startsWith('image/') || String(attachment.type || '').startsWith('image')

                            return (
                              <div key={`${attachmentName}-${index}`} className="trigger-editor-attachment-chip">
                                {isImageAttachment ? (
                                  <Image size={12} className="text-ide-accent" />
                                ) : (
                                  <FileText size={12} className="text-ide-muted" />
                                )}
                                <div className="trigger-editor-attachment-copy">
                                  <div className="trigger-editor-attachment-name">{attachmentName}</div>
                                  {attachmentMime && (
                                    <div className="trigger-editor-attachment-meta">{attachmentMime}</div>
                                  )}
                                </div>
                                <button
                                  type="button"
                                  className="trigger-editor-attachment-remove"
                                  onClick={() => removePayloadAttachment(index)}
                                  aria-label={t('triggerPanel.editor.payload.removeAttachment')}
                                >
                                  <X size={12} />
                                </button>
                              </div>
                            )
                          })}
                        </div>
                      ) : (
                        <div className="trigger-editor-empty-note">{t('triggerPanel.editor.payload.emptyAttachments')}</div>
                      )}

                      {payloadAttachmentError && <div className="error-box text-xs">{payloadAttachmentError}</div>}

                      {payloadExtraCount > 0 && (
                        <div className="trigger-editor-note-block">
                          <div className="trigger-editor-field-helper">
                            {t('triggerPanel.editor.payload.extraPreservedHint', { count: payloadExtraCount })}
                          </div>
                          <pre className="trigger-payload-pre trigger-editor-code-block">{JSON.stringify(payloadComposer.extra, null, 2)}</pre>
                        </div>
                      )}

                      <div className="trigger-editor-field-helper">{t('triggerPanel.editor.payload.chatHint')}</div>
                    </>
                  ) : (
                    <div className="field">
                      <div className="trigger-editor-field-header">
                        <label className="field-label !mb-0">{t('triggerPanel.editor.fields.payloadJson')}</label>
                        <ExpandEditorButton
                          onClick={() => setPayloadJsonExpanded(true)}
                          title={t('common.expandEditor')}
                        />
                      </div>
                      <textarea
                        value={form.input_payload_text}
                        onChange={handlePayloadJsonChange}
                        rows={8}
                        placeholder="{}"
                        className="input-sm font-mono text-xs trigger-editor-code-textarea"
                      />
                      <div className="trigger-editor-field-helper">{t('triggerPanel.editor.payloadHint')}</div>
                      {payloadJsonParseFailed && (
                        <div className="error-box text-xs">{t('triggerPanel.validation.inputPayloadJsonInvalid')}</div>
                      )}
                    </div>
                  )}
                </section>
              </>
            ) : (
            <section className="trigger-editor-section">
              <h3 className="trigger-editor-section-title">{t('triggerPanel.editor.raw.title')}</h3>
              <div className="field">
                <div className="trigger-editor-field-header">
                  <label className="field-label !mb-0">{t('triggerPanel.editor.raw.label')}</label>
                  <ExpandEditorButton
                    onClick={() => setRawDefinitionExpanded(true)}
                    title={t('common.expandEditor')}
                  />
                </div>
                <textarea
                  value={rawDefinitionText}
                  onChange={(event: ChangeEvent<HTMLTextAreaElement>) => {
                    setRawDefinitionText(event.target.value)
                    setRawParseError(null)
                  }}
                  rows={18}
                  className="input-sm font-mono text-xs trigger-editor-code-textarea"
                />
                <div className="trigger-editor-field-helper">{t('triggerPanel.editor.raw.hint')}</div>
              </div>
            </section>
          )}

          <ExpandedEditorModal
            open={payloadMessageExpanded}
            onClose={() => setPayloadMessageExpanded(false)}
            title={t('triggerPanel.editor.payload.messageLabel')}
            subtitle={t('triggerPanel.editor.payload.messagePlaceholder')}
            closeLabel={t('common.close')}
          >
            <MarkdownStudio
              value={payloadComposer.userInput}
              onChange={(value) => {
                setPayloadAttachmentError(null)
                updatePayloadComposer((prev) => ({ ...prev, userInput: value }))
              }}
              placeholder={t('triggerPanel.editor.payload.messagePlaceholder')}
              initialMode="live"
              allowPreviewQuickEdit
              minHeight={520}
              className="h-full min-h-0 markdown-studio-editor markdown-studio-editor--expanded"
            />
          </ExpandedEditorModal>

          <ExpandedEditorModal
            open={payloadJsonExpanded}
            onClose={() => setPayloadJsonExpanded(false)}
            title={t('triggerPanel.editor.fields.payloadJson')}
            subtitle={t('triggerPanel.editor.payloadHint')}
            closeLabel={t('common.close')}
          >
            <textarea
              value={form.input_payload_text}
              onChange={handlePayloadJsonChange}
              rows={22}
              className="input trigger-editor-expanded-textarea h-full min-h-[420px] resize-none font-mono text-sm leading-relaxed"
            />
          </ExpandedEditorModal>

          <ExpandedEditorModal
            open={rawDefinitionExpanded}
            onClose={() => setRawDefinitionExpanded(false)}
            title={t('triggerPanel.editor.raw.label')}
            subtitle={t('triggerPanel.editor.raw.hint')}
            closeLabel={t('common.close')}
          >
            <textarea
              value={rawDefinitionText}
              onChange={(event: ChangeEvent<HTMLTextAreaElement>) => {
                setRawDefinitionText(event.target.value)
                setRawParseError(null)
              }}
              rows={24}
              className="input trigger-editor-expanded-textarea h-full min-h-[420px] resize-none font-mono text-sm leading-relaxed"
            />
          </ExpandedEditorModal>
        </div>

        <div className="trigger-editor-footer">
          <button onClick={onClose} className="btn-secondary trigger-editor-footer-btn" disabled={isSubmitting}>
            {t('common.cancel')}
          </button>
          <button onClick={handleSave} disabled={saveDisabled} className="btn-primary trigger-editor-footer-btn trigger-editor-footer-btn--primary">
            {isSubmitting ? (
              <>
                <Loader2 size={14} className="loading-spinner" />
                {t('triggerPanel.editor.saving')}
              </>
            ) : (
              t('common.save')
            )}
          </button>
        </div>
      </div>
    </div>
  )

  if (typeof document === 'undefined' || !document.body) {
    return modalContent
  }

  return createPortal(modalContent, document.body)
}

export default TriggerPanel

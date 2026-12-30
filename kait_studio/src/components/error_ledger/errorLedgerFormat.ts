import type { TranslationKey } from '../../locales'
import type { ErrorLedgerGroup } from '../../api/errorLedger.contract'

type Translate = (key: TranslationKey, params?: Record<string, string | number>) => string

/** Status -> chip label. Explicit map so the i18n key checker can see the keys. */
const STATUS_LABEL_KEYS: Record<string, TranslationKey> = {
  new: 'errorLedger.status.new',
  acknowledged: 'errorLedger.status.acknowledged',
  recurred_after_ack: 'errorLedger.status.recurred',
}

const SEVERITY_LABEL_KEYS: Record<string, TranslationKey> = {
  blocking: 'errorLedger.severity.blocking',
  degraded: 'errorLedger.severity.degraded',
  watch: 'errorLedger.severity.watch',
  benign: 'errorLedger.severity.benign',
}

const FAULT_LABEL_KEYS: Record<string, TranslationKey> = {
  ours: 'errorLedger.fault.ours',
  provider: 'errorLedger.fault.provider',
  user: 'errorLedger.fault.user',
  unknown: 'errorLedger.fault.unknown',
}

const CONFIDENCE_LABEL_KEYS: Record<string, TranslationKey> = {
  confirmed: 'errorLedger.confidence.confirmed',
  heuristic: 'errorLedger.confidence.heuristic',
}

export function statusLabel(status: string, t: Translate): string {
  const key = STATUS_LABEL_KEYS[status]
  return key ? t(key) : status
}

export function severityLabel(severity: string, t: Translate): string {
  const key = SEVERITY_LABEL_KEYS[severity]
  return key ? t(key) : severity
}

export function faultLabel(fault: string, t: Translate): string {
  const key = FAULT_LABEL_KEYS[fault]
  return key ? t(key) : fault
}

export function confidenceLabel(confidence: string, t: Translate): string {
  const key = CONFIDENCE_LABEL_KEYS[confidence]
  return key ? t(key) : confidence
}

/** `new` is neutral, `acknowledged` is calm, `recurred_after_ack` is the alarm. */
export function statusTone(status: string): 'neutral' | 'acked' | 'recurred' {
  if (status === 'recurred_after_ack') return 'recurred'
  if (status === 'acknowledged') return 'acked'
  return 'neutral'
}

export function relativeTime(iso: string, t: Translate, now: number = Date.now()): string {
  const parsed = Date.parse(iso)
  if (Number.isNaN(parsed)) return iso
  const seconds = Math.max(0, Math.round((now - parsed) / 1000))
  if (seconds < 60) return t('errorLedger.time.justNow')
  const minutes = Math.round(seconds / 60)
  if (minutes < 60) return t('errorLedger.time.minutesAgo', { count: minutes })
  const hours = Math.round(minutes / 60)
  if (hours < 24) return t('errorLedger.time.hoursAgo', { count: hours })
  return t('errorLedger.time.daysAgo', { count: Math.round(hours / 24) })
}

export function absoluteTime(iso: string, locale: string): string {
  const parsed = Date.parse(iso)
  if (Number.isNaN(parsed)) return iso
  return new Date(parsed).toLocaleString(locale)
}

/**
 * The one-line "who else felt this" summary.
 *
 * Zero-valued dimensions are omitted rather than printed as `0`: the trace rows
 * often carry no session or instance id at all, and a printed zero reads as
 * "nothing was affected" when it actually means "not recorded".
 */
export function reachSummary(group: ErrorLedgerGroup, t: Translate): string {
  const parts: string[] = []
  if (group.affected_executions > 0) {
    parts.push(t('errorLedger.reach.executions', { count: group.affected_executions }))
  }
  if (group.affected_sessions > 0) {
    parts.push(t('errorLedger.reach.sessions', { count: group.affected_sessions }))
  }
  if (group.affected_ai_instances > 0) {
    parts.push(t('errorLedger.reach.aiInstances', { count: group.affected_ai_instances }))
  }
  return parts.join(' · ')
}

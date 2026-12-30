import type { Locale, TranslationKey } from '../../../../locales'
import type { Session } from '../types'

export type SessionGroupId = 'pinned' | 'today' | 'recent' | 'older' | 'other'

export const SESSION_GROUP_ORDER: readonly SessionGroupId[] = [
  'pinned',
  'today',
  'recent',
  'older',
  'other',
]

export const SESSION_GROUP_LABEL_KEYS: Record<SessionGroupId, TranslationKey> = {
  pinned: 'chatMini.conversationHub.groups.pinned',
  today: 'chatMini.conversationHub.groups.today',
  recent: 'chatMini.conversationHub.groups.recent',
  older: 'chatMini.conversationHub.groups.older',
  other: 'chatMini.conversationHub.groups.other',
}

export interface SessionGroupBucket {
  id: SessionGroupId
  sessions: Session[]
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function parseSessionDate(value: unknown): Date | null {
  const normalized = normalizeText(value)
  if (!normalized) return null
  const parsed = new Date(normalized)
  return Number.isNaN(parsed.getTime()) ? null : parsed
}

export function resolveSessionDate(session: Session): Date | null {
  return parseSessionDate(session.updated_at) || parseSessionDate(session.created_at)
}

export function compareSessions(left: Session, right: Session): number {
  const leftDate = resolveSessionDate(left)
  const rightDate = resolveSessionDate(right)

  if (leftDate && rightDate && leftDate.getTime() !== rightDate.getTime()) {
    return rightDate.getTime() - leftDate.getTime()
  }
  if (rightDate && !leftDate) return 1
  if (leftDate && !rightDate) return -1

  return (normalizeText(left.name) || left.session_id).localeCompare(
    normalizeText(right.name) || right.session_id
  )
}

export function resolveSessionGroupId(timestamp: Date | null, now: Date): SessionGroupId {
  if (!timestamp) return 'other'
  const diffMs = now.getTime() - timestamp.getTime()
  const diffDays = Math.floor(diffMs / (1000 * 60 * 60 * 24))
  if (diffDays <= 0) return 'today'
  if (diffDays < 7) return 'recent'
  return 'older'
}

export function buildSessionGroups(sessions: Session[], now: Date): SessionGroupBucket[] {
  const bucketed: Record<SessionGroupId, Session[]> = {
    pinned: [],
    today: [],
    recent: [],
    older: [],
    other: [],
  }

  sessions.forEach((session) => {
    if (session.is_pinned) {
      bucketed.pinned.push(session)
      return
    }
    bucketed[resolveSessionGroupId(resolveSessionDate(session), now)].push(session)
  })

  return SESSION_GROUP_ORDER
    .map((id) => ({ id, sessions: bucketed[id].sort(compareSessions) }))
    .filter((group) => group.sessions.length > 0)
}

function getDateLocale(locale: Locale): string {
  return locale === 'en' ? 'en-US' : 'ko-KR'
}

const relativeTimeFormatterCache = new Map<Locale, Intl.RelativeTimeFormat>()
const absoluteTimeFormatterCache = new Map<Locale, Intl.DateTimeFormat>()

function getRelativeTimeFormatter(locale: Locale): Intl.RelativeTimeFormat {
  const cached = relativeTimeFormatterCache.get(locale)
  if (cached) return cached
  const formatter = new Intl.RelativeTimeFormat(getDateLocale(locale), {
    numeric: 'auto',
    style: 'short',
  })
  relativeTimeFormatterCache.set(locale, formatter)
  return formatter
}

function getAbsoluteTimeFormatter(locale: Locale): Intl.DateTimeFormat {
  const cached = absoluteTimeFormatterCache.get(locale)
  if (cached) return cached
  const formatter = new Intl.DateTimeFormat(getDateLocale(locale), {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  })
  absoluteTimeFormatterCache.set(locale, formatter)
  return formatter
}

export function formatRelativeSessionTime(
  locale: Locale,
  timestamp: Date | null,
  nowTimestamp: number,
  fallbackNowLabel: string
): string | null {
  if (!timestamp) return null

  const diffMs = timestamp.getTime() - nowTimestamp
  const diffSeconds = Math.round(diffMs / 1000)
  const absSeconds = Math.abs(diffSeconds)

  if (absSeconds < 60) return fallbackNowLabel

  const formatter = getRelativeTimeFormatter(locale)
  const absMinutes = Math.abs(diffSeconds / 60)
  if (absMinutes < 60) return formatter.format(Math.round(diffSeconds / 60), 'minute')
  const absHours = Math.abs(diffSeconds / (60 * 60))
  if (absHours < 24) return formatter.format(Math.round(diffSeconds / (60 * 60)), 'hour')
  const absDays = Math.abs(diffSeconds / (60 * 60 * 24))
  if (absDays < 7) return formatter.format(Math.round(diffSeconds / (60 * 60 * 24)), 'day')
  if (absDays < 30) return formatter.format(Math.round(diffSeconds / (60 * 60 * 24 * 7)), 'week')
  if (absDays < 365) return formatter.format(Math.round(diffSeconds / (60 * 60 * 24 * 30)), 'month')
  return formatter.format(Math.round(diffSeconds / (60 * 60 * 24 * 365)), 'year')
}

export function formatAbsoluteSessionTime(locale: Locale, timestamp: Date | null): string | null {
  if (!timestamp) return null
  return getAbsoluteTimeFormatter(locale).format(timestamp)
}

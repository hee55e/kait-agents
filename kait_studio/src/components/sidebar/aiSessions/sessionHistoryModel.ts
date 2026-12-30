import type { CSSProperties } from 'react'

import type { Locale, TranslationKey } from '../../../locales'
import type { Session } from '../../chat/core/types'
import { resolveSessionDisplayMessageCount } from '../../chat/utils/sessionMessageCount'

export type SessionGroupId = 'pinned' | 'today' | 'recent' | 'older' | 'other'

export interface SessionRenderItem {
  session: Session
  sessionId: string
  title: string
  isPinned: boolean
  sessionDate: Date | null
  sortTimestamp: number | null
  displayMessageCount: number | null
  summary: string
  runtimeActive: boolean
  searchText: string
}

export type SessionRenderItemCache = Map<string, SessionRenderItem>

export interface SessionGroup {
  id: SessionGroupId
  sessions: SessionRenderItem[]
}

export interface CurrentAIContext {
  ai_instance_id?: string | null
  name?: unknown
  category?: unknown
  profile_image_url?: unknown
}

export const SESSION_LIST_PAGE_SIZE = 30
export const SESSION_LIST_REQUEST_LIMIT = SESSION_LIST_PAGE_SIZE + 1

export const TITLE_CLAMP_STYLE: CSSProperties = {
  display: '-webkit-box',
  WebkitLineClamp: 2,
  WebkitBoxOrient: 'vertical',
  overflow: 'hidden',
}

export const SUMMARY_CLAMP_STYLE: CSSProperties = {
  display: '-webkit-box',
  WebkitLineClamp: 2,
  WebkitBoxOrient: 'vertical',
  overflow: 'hidden',
}

export const SESSION_ROW_CONTAIN_STYLE: CSSProperties = {
  contentVisibility: 'auto',
  containIntrinsicSize: '48px',
}

export const GROUP_LABEL_KEYS: Record<SessionGroupId, TranslationKey> = {
  pinned: 'chatMini.conversationHub.groups.pinned',
  today: 'chatMini.conversationHub.groups.today',
  recent: 'chatMini.conversationHub.groups.recent',
  older: 'chatMini.conversationHub.groups.older',
  other: 'chatMini.conversationHub.groups.other',
}

export function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

export function getDateLocale(locale: Locale): string {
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

function resolveSessionGroupId(timestamp: Date | null, now: Date): SessionGroupId {
  if (!timestamp) return 'other'
  const diffMs = now.getTime() - timestamp.getTime()
  const diffDays = Math.floor(diffMs / (1000 * 60 * 60 * 24))
  if (diffDays <= 0) return 'today'
  if (diffDays < 7) return 'recent'
  return 'older'
}

export function compareSessionRenderItems(left: SessionRenderItem, right: SessionRenderItem): number {
  if (left.isPinned !== right.isPinned) return left.isPinned ? -1 : 1
  if (
    left.sortTimestamp !== null
    && right.sortTimestamp !== null
    && left.sortTimestamp !== right.sortTimestamp
  ) {
    return right.sortTimestamp - left.sortTimestamp
  }
  if (right.sortTimestamp !== null && left.sortTimestamp === null) return 1
  if (left.sortTimestamp !== null && right.sortTimestamp === null) return -1
  return (left.title || left.sessionId).localeCompare(right.title || right.sessionId)
}

export function buildSessionGroups(sessions: SessionRenderItem[], now: Date): SessionGroup[] {
  const bucketed: Record<SessionGroupId, SessionRenderItem[]> = {
    pinned: [],
    today: [],
    recent: [],
    older: [],
    other: [],
  }

  sessions.forEach((session) => {
    if (session.isPinned) {
      bucketed.pinned.push(session)
      return
    }
    bucketed[resolveSessionGroupId(session.sessionDate, now)].push(session)
  })

  return (['pinned', 'today', 'recent', 'older', 'other'] as const)
    .map((id) => ({
      id,
      sessions: bucketed[id].sort(compareSessionRenderItems),
    }))
    .filter((group) => group.sessions.length > 0)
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

  const formatter = getRelativeTimeFormatter(locale)
  if (absSeconds < 60) return fallbackNowLabel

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

function buildSessionSearchText(session: Session): string {
  return [
    session.name,
    session.summary,
    session.session_id,
    session.ai_instance_id,
    (session as { preview?: unknown }).preview,
  ]
    .map((value) => normalizeText(value).toLowerCase())
    .filter(Boolean)
    .join(' ')
}

export function sessionRenderItemMatchesQuery(item: SessionRenderItem, query: string): boolean {
  return !query || item.searchText.includes(query)
}

function isRuntimeActiveSession(session: Session): boolean {
  const activeCount = (session as { runtime_active_count?: unknown }).runtime_active_count
  if (typeof activeCount === 'number' && activeCount > 0) return true
  const status = normalizeText((session as { execution_status?: unknown }).execution_status).toLowerCase()
  return status === 'queued' || status === 'streaming' || status === 'hitl'
}

function resolveSessionTitle(session: Session, fallback: string): string {
  return normalizeText(session.name) || fallback
}

function resolveSessionSummary(session: Session): string {
  return normalizeText(session.summary) || normalizeText((session as { preview?: unknown }).preview)
}

function isSameDate(left: Date | null, right: Date | null): boolean {
  return left?.getTime() === right?.getTime()
}

function canReuseSessionRenderItem(
  previous: SessionRenderItem,
  next: SessionRenderItem
): boolean {
  return previous.session === next.session
    && previous.sessionId === next.sessionId
    && previous.title === next.title
    && previous.isPinned === next.isPinned
    && isSameDate(previous.sessionDate, next.sessionDate)
    && previous.sortTimestamp === next.sortTimestamp
    && previous.displayMessageCount === next.displayMessageCount
    && previous.summary === next.summary
    && previous.runtimeActive === next.runtimeActive
    && previous.searchText === next.searchText
}

export function toSessionRenderItem(session: Session, fallbackTitle: string): SessionRenderItem {
  const sessionDate = resolveSessionDate(session)
  return {
    session,
    sessionId: normalizeText(session.session_id),
    title: resolveSessionTitle(session, fallbackTitle),
    isPinned: Boolean(session.is_pinned),
    sessionDate,
    sortTimestamp: sessionDate ? sessionDate.getTime() : null,
    displayMessageCount: resolveSessionDisplayMessageCount(session),
    summary: resolveSessionSummary(session),
    runtimeActive: isRuntimeActiveSession(session),
    searchText: buildSessionSearchText(session),
  }
}


export function reconcileSessionRenderItems(
  sessions: Session[],
  fallbackTitle: string,
  previousItems: SessionRenderItemCache
): { items: SessionRenderItem[]; cache: SessionRenderItemCache } {
  const nextCache: SessionRenderItemCache = new Map()
  const items = sessions.map((session) => {
    const nextItem = toSessionRenderItem(session, fallbackTitle)
    const previousItem = previousItems.get(nextItem.sessionId)
    const resolvedItem = previousItem && canReuseSessionRenderItem(previousItem, nextItem)
      ? previousItem
      : nextItem
    if (resolvedItem.sessionId) nextCache.set(resolvedItem.sessionId, resolvedItem)
    return resolvedItem
  })

  return { items, cache: nextCache }
}

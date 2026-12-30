import type { ViewportAppSummary } from '../../../api/uiRuntime.contract'

export type AppHubScope = 'all' | 'recent' | 'open'
export type AppSavedAtDescriptor =
  | { kind: 'unknown' }
  | { kind: 'just-now' }
  | { kind: 'relative'; unit: 'minute' | 'hour' | 'day'; count: number }
  | { kind: 'absolute'; timestamp: number }

export const APP_HUB_RECENT_WINDOW_MS = 30 * 24 * 60 * 60 * 1000

interface FilterViewportAppsOptions {
  query: string
  scope: AppHubScope
  type: string
  openAppIds: ReadonlySet<string>
  now?: number
}

function parseTimestamp(value: string | null | undefined): number {
  if (!value) return 0
  const timestamp = Date.parse(value)
  return Number.isFinite(timestamp) ? timestamp : 0
}

export function getViewportAppTimestamp(app: ViewportAppSummary): number {
  return parseTimestamp(app.persisted_at) || parseTimestamp(app.created_at)
}

export function sortViewportAppsByRecent(apps: readonly ViewportAppSummary[]): ViewportAppSummary[] {
  return [...apps].sort((left, right) => {
    const timeDifference = getViewportAppTimestamp(right) - getViewportAppTimestamp(left)
    if (timeDifference !== 0) return timeDifference

    const titleDifference = left.title.localeCompare(right.title, 'ko-KR')
    if (titleDifference !== 0) return titleDifference
    return left.app_id.localeCompare(right.app_id)
  })
}

export function filterViewportApps(
  apps: readonly ViewportAppSummary[],
  { query, scope, type, openAppIds, now = Date.now() }: FilterViewportAppsOptions,
): ViewportAppSummary[] {
  const normalizedQuery = query.trim().toLowerCase()
  const normalizedType = type.trim().toLowerCase()
  const recentThreshold = now - APP_HUB_RECENT_WINDOW_MS

  return sortViewportAppsByRecent(apps).filter((app) => {
    if (normalizedQuery) {
      const searchableText = `${app.title} ${app.app_id} ${app.type}`.toLowerCase()
      if (!searchableText.includes(normalizedQuery)) return false
    }

    if (normalizedType && normalizedType !== 'all' && app.type.toLowerCase() !== normalizedType) {
      return false
    }

    if (scope === 'open' && !openAppIds.has(app.app_id)) return false
    if (scope === 'recent' && getViewportAppTimestamp(app) < recentThreshold) return false
    return true
  })
}

export function getViewportAppTypes(apps: readonly ViewportAppSummary[]): string[] {
  return Array.from(new Set(apps.map((app) => app.type.trim()).filter(Boolean)))
    .sort((left, right) => left.localeCompare(right, 'en'))
}

export function resolveViewportAppLabel(type: string): string {
  const normalizedType = type.toLowerCase()
  if (normalizedType === 'react') return 'React'
  if (normalizedType === 'html') return 'HTML'
  if (normalizedType === 'svg') return 'SVG'
  if (normalizedType === 'mermaid') return 'Mermaid'
  if (normalizedType === 'code') return 'Code'
  return type || 'App'
}

export function getViewportAppSavedAtDescriptor(
  app: ViewportAppSummary,
  now = Date.now(),
): AppSavedAtDescriptor {
  const timestamp = getViewportAppTimestamp(app)
  if (!timestamp) return { kind: 'unknown' }

  const elapsedMs = Math.max(0, now - timestamp)
  const minute = 60 * 1000
  const hour = 60 * minute
  const day = 24 * hour

  if (elapsedMs < minute) return { kind: 'just-now' }
  if (elapsedMs < hour) return { kind: 'relative', unit: 'minute', count: Math.floor(elapsedMs / minute) }
  if (elapsedMs < day) return { kind: 'relative', unit: 'hour', count: Math.floor(elapsedMs / hour) }
  if (elapsedMs < 7 * day) return { kind: 'relative', unit: 'day', count: Math.floor(elapsedMs / day) }
  return { kind: 'absolute', timestamp }
}

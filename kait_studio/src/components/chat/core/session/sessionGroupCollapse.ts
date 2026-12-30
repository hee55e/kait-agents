import { useCallback, useSyncExternalStore } from 'react'

export type SessionGroupCollapseId = 'pinned' | 'today' | 'recent' | 'older' | 'other'

export type SessionGroupCollapsedState = Partial<Record<SessionGroupCollapseId, boolean>>

const SESSION_GROUP_COLLAPSED_STORAGE_KEY = 'kait_session_group_collapsed_v1'
const SESSION_GROUP_COLLAPSE_IDS: readonly SessionGroupCollapseId[] = [
  'pinned',
  'today',
  'recent',
  'older',
  'other',
]

function readStoredCollapsedGroups(): SessionGroupCollapsedState {
  try {
    const raw = localStorage.getItem(SESSION_GROUP_COLLAPSED_STORAGE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
    const source = parsed as Record<string, unknown>
    return SESSION_GROUP_COLLAPSE_IDS.reduce<SessionGroupCollapsedState>((acc, id) => {
      if (typeof source[id] === 'boolean') acc[id] = source[id] as boolean
      return acc
    }, {})
  } catch {
    return {}
  }
}

let collapsedSnapshot: SessionGroupCollapsedState = readStoredCollapsedGroups()
const listeners = new Set<() => void>()

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

function getSnapshot(): SessionGroupCollapsedState {
  return collapsedSnapshot
}

function persistCollapsedGroups(next: SessionGroupCollapsedState): void {
  collapsedSnapshot = next
  try {
    localStorage.setItem(SESSION_GROUP_COLLAPSED_STORAGE_KEY, JSON.stringify(next))
  } catch {
    // ignore storage write errors
  }
  listeners.forEach((listener) => listener())
}

/** Re-reads the persisted state; used by tests after clearing localStorage. */
export function resetSessionGroupCollapseState(): void {
  collapsedSnapshot = readStoredCollapsedGroups()
  listeners.forEach((listener) => listener())
}

/**
 * Session list group headers (pinned / today / recent / older / other) collapse
 * like ChatGPT's sidebar sections. Default is expanded; only an explicit
 * collapse is persisted, and every session list surface shares one state.
 */
export function useSessionGroupCollapse() {
  const collapsedGroups = useSyncExternalStore(subscribe, getSnapshot, getSnapshot)

  const isGroupCollapsed = useCallback(
    (groupId: SessionGroupCollapseId) => Boolean(collapsedGroups[groupId]),
    [collapsedGroups],
  )

  const toggleGroup = useCallback((groupId: SessionGroupCollapseId) => {
    persistCollapsedGroups({ ...collapsedSnapshot, [groupId]: !collapsedSnapshot[groupId] })
  }, [])

  return { collapsedGroups, isGroupCollapsed, toggleGroup }
}

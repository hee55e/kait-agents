/**
 * Viewport Store - Instance-based viewport state management
 *
 * Manages multiple viewport instances (tabs) with Keep-Alive pattern.
 * Each instance maintains its own state while preserving it during tab switches.
 *
 * Following Universal Viewport design spec.
 */
import type { StateCreator } from 'zustand'
import { readStoredActiveAuthAccountId } from './authAccountsStorage'
import {
  PUBLIC_QUARANTINED_STUDIO_VIEWPORT_TYPES,
  isStudioViewportType,
  type StudioViewportType,
} from '../types/viewportSlotConvergence'

// ============================================
// Types
// ============================================

export type ViewportType = StudioViewportType

export const LEGACY_QUARANTINED_PUBLIC_VIEWPORT_TYPES = PUBLIC_QUARANTINED_STUDIO_VIEWPORT_TYPES
export type LegacyQuarantinedPublicViewportType = (typeof LEGACY_QUARANTINED_PUBLIC_VIEWPORT_TYPES)[number]

export function isLegacyQuarantinedPublicViewportType(
  value: unknown
): value is LegacyQuarantinedPublicViewportType {
  return typeof value === 'string' && (LEGACY_QUARANTINED_PUBLIC_VIEWPORT_TYPES as readonly string[]).includes(value)
}

export interface ViewportRegistryEntry {
  type: ViewportType
  icon: string
  label: string
  component: string
  allowMultiple: boolean
  requiresBackend: boolean
}

type ViewportTitleMode = 'auto' | 'manual'

export interface ViewportInstanceState {
  viewport_id?: string
  content?: string
  title?: string
  styles?: string
  isStreaming?: boolean
  [key: string]: unknown
}

export interface ViewportInstance {
  id: string
  type: ViewportType
  title: string
  pinned: boolean
  state: ViewportInstanceState
  sessionId: string | null
}

export interface ArtifactUpdateOptions {
  content?: string
  append?: boolean
  title?: string
  styles?: string
  isStreaming?: boolean
}

export interface ViewportState {
  viewportInstances: ViewportInstance[]
  activeViewportId: string
}

export interface ViewportCreateOptions {
  activate?: boolean
  /** Caller already resolved safe file/preview reuse (e.g. excluding a diff snapshot). */
  deduplicateFile?: boolean
}

export interface ViewportActions {
  createViewportInstance: (
    type: string,
    initialState?: ViewportInstanceState | Record<string, unknown>,
    title?: string | null,
    options?: ViewportCreateOptions
  ) => string | null
  activateViewport: (instanceId: string) => void
  closeViewport: (instanceId: string) => boolean
  updateViewportState: (instanceId: string, state: Partial<ViewportInstanceState>) => void
  updateViewportSession: (instanceId: string, sessionId: string | null) => void
  renameViewport: (instanceId: string, newTitle: string) => void
  toggleViewportPin: (instanceId: string) => void
  reorderViewports: (fromIndex: number, toIndex: number) => void
  getActiveViewport: () => ViewportInstance | null
  getViewportById: (instanceId: string) => ViewportInstance | null
  getViewportsByType: (type: ViewportType) => ViewportInstance[]
  findExistingViewport: (type: ViewportType, key: string, value: unknown) => ViewportInstance | null
  findArtifactByViewportId: (viewportId: string) => ViewportInstance | null
  findArtifactByAppId: (appId: string) => ViewportInstance | null
  updateArtifactContent: (viewportId: string, updates: ArtifactUpdateOptions) => boolean
  wasViewportRecentlyClosed: (keys: unknown[]) => boolean
  resetViewportStore: (options?: { persist?: boolean }) => void
  syncViewportPersistenceScope: (accountId: string | null) => void
}

export type ViewportStore = ViewportState & ViewportActions

// ============================================
// Constants
// ============================================

/**
 * VIEW_REGISTRY - Slot type definitions
 * Maps slot types to their renderer components and metadata
 */
export const VIEW_REGISTRY: Record<ViewportType, ViewportRegistryEntry> = {
  graph: {
    type: 'graph',
    icon: 'GitBranch',
    label: 'Graph',
    component: 'GraphCanvas',
    allowMultiple: true,
    requiresBackend: false,
  },
  browser: {
    type: 'browser',
    icon: 'Globe',
    label: 'Browser',
    component: 'BrowserRenderer',
    allowMultiple: true,
    requiresBackend: true,
  },
  file: {
    type: 'file',
    icon: 'FileCode',
    label: 'File',
    component: 'FileRenderer',
    allowMultiple: true,
    requiresBackend: false,
  },
  terminal: {
    type: 'terminal',
    icon: 'Terminal',
    label: 'Terminal',
    component: 'TerminalRenderer',
    allowMultiple: true,
    requiresBackend: true,
  },
  terminal_manager: {
    type: 'terminal_manager',
    icon: 'Terminal',
    label: 'Terminal Manager',
    component: 'TerminalManagerRenderer',
    allowMultiple: false,
    requiresBackend: false,
  },
  preview: {
    type: 'preview',
    icon: 'Image',
    label: 'Preview',
    component: 'PreviewRenderer',
    allowMultiple: true,
    requiresBackend: true,
  },
  app: {
    type: 'app',
    icon: 'Sparkles',
    label: 'App',
    component: 'AppRenderer',  // Unified renderer (single file or directory)
    allowMultiple: true,
    requiresBackend: false,
  },
  corpus: {
    type: 'corpus',
    icon: 'Network',
    label: 'Corpus',
    component: 'CorpusRenderer',
    allowMultiple: true,
    requiresBackend: true,
  },

  board: {
    type: 'board',
    icon: 'Network',
    label: 'Board',
    component: 'NativeBoardRenderer',
    allowMultiple: true,
    requiresBackend: true,
  },
  git_diff_review: {
    type: 'git_diff_review',
    icon: 'GitBranch',
    label: 'Source Control',
    component: 'GitDiffReviewRenderer',
    allowMultiple: true,
    requiresBackend: true,
  },
  chat_session: {
    type: 'chat_session',
    icon: 'MessagesSquare',
    label: 'Chat Session',
    component: 'ChatSessionRenderer',
    allowMultiple: true,
    requiresBackend: false,
  },
  chat_session_debug: {
    type: 'chat_session_debug',
    icon: 'Bug',
    label: 'Chat Session Debug',
    component: 'ChatSessionDebugRenderer',
    allowMultiple: true,
    requiresBackend: false,
  },
}


export const PUBLIC_VIEW_REGISTRY = Object.fromEntries(
  Object.entries(VIEW_REGISTRY).filter(([type]) => !isLegacyQuarantinedPublicViewportType(type))
) as Omit<Record<ViewportType, ViewportRegistryEntry>, LegacyQuarantinedPublicViewportType>

export function isViewportType(value: unknown): value is ViewportType {
  return isStudioViewportType(value)
}

// ============================================
// Helper Functions
// ============================================

/**
 * Generate unique instance ID
 */
const generateInstanceId = (type: ViewportType): string => {
  return `${type}_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`
}

const VIEWPORT_PERSISTENCE_STORAGE_KEY = 'kait-viewport-state-v1'

const VIEWPORT_PERSISTENCE_ACCOUNT_SEGMENT = ':account:'

function resolveViewportPersistenceStorageKey(accountId: string | null): string {
  const normalizedAccountId = typeof accountId === 'string' ? accountId.trim() : ''
  if (normalizedAccountId) {
    return `${VIEWPORT_PERSISTENCE_STORAGE_KEY}${VIEWPORT_PERSISTENCE_ACCOUNT_SEGMENT}${normalizedAccountId}`
  }
  return VIEWPORT_PERSISTENCE_STORAGE_KEY
}

function resolveActiveViewportPersistenceAccountId(): string | null {
  try {
    return readStoredActiveAuthAccountId()
  } catch {
    return null
  }
}

// Dropping a stored account from the device must also drop the tabs it left behind.
export function clearViewportPersistenceForAccount(accountId: string | null): void {
  if (typeof window === 'undefined') return
  const normalizedAccountId = typeof accountId === 'string' ? accountId.trim() : ''
  if (!normalizedAccountId) return
  try {
    window.localStorage.removeItem(resolveViewportPersistenceStorageKey(normalizedAccountId))
  } catch {
    // no-op: persistence is best effort.
  }
}
const VIEWPORT_PERSISTENCE_MAX_CHARS = 1_500_000
const VIEWPORT_PERSIST_DEBOUNCE_MS = 180
const MAIN_GRAPH_INSTANCE_ID = 'main_graph'
const VIEWPORT_PERSIST_UNLOAD_LISTENER_KEY = '__kaitViewportPersistUnloadListenerInstalled'
const RECENTLY_CLOSED_VIEWPORT_TTL_MS = 5_000

const createDefaultMainGraphInstance = (): ViewportInstance => ({
  id: MAIN_GRAPH_INSTANCE_ID,
  type: 'graph',
  title: 'Main Graph',
  pinned: true,
  state: {},
  sessionId: null,
})

const createDefaultViewportState = (): ViewportState => ({
  viewportInstances: [createDefaultMainGraphInstance()],
  activeViewportId: MAIN_GRAPH_INSTANCE_ID,
})

const isRecord = (value: unknown): value is Record<string, unknown> => (
  Boolean(value) && typeof value === 'object' && !Array.isArray(value)
)

const isPlainRecord = (value: unknown): value is Record<string, unknown> => {
  if (!isRecord(value)) return false
  const prototype = Object.getPrototypeOf(value)
  return prototype === Object.prototype || prototype === null
}

function clonePlainValue<T>(value: T): T {
  if (Array.isArray(value)) {
    return value.map((item) => clonePlainValue(item)) as T
  }
  if (isRecord(value)) {
    return Object.fromEntries(
      Object.entries(value).map(([key, nestedValue]) => [key, clonePlainValue(nestedValue)])
    ) as T
  }
  return value
}

function cloneViewportStateValue<T>(value: T): T {
  if (value === null || typeof value !== 'object') return value
  if (typeof globalThis !== 'undefined' && typeof globalThis.structuredClone === 'function') {
    try {
      return globalThis.structuredClone(value)
    } catch {
      // Fall through to plain recursive clone for non-cloneable residue.
    }
  }
  return clonePlainValue(value)
}

function isViewportStateValueEqual(left: unknown, right: unknown): boolean {
  if (Object.is(left, right)) return true

  if (Array.isArray(left) && Array.isArray(right)) {
    if (left.length !== right.length) return false
    for (let index = 0; index < left.length; index += 1) {
      if (!isViewportStateValueEqual(left[index], right[index])) {
        return false
      }
    }
    return true
  }

  if (isPlainRecord(left) && isPlainRecord(right)) {
    const leftKeys = Object.keys(left)
    const rightKeys = Object.keys(right)
    if (leftKeys.length !== rightKeys.length) return false
    for (const key of leftKeys) {
      if (!Object.prototype.hasOwnProperty.call(right, key)) return false
      if (!isViewportStateValueEqual(left[key], right[key])) {
        return false
      }
    }
    return true
  }

  return false
}

function stripBoardDocumentState(state: ViewportInstanceState, type: ViewportType): ViewportInstanceState {
  if (type !== 'board') return state
  const sanitized = { ...state }
  // Board aggregate/revision truth is backend-owned. Persist only identity and
  // bounded renderer preferences; reject common accidental document aliases.
  delete sanitized.board
  delete sanitized.document
  delete sanitized.frames
  delete sanitized.relations
  delete sanitized.attachments
  delete sanitized.revisions
  delete sanitized.current_revision
  delete sanitized.optimistic_board
  return sanitized
}

const normalizePersistedViewportInstanceState = (
  raw: unknown,
  type: ViewportType
): ViewportInstanceState => {
  if (!isRecord(raw)) return {}
  const state: ViewportInstanceState = { ...raw }
  delete state.diffStats
  if (type !== 'app') {
    delete state.content
    delete state.styles
  }
  // chat_context_candidate is a live projection of the currently-open page/file.
  // It must never survive a reload, otherwise the composer's viewport-context
  // subscription chip resurrects a stale "fixed" site (e.g. the last browsed URL)
  // when no viewport is actually presenting it.
  delete state.chat_context_candidate
  return stripBoardDocumentState(state, type)
}

const normalizePersistedViewportInstance = (raw: unknown): ViewportInstance | null => {
  if (!isRecord(raw)) return null
  const id = asNonEmptyString(raw.id)
  const type = raw.type
  const title = asNonEmptyString(raw.title)
  if (!id || !isViewportType(type) || !title) return null
  if (isLegacyQuarantinedPublicViewportType(type)) return null

  const pinned = raw.pinned === true
  const state = normalizePersistedViewportInstanceState(raw.state, type)
  const sessionId = raw.sessionId === null
    ? null
    : asNonEmptyString(raw.sessionId)

  return {
    id,
    type,
    title,
    pinned,
    state,
    sessionId: sessionId ?? null,
  }
}

const ensureMainGraphAndActive = (
  instances: ViewportInstance[],
  activeViewportId: string | null
): ViewportState => {
  const deduped = new Map<string, ViewportInstance>()
  instances.forEach((instance) => {
    if (!instance?.id) return
    deduped.set(instance.id, instance)
  })
  if (!deduped.has(MAIN_GRAPH_INSTANCE_ID)) {
    deduped.set(MAIN_GRAPH_INSTANCE_ID, createDefaultMainGraphInstance())
  }
  const normalizedInstances = Array.from(deduped.values())
  const normalizedActive = asNonEmptyString(activeViewportId)
  const hasActive = normalizedActive
    ? normalizedInstances.some((instance) => instance.id === normalizedActive)
    : false
  return {
    viewportInstances: normalizedInstances,
    activeViewportId: hasActive ? normalizedActive! : normalizedInstances[0].id,
  }
}

const loadPersistedViewportState = (accountId: string | null): ViewportState => {
  if (typeof window === 'undefined') return createDefaultViewportState()
  try {
    if (accountId) {
      // The unscoped key predates account scoping and belongs to an unknown account.
      // Never hand it to whichever account happens to sign in first.
      window.localStorage.removeItem(VIEWPORT_PERSISTENCE_STORAGE_KEY)
    }
    const raw = window.localStorage.getItem(resolveViewportPersistenceStorageKey(accountId))
    if (!raw) return createDefaultViewportState()
    const parsed = JSON.parse(raw) as unknown
    if (!isRecord(parsed)) return createDefaultViewportState()

    const sourceInstances = Array.isArray(parsed.viewportInstances)
      ? parsed.viewportInstances
      : []
    const instances = sourceInstances
      .map(normalizePersistedViewportInstance)
      .filter((instance): instance is ViewportInstance => Boolean(instance))
    const activeViewportId = asNonEmptyString(parsed.activeViewportId)
    return ensureMainGraphAndActive(instances, activeViewportId)
  } catch {
    return createDefaultViewportState()
  }
}

function stripEphemeralInstanceState(instance: ViewportInstance): ViewportInstance {
  const state = { ...instance.state }
  delete state.chat_context_candidate
  if (instance.type !== 'app') {
    delete state.content
    delete state.styles
  }
  return { ...instance, state: stripBoardDocumentState(state, instance.type) }
}

const COMMON_COMPACT_PERSIST_STATE_KEYS = [
  'viewport_id',
  'session_id',
  'title',
  'viewport_title_mode',
  'canvas_node_id',
  'canvas_scope_key',
  'bind_mode',
  'bound_ai_id',
  'bound_ai_name',
  'spatial_mode',
  'authority_profile',
  'authority_owner_kind',
  'semantic_owner_id',
] as const

const COMPACT_PERSIST_STATE_KEYS_BY_TYPE: Record<ViewportType, readonly string[]> = {
  graph: ['graph_title', 'graphTitle', 'graph_name', 'graphName', 'ai_name', 'aiName'],
  browser: [
    'url',
    'current_url',
    'last_opened_url',
    'initial_url',
    'page_title',
    'current_title',
    'session_slot_type',
    'browser_favicon_url',
    'browser_title_mode',
    'browser_last_auto_title',
    'browser_last_title_source',
    'profile_name',
    'incognito',
    'navigation_source',
    'last_opened_at',
  ],
  file: ['filePath', 'file_path', 'path', 'mime_type', 'file_size'],
  terminal: ['mode', 'cwd', 'shell', 'command', 'command_id', 'commandId', 'shell_mode', 'shellMode', 'cols', 'rows'],
  preview: ['filePath', 'file_path', 'path', 'url', 'source_url', 'mime_type', 'media_type', 'file_size', 'file_open_ingress'],
  app: [
    'app_id',
    'mode',
    'content',
    'styles',
    'artifactType',
    'artifact_type',
    'language',
    'isStreaming',
  ],
  corpus: ['processor_id', 'processor_name', 'processorName', 'corpus_name', 'corpusName', 'view_mode'],

  board: ['board_id', 'boardId', 'board_title', 'board_projection', 'initial_view', 'initial_frame_id', 'readonly'],
  git_diff_review: ['selected_repo_id', 'git_repo_id', 'selected_file_path', 'selected_diff_kind', 'last_refresh_at'],
  terminal_manager: ['title'],
  chat_session: [
    'slot_kind',
    'chat_session_id',
    'chat_session_key',
    'relation_kind',
    'parent_chat_session_id',
    'source_message_id',
    'source_turn_id',
    'source_execution_id',
    'source_ticket_id',
    'source_activity_pin_id',
    'source_opened_from',
    'chat_session_title',
    'session_name',
    'chat_session_ai_instance_id',
    'chat_session_ai_name',
    'chat_session_ai_profile_image_url',
    'message_count',
    'status',
    'transcript_mode',
    'hydrate_policy',
    'read_only',
    'prevent_parent_merge',
  ],
  chat_session_debug: [
    'slot_kind',
    'debug_target_chat_session_id',
    'debug_target_chat_session_key',
    'debug_target_viewport_id',
    'debug_target_title',
    'relation_kind',
    'parent_chat_session_id',
    'source_opened_from',
    'source_execution_id',
    'source_ticket_id',
  ],
}

function toCompactPersistedViewportState(instance: ViewportInstance): ViewportInstanceState {
  const sourceState = instance.state || {}
  const keys = new Set<string>([
    ...COMMON_COMPACT_PERSIST_STATE_KEYS,
    ...COMPACT_PERSIST_STATE_KEYS_BY_TYPE[instance.type],
  ])
  const compactState: ViewportInstanceState = {}

  keys.forEach((key) => {
    if (!Object.prototype.hasOwnProperty.call(sourceState, key)) return
    const value = sourceState[key]
    if (value === undefined) return
    compactState[key] = cloneViewportStateValue(value)
  })

  return compactState
}

function serializeViewportStateSnapshot(
  viewportInstances: ViewportInstance[],
  activeViewportId: string
): string | null {
  const fullPayload = JSON.stringify({
    viewportInstances: viewportInstances.map(stripEphemeralInstanceState),
    activeViewportId,
  })
  if (fullPayload.length <= VIEWPORT_PERSISTENCE_MAX_CHARS) {
    return fullPayload
  }

  const compactPayload = JSON.stringify({
    viewportInstances: viewportInstances.map((instance) => ({
      ...instance,
      state: toCompactPersistedViewportState(instance),
    })),
    activeViewportId,
  })
  if (compactPayload.length <= VIEWPORT_PERSISTENCE_MAX_CHARS) {
    console.warn('[ViewportStore] compacted viewport persistence to stay within size budget')
    return compactPayload
  }

  return null
}

const persistViewportStateSnapshot = (
  viewportInstances: ViewportInstance[],
  activeViewportId: string,
  accountId: string | null
): void => {
  if (typeof window === 'undefined') return
  try {
    const payload = serializeViewportStateSnapshot(viewportInstances, activeViewportId)
    if (!payload) {
      console.warn('[ViewportStore] skip persistence: payload exceeds size budget')
      return
    }
    window.localStorage.setItem(resolveViewportPersistenceStorageKey(accountId), payload)
  } catch {
    // no-op: persistence is best effort.
  }
}

function installViewportPersistenceUnloadFlush(
  flush: () => void
): void {
  if (typeof window === 'undefined') return
  const windowWithFlag = window as typeof window & {
    [VIEWPORT_PERSIST_UNLOAD_LISTENER_KEY]?: boolean
  }
  if (windowWithFlag[VIEWPORT_PERSIST_UNLOAD_LISTENER_KEY]) return

  const handleUnloadFlush = () => {
    flush()
  }

  window.addEventListener('beforeunload', handleUnloadFlush)
  window.addEventListener('pagehide', handleUnloadFlush)
  windowWithFlag[VIEWPORT_PERSIST_UNLOAD_LISTENER_KEY] = true
}

function asNonEmptyString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : null
}

function collectViewportRecentCloseKeys(instance: ViewportInstance | null | undefined): string[] {
  if (!instance) return []
  const keys = [
    asNonEmptyString(instance.id),
    asNonEmptyString(instance.sessionId),
    asNonEmptyString(instance.state?.viewport_id),
    asNonEmptyString(instance.state?.session_id),
  ].filter((value): value is string => Boolean(value))
  return Array.from(new Set(keys))
}

function firstNonEmptyString(state: ViewportInstanceState, keys: string[]): string | null {
  for (const key of keys) {
    const value = asNonEmptyString(state[key])
    if (value) return value
  }
  return null
}

function normalizeImplicitChatSessionKey(value: unknown): string | null {
  const key = asNonEmptyString(value)
  if (!key) return null
  if (key === 'default') return null
  if (key.startsWith('draft-')) return null
  return key
}

function resolveActiveChatDebugTargetFromViewport(
  store: Pick<ViewportStore, 'activeViewportId' | 'viewportInstances'>
): {
  sessionId: string
  sessionKey?: string | null
  viewportId?: string | null
  title?: string | null
  relationKind?: string | null
  parentSessionId?: string | null
  sourceExecutionId?: string | null
  sourceTicketId?: string | null
} | null {
  const activeViewportId = asNonEmptyString(store.activeViewportId)
  if (!activeViewportId) return null

  const activeViewport = store.viewportInstances.find((instance) => instance.id === activeViewportId)
  if (!activeViewport) return null

  const state = activeViewport.state || {}
  if (activeViewport.type === 'chat_session') {
    const sessionId = firstNonEmptyString(state, ['chat_session_id'])
    if (!sessionId) return null
    return {
      sessionId,
      sessionKey: firstNonEmptyString(state, ['chat_session_key']) || sessionId,
      viewportId: activeViewport.id,
      title: firstNonEmptyString(state, ['chat_session_title', 'session_name', 'title']) || activeViewport.title,
      relationKind: firstNonEmptyString(state, ['relation_kind']),
      parentSessionId: firstNonEmptyString(state, ['parent_chat_session_id']),
      sourceExecutionId: firstNonEmptyString(state, ['source_execution_id']),
      sourceTicketId: firstNonEmptyString(state, ['source_ticket_id']),
    }
  }

  if (activeViewport.type === 'chat_session_debug') {
    const sessionId = firstNonEmptyString(state, ['debug_target_chat_session_id'])
    if (!sessionId) return null
    return {
      sessionId,
      sessionKey: firstNonEmptyString(state, ['debug_target_chat_session_key']) || sessionId,
      viewportId: firstNonEmptyString(state, ['debug_target_viewport_id']),
      title: firstNonEmptyString(state, ['debug_target_title', 'title']) || activeViewport.title,
      relationKind: firstNonEmptyString(state, ['relation_kind']),
      parentSessionId: firstNonEmptyString(state, ['parent_chat_session_id']),
      sourceExecutionId: firstNonEmptyString(state, ['source_execution_id']),
      sourceTicketId: firstNonEmptyString(state, ['source_ticket_id']),
    }
  }

  return null
}

function resolveImplicitChatSessionDebugState(
  inputState: ViewportInstanceState | Record<string, unknown>,
  storeSnapshot: ViewportStore & Record<string, unknown>
): ViewportInstanceState {
  const baseState = isRecord(inputState) ? inputState as ViewportInstanceState : {}
  if (asNonEmptyString(baseState.debug_target_chat_session_id)) return baseState

  const viewportTarget = resolveActiveChatDebugTargetFromViewport(storeSnapshot)
  const activeSessionKey = asNonEmptyString(storeSnapshot.activeSessionKey)
  const chatSubscriptions = isRecord(storeSnapshot.chatSubscriptions)
    ? storeSnapshot.chatSubscriptions as Record<string, unknown>
    : {}
  const activeSubscription = activeSessionKey && isRecord(chatSubscriptions[activeSessionKey])
    ? chatSubscriptions[activeSessionKey] as Record<string, unknown>
    : null
  const currentAI = isRecord(storeSnapshot.currentAI)
    ? storeSnapshot.currentAI as Record<string, unknown>
    : null

  const targetSessionId = viewportTarget?.sessionId
    || asNonEmptyString(storeSnapshot.sessionId)
    || asNonEmptyString(activeSubscription?.sessionId)
    || normalizeImplicitChatSessionKey(activeSessionKey)
  if (!targetSessionId) return baseState

  const targetSessionKey = firstNonEmptyString(baseState, ['debug_target_chat_session_key'])
    || viewportTarget?.sessionKey
    || activeSessionKey
    || asNonEmptyString(activeSubscription?.sessionKey)
    || targetSessionId
  const targetTitle = firstNonEmptyString(baseState, ['debug_target_title', 'title'])
    || viewportTarget?.title
    || asNonEmptyString(activeSubscription?.sessionName)
    || asNonEmptyString(currentAI?.name)
    || targetSessionId

  return {
    ...baseState,
    slot_kind: firstNonEmptyString(baseState, ['slot_kind']) || 'chat_session_debug',
    debug_target_chat_session_id: targetSessionId,
    debug_target_chat_session_key: targetSessionKey,
    debug_target_viewport_id: firstNonEmptyString(baseState, ['debug_target_viewport_id'])
      || viewportTarget?.viewportId
      || null,
    debug_target_title: targetTitle,
    relation_kind: firstNonEmptyString(baseState, ['relation_kind'])
      || viewportTarget?.relationKind
      || 'parent',
    parent_chat_session_id: firstNonEmptyString(baseState, ['parent_chat_session_id'])
      || viewportTarget?.parentSessionId
      || null,
    source_opened_from: firstNonEmptyString(baseState, ['source_opened_from']) || 'viewport_add_menu',
    source_execution_id: firstNonEmptyString(baseState, ['source_execution_id'])
      || viewportTarget?.sourceExecutionId
      || null,
    source_ticket_id: firstNonEmptyString(baseState, ['source_ticket_id'])
      || viewportTarget?.sourceTicketId
      || null,
  }
}

function truncateLabel(value: string, maxLength = 64): string {
  if (value.length <= maxLength) return value
  return `${value.slice(0, maxLength - 1)}…`
}

function basenameFromPathLike(value: unknown): string | null {
  const raw = asNonEmptyString(value)
  if (!raw) return null

  let candidate = raw
  try {
    const parsed = new URL(raw)
    candidate = parsed.pathname || parsed.hostname || raw
  } catch {
    // Keep raw path-like value.
  }

  const withoutQuery = candidate.split('?')[0]?.split('#')[0] || candidate
  const parts = withoutQuery.split(/[\\/]/).filter(Boolean)
  if (!parts.length) return asNonEmptyString(withoutQuery)

  const base = parts[parts.length - 1]
  if (!base) return null
  try {
    return decodeURIComponent(base)
  } catch {
    return base
  }
}

function hostnameFromUrlLike(value: unknown): string | null {
  const raw = asNonEmptyString(value)
  if (!raw) return null
  try {
    const parsed = new URL(raw)
    return asNonEmptyString(parsed.hostname)
  } catch {
    return null
  }
}

function resolveViewportTitleMode(type: ViewportType, state: ViewportInstanceState): ViewportTitleMode {
  const genericMode = asNonEmptyString(state.viewport_title_mode)
  if (genericMode === 'manual') return 'manual'
  if (genericMode === 'auto') return 'auto'

  const typeMode = asNonEmptyString(state[`${type}_title_mode`])
  if (typeMode === 'manual') return 'manual'
  if (typeMode === 'auto') return 'auto'

  return 'auto'
}

export function deriveViewportTitle(type: ViewportType, state: ViewportInstanceState): string | null {
  switch (type) {
    case 'browser': {
      const pageTitle = firstNonEmptyString(state, ['page_title', 'current_title', 'title'])
      if (pageTitle) return truncateLabel(pageTitle)
      const host = hostnameFromUrlLike(firstNonEmptyString(state, ['url', 'current_url', 'initial_url', 'last_opened_url']))
      if (host) return host
      return null
    }
    case 'file': {
      const base = basenameFromPathLike(firstNonEmptyString(state, ['filePath', 'file_path', 'path']))
      if (base) return base
      return firstNonEmptyString(state, ['title'])
    }
    case 'preview': {
      const base = basenameFromPathLike(
        firstNonEmptyString(state, ['filePath', 'file_path', 'path', 'url', 'source_url'])
      )
      if (base) return base
      return firstNonEmptyString(state, ['title'])
    }
    case 'terminal': {
      const mode = asNonEmptyString(state.mode)?.toLowerCase()
      if (mode === 'command_runner') {
        const command = firstNonEmptyString(state, ['command'])
        if (command) return `Command · ${truncateLabel(command, 48)}`
        const commandId = firstNonEmptyString(state, ['command_id', 'commandId'])
        if (commandId) return `Command · ${commandId.slice(0, 8)}`
        return 'Command'
      }

      const cwd = firstNonEmptyString(state, ['cwd'])
      if (cwd) {
        const base = basenameFromPathLike(cwd)
        return base ? `Terminal · ${base}` : `Terminal · ${truncateLabel(cwd, 48)}`
      }

      const shell = firstNonEmptyString(state, ['shell'])
      if (shell) return `Terminal · ${truncateLabel(shell, 48)}`
      return null
    }
    case 'corpus': {
      const corpusName = firstNonEmptyString(state, ['corpus_name', 'corpusName', 'processor_name', 'processorName', 'title'])
      if (corpusName) return `Corpus · ${truncateLabel(corpusName, 48)}`

      const processorId = firstNonEmptyString(state, ['processor_id'])
      if (processorId && Array.isArray(state.corpora)) {
        const matched = state.corpora.find((item) => {
          if (!item || typeof item !== 'object' || Array.isArray(item)) return false
          return asNonEmptyString((item as Record<string, unknown>).id) === processorId
        }) as Record<string, unknown> | undefined
        const matchedName = matched ? asNonEmptyString(matched.name) : null
        if (matchedName) return `Corpus · ${truncateLabel(matchedName, 48)}`
      }

      if (asNonEmptyString(state.view_mode) === 'dashboard') return 'Corpus'
      return processorId ? `Corpus · ${processorId.slice(0, 8)}` : null
    }
    case 'board': {
      const boardTitle = firstNonEmptyString(state, ['board_title', 'title'])
      if (boardTitle) return truncateLabel(boardTitle, 64)
      const boardId = firstNonEmptyString(state, ['board_id', 'boardId'])
      return boardId ? `Board · ${boardId.slice(0, 8)}` : 'Board'
    }
    case 'git_diff_review': {
      const repoName = firstNonEmptyString(state, ['repository_name', 'repo_name'])
      if (repoName) return `Source Control · ${truncateLabel(repoName, 42)}`
      const selectedPath = basenameFromPathLike(firstNonEmptyString(state, ['selected_file_path', 'path']))
      if (selectedPath) return `Source Control · ${truncateLabel(selectedPath, 42)}`
      return 'Source Control'
    }
    case 'app': {
      const stateTitle = firstNonEmptyString(state, ['title'])
      if (stateTitle) return truncateLabel(stateTitle, 64)

      const project = state.project
      if (project && typeof project === 'object' && !Array.isArray(project)) {
        const projectName = asNonEmptyString((project as Record<string, unknown>).name)
        if (projectName) return truncateLabel(projectName, 64)
      }

      const appId = firstNonEmptyString(state, ['app_id'])
      if (appId) return `App · ${truncateLabel(appId, 36)}`
      return null
    }
    case 'graph': {
      const graphTitle = firstNonEmptyString(
        state,
        ['ai_name', 'aiName', 'graph_title', 'graphTitle', 'graph_name', 'graphName', 'title']
      )
      return graphTitle ? truncateLabel(graphTitle, 64) : null
    }
    case 'chat_session': {
      const explicitTitle = firstNonEmptyString(state, ['chat_session_title', 'session_name', 'title'])
      if (explicitTitle) return truncateLabel(explicitTitle, 64)
      const aiName = firstNonEmptyString(state, ['chat_session_ai_name'])
      const chatSessionId = firstNonEmptyString(state, ['chat_session_id'])
      if (aiName && chatSessionId) return `${truncateLabel(aiName, 32)} · ${chatSessionId.slice(0, 8)}`
      if (chatSessionId) return `Chat · ${chatSessionId.slice(0, 8)}`
      return 'Chat Session'
    }
    case 'chat_session_debug': {
      const explicitTitle = firstNonEmptyString(state, ['debug_target_title', 'title'])
      if (explicitTitle) return `Debug · ${truncateLabel(explicitTitle, 56)}`
      const debugSessionId = firstNonEmptyString(state, ['debug_target_chat_session_id'])
      if (debugSessionId) return `Debug · ${debugSessionId.slice(0, 8)}`
      return 'Chat Debug'
    }
    case 'terminal_manager':
      return firstNonEmptyString(state, ['title']) || null
    default:
      return null
  }
}

function applyAutoTitle(instance: ViewportInstance, nextState: ViewportInstanceState): ViewportInstance {
  if (resolveViewportTitleMode(instance.type, nextState) === 'manual') {
    return { ...instance, state: nextState }
  }

  const nextAutoTitle = deriveViewportTitle(instance.type, nextState)
  if (!nextAutoTitle || nextAutoTitle === instance.title) {
    return { ...instance, state: nextState }
  }

  return {
    ...instance,
    title: nextAutoTitle,
    state: nextState,
  }
}

// ============================================
// Slice Creator
// ============================================

export const createViewportSlice: StateCreator<ViewportStore, [], [], ViewportStore> = (set, get) => {
  let persistenceAccountId = resolveActiveViewportPersistenceAccountId()
  const initialState = loadPersistedViewportState(persistenceAccountId)
  let persistTimer: ReturnType<typeof setTimeout> | null = null
  const recentlyClosedViewportKeys = new Map<string, number>()

  const pruneRecentlyClosedViewportKeys = (now = Date.now()) => {
    for (const [key, expiresAt] of recentlyClosedViewportKeys.entries()) {
      if (expiresAt <= now) {
        recentlyClosedViewportKeys.delete(key)
      }
    }
  }

  const rememberRecentlyClosedViewport = (instance: ViewportInstance | null | undefined) => {
    const now = Date.now()
    pruneRecentlyClosedViewportKeys(now)
    collectViewportRecentCloseKeys(instance).forEach((key) => {
      recentlyClosedViewportKeys.set(key, now + RECENTLY_CLOSED_VIEWPORT_TTL_MS)
    })
  }

  const flushPersist = () => {
    if (typeof window === 'undefined') return
    if (persistTimer) {
      clearTimeout(persistTimer)
      persistTimer = null
    }
    const { viewportInstances, activeViewportId } = get()
    persistViewportStateSnapshot(viewportInstances, activeViewportId, persistenceAccountId)
  }

  const syncPersistenceScope = (accountId: string | null) => {
    const normalizedAccountId = typeof accountId === 'string' ? accountId.trim() || null : null
    if (normalizedAccountId === persistenceAccountId) return
    // Flush pending edits to the account that made them before the owner moves.
    // A signed-out store owns no key, so there is nothing to flush for it.
    if (persistenceAccountId) {
      flushPersist()
    }
    persistenceAccountId = normalizedAccountId
    // The previous account's tabs leave memory without being written to any key.
    if (persistTimer) {
      clearTimeout(persistTimer)
      persistTimer = null
    }
    recentlyClosedViewportKeys.clear()
    const nextState = normalizedAccountId
      ? loadPersistedViewportState(normalizedAccountId)
      : createDefaultViewportState()
    set({
      viewportInstances: nextState.viewportInstances,
      activeViewportId: nextState.activeViewportId,
    })
  }

  const schedulePersist = () => {
    if (typeof window === 'undefined') return
    if (persistTimer) {
      clearTimeout(persistTimer)
    }
    persistTimer = setTimeout(() => {
      flushPersist()
    }, VIEWPORT_PERSIST_DEBOUNCE_MS)
  }

  installViewportPersistenceUnloadFlush(flushPersist)

  return ({
  // Instance list
  viewportInstances: initialState.viewportInstances,

  // Currently active instance ID
  activeViewportId: initialState.activeViewportId,

  // Create new viewport instance (with deduplication for file-based viewports)
  createViewportInstance: (type, initialStateInput = {}, title = null, options = {}) => {
    const shouldActivate = options.activate !== undefined
      ? options.activate !== false
      : type !== 'browser'
    if (!isViewportType(type)) {
      console.error(`[ViewportStore] Unknown viewport type: ${type}`)
      return null
    }
    if (isLegacyQuarantinedPublicViewportType(type)) {
      console.warn(`[ViewportStore] Legacy quarantined viewport type is hidden from public Studio surface: ${type}`)
      return null
    }
    const registry = VIEW_REGISTRY[type]
    const initialState = type === 'chat_session_debug'
      ? resolveImplicitChatSessionDebugState(
        initialStateInput as ViewportInstanceState,
        get() as ViewportStore & Record<string, unknown>
      )
      : initialStateInput

    if (!registry.allowMultiple) {
      const existing = get().viewportInstances.find((instance) => instance.type === type)
      if (existing) {
        if (shouldActivate) {
          set({ activeViewportId: existing.id })
          schedulePersist()
        }
        return existing.id
      }
    }

    // Deduplication: Check for existing viewport with same content
    // For file/preview types, check filePath; for artifact, check viewport_id.
    // Browser viewports remain multi-instance by default, but backend-synced
    // chromium/browser_use events must reuse the same local viewport when they
    // carry a stable session_id/viewport_id.
    const browserSessionId = type === 'browser' ? asNonEmptyString(initialState.session_id) : null
    const browserViewportId = type === 'browser' ? asNonEmptyString(initialState.viewport_id) : null
    if (type === 'browser' && (browserSessionId || browserViewportId)) {
      const existingBrowser = get().viewportInstances.find((instance) => {
        if (instance.type !== 'browser') return false
        if (browserSessionId && instance.sessionId === browserSessionId) return true
        const state = (instance.state || {}) as ViewportInstanceState
        const existingStateSessionId = asNonEmptyString(state.session_id)
        const existingStateViewportId = asNonEmptyString(state.viewport_id)
        return Boolean(
          (browserSessionId && existingStateSessionId === browserSessionId)
          || (browserViewportId && existingStateViewportId === browserViewportId)
        )
      })
      if (existingBrowser) {
        if (shouldActivate) {
          set({ activeViewportId: existingBrowser.id })
          schedulePersist()
        }
        console.log('[ViewportStore] Reusing existing browser viewport by backend identity:', existingBrowser.id)
        return existingBrowser.id
      }
    }

    if (type === 'board') {
      const targetBoardId = asNonEmptyString(initialState.board_id) || asNonEmptyString(initialState.boardId)
      if (targetBoardId) {
        const initialCanvasScopeKey = asNonEmptyString(initialState.canvas_scope_key)
        const existingBoard = get().viewportInstances.find((instance) => (
          instance.type === 'board'
          && (asNonEmptyString(instance.state?.board_id) || asNonEmptyString(instance.state?.boardId)) === targetBoardId
          && (asNonEmptyString(instance.state?.canvas_scope_key) || null) === (initialCanvasScopeKey || null)
        ))
        if (existingBoard) {
          if (shouldActivate) {
            set({ activeViewportId: existingBoard.id })
            schedulePersist()
          }
          console.log('[ViewportStore] Reusing existing board viewport:', existingBoard.id)
          return existingBoard.id
        }
      }
    }

    if (type === 'chat_session') {
      const targetChatSessionId = asNonEmptyString(initialState.chat_session_id)
      if (targetChatSessionId) {
        const initialCanvasScopeKey = asNonEmptyString(initialState.canvas_scope_key)
        const initialCanvasNodeId = asNonEmptyString(initialState.canvas_node_id)
        const initialBindMode = asNonEmptyString(initialState.bind_mode) || 'global'
        const initialBoundAiId = asNonEmptyString(initialState.bound_ai_id) || ''

        const isSameCanvasScope = (state: ViewportInstanceState): boolean => {
          const existingScopeKey = asNonEmptyString(state.canvas_scope_key)
          if (initialCanvasScopeKey || existingScopeKey) {
            return existingScopeKey === initialCanvasScopeKey
          }
          const existingCanvasNodeId = asNonEmptyString(state.canvas_node_id)
          if (initialCanvasNodeId || existingCanvasNodeId) {
            const existingBindMode = asNonEmptyString(state.bind_mode) || 'global'
            const existingBoundAiId = asNonEmptyString(state.bound_ai_id) || ''
            return (
              existingCanvasNodeId === initialCanvasNodeId
              && existingBindMode === initialBindMode
              && existingBoundAiId === initialBoundAiId
            )
          }
          return true
        }

        const existingChatSession = get().viewportInstances.find((instance) => (
          instance.type === 'chat_session'
          && asNonEmptyString(instance.state?.chat_session_id) === targetChatSessionId
          && isSameCanvasScope(instance.state || {})
        ))
        if (existingChatSession) {
          if (shouldActivate) {
            set({ activeViewportId: existingChatSession.id })
            schedulePersist()
          }
          console.log('[ViewportStore] Reusing existing chat_session viewport:', existingChatSession.id)
          return existingChatSession.id
        }
      }
    }

    if (type === 'chat_session_debug') {
      const targetDebugSessionId = asNonEmptyString(initialState.debug_target_chat_session_id)
      const targetDebugViewportId = asNonEmptyString(initialState.debug_target_viewport_id)
      if (targetDebugSessionId || targetDebugViewportId) {
        const existingDebug = get().viewportInstances.find((instance) => (
          instance.type === 'chat_session_debug'
          && (!targetDebugSessionId || asNonEmptyString(instance.state?.debug_target_chat_session_id) === targetDebugSessionId)
          && (!targetDebugViewportId || asNonEmptyString(instance.state?.debug_target_viewport_id) === targetDebugViewportId)
        ))
        if (existingDebug) {
          if (shouldActivate) {
            set({ activeViewportId: existingDebug.id })
            schedulePersist()
          }
          console.log('[ViewportStore] Reusing existing chat_session_debug viewport:', existingDebug.id)
          return existingDebug.id
        }
      }
    }

    const dedupeKey = type === 'file' || type === 'preview'
      ? 'filePath'
      : type === 'app'
        ? 'viewport_id'
        : null

    if (dedupeKey && initialState[dedupeKey] && !(options.deduplicateFile === false && (type === 'file' || type === 'preview'))) {
      const initialCanvasScopeKey = asNonEmptyString(initialState.canvas_scope_key)
      const initialCanvasNodeId = asNonEmptyString(initialState.canvas_node_id)
      const initialBindMode = asNonEmptyString(initialState.bind_mode) || 'global'
      const initialBoundAiId = asNonEmptyString(initialState.bound_ai_id) || ''

      const isSameCanvasScope = (state: ViewportInstanceState): boolean => {
        const existingScopeKey = asNonEmptyString(state.canvas_scope_key)
        if (initialCanvasScopeKey || existingScopeKey) {
          return existingScopeKey === initialCanvasScopeKey
        }
        const existingCanvasNodeId = asNonEmptyString(state.canvas_node_id)
        if (initialCanvasNodeId || existingCanvasNodeId) {
          const existingBindMode = asNonEmptyString(state.bind_mode) || 'global'
          const existingBoundAiId = asNonEmptyString(state.bound_ai_id) || ''
          return (
            existingCanvasNodeId === initialCanvasNodeId
            && existingBindMode === initialBindMode
            && existingBoundAiId === initialBoundAiId
          )
        }
        return true
      }

      const existing = get().viewportInstances.find(
        (instance) =>
          instance.type === type
          && instance.state?.[dedupeKey] === initialState[dedupeKey]
          && isSameCanvasScope(instance.state || {})
      )
      if (existing) {
        // Activate existing viewport instead of creating duplicate
        if (shouldActivate) {
          set({ activeViewportId: existing.id })
          schedulePersist()
        }
        console.log(`[ViewportStore] Reusing existing ${type} viewport:`, existing.id)
        return existing.id
      }
    }

    const viewportType = type
    const id = generateInstanceId(viewportType)
    const instanceCount = get().viewportInstances.filter(i => i.type === viewportType).length + 1
    const autoDerivedTitle = deriveViewportTitle(viewportType, initialState as ViewportInstanceState)
    const newInstance: ViewportInstance = {
      id,
      type: viewportType,
      title: title || autoDerivedTitle || `${registry.label} ${instanceCount}`,
      pinned: false,
      state: cloneViewportStateValue(initialState as ViewportInstanceState),
      sessionId: null,
    }

    // Debug logging for app
    if (type === 'app') {
      const stateRecord = initialState as Record<string, unknown>
      console.log('[ViewportStore] Creating app instance:', id)
      console.log('[ViewportStore] Initial state keys:', Object.keys(stateRecord))
      console.log('[ViewportStore] Content length:', (stateRecord.content as string | undefined)?.length)
    }

    set((state) => ({
      viewportInstances: [...state.viewportInstances, newInstance],
      activeViewportId: shouldActivate ? id : state.activeViewportId,
    }))
    schedulePersist()

    return id
  },

  // Activate viewport instance (switch tab)
  activateViewport: (instanceId) => {
    const instance = get().viewportInstances.find(i => i.id === instanceId)
    if (instance) {
      set({ activeViewportId: instanceId })
      schedulePersist()
    }
  },

  // Close viewport instance
  closeViewport: (instanceId) => {
    const { viewportInstances, activeViewportId } = get()
    const instance = viewportInstances.find(i => i.id === instanceId)

    // Cannot close pinned instances
    if (instance?.pinned) {
      console.warn(`[ViewportStore] Cannot close pinned instance: ${instanceId}`)
      return false
    }

    rememberRecentlyClosedViewport(instance)

    // Filter out the closed instance
    const remaining = viewportInstances.filter(i => i.id !== instanceId)

    // If closing active, switch to previous or first
    let newActiveId = activeViewportId
    if (activeViewportId === instanceId && remaining.length > 0) {
      const currentIndex = viewportInstances.findIndex(i => i.id === instanceId)
      const prevIndex = Math.max(0, currentIndex - 1)
      newActiveId = remaining[prevIndex]?.id || remaining[0]?.id
    }

    set({
      viewportInstances: remaining,
      activeViewportId: newActiveId,
    })
    schedulePersist()

    return true
  },

  // Update viewport instance state (for Keep-Alive)
  updateViewportState: (instanceId, state) => {
    let didChange = false
    set((prev) => {
      const nextInstances = prev.viewportInstances.map((i) => {
        if (i.id !== instanceId) return i

        let stateChanged = false
        const nextState = { ...i.state }
        for (const [key, value] of Object.entries(state)) {
          if (isViewportStateValueEqual(nextState[key], value)) {
            continue
          }

          nextState[key] = cloneViewportStateValue(value)
          stateChanged = true
        }

        if (!stateChanged) {
          return i
        }

        didChange = true
        return applyAutoTitle(i, nextState)
      })

      if (!didChange) {
        return prev
      }

      return { viewportInstances: nextInstances }
    })
    if (didChange) {
      schedulePersist()
    }
  },

  // Update viewport session ID (for backend-connected viewports)
  updateViewportSession: (instanceId, sessionId) => {
    let didChange = false
    set((prev) => {
      const nextInstances = prev.viewportInstances.map((i) => {
        if (i.id !== instanceId) return i
        if (i.sessionId === sessionId) return i
        didChange = true
        return { ...i, sessionId }
      })

      if (!didChange) {
        return prev
      }

      return { viewportInstances: nextInstances }
    })
    if (didChange) {
      schedulePersist()
    }
  },

  // Rename viewport instance
  renameViewport: (instanceId, newTitle) => {
    set((prev) => ({
      viewportInstances: prev.viewportInstances.map(i =>
        i.id === instanceId ? { ...i, title: newTitle } : i
      ),
    }))
    schedulePersist()
  },

  // Toggle pin status
  toggleViewportPin: (instanceId) => {
    set((prev) => ({
      viewportInstances: prev.viewportInstances.map(i =>
        i.id === instanceId ? { ...i, pinned: !i.pinned } : i
      ),
    }))
    schedulePersist()
  },

  // Reorder viewports (for drag-drop)
  reorderViewports: (fromIndex, toIndex) => {
    set((prev) => {
      const instances = [...prev.viewportInstances]
      const [moved] = instances.splice(fromIndex, 1)
      instances.splice(toIndex, 0, moved)
      return { viewportInstances: instances }
    })
    schedulePersist()
  },

  // Get active viewport instance
  getActiveViewport: () => {
    const { viewportInstances, activeViewportId } = get()
    return viewportInstances.find(i => i.id === activeViewportId) || null
  },

  // Get viewport by ID
  getViewportById: (instanceId) => {
    return get().viewportInstances.find(i => i.id === instanceId) || null
  },

  // Get all viewports of a specific type
  getViewportsByType: (type) => {
    return get().viewportInstances.filter(i => i.type === type)
  },

  // Find existing viewport by state key-value (for deduplication)
  findExistingViewport: (type, key, value) => {
    return get().viewportInstances.find(
      i => i.type === type && i.state?.[key] === value
    ) || null
  },

  // Find app instance by viewport_id (for update_artifact)
  findArtifactByViewportId: (viewportId) => {
    return get().viewportInstances.find(
      i => i.type === 'app' && i.state?.viewport_id === viewportId
    ) || null
  },

  // Find app instance by app_id/identifier (for same-app version switching)
  // Note: viewport_id typically starts with "artifact_" but app_id is the user-defined identifier
  findArtifactByAppId: (appId: string) => {
    return get().viewportInstances.find(
      i => i.type === 'app' && (
        i.state?.viewport_id === appId ||  // Direct match
        i.state?.app_id === appId ||       // Explicit app_id field
        (i.state?.viewport_id as string)?.includes(appId)  // Partial match for prefixed IDs
      )
    ) || null
  },

  // Update app content by viewport_id (for update_artifact tool)
  updateArtifactContent: (viewportId, updates) => {
    const { viewportInstances } = get()
    const instance = viewportInstances.find(
      i => i.type === 'app' && i.state?.viewport_id === viewportId
    )

    if (!instance) {
      console.warn(`[ViewportStore] App not found for viewport_id: ${viewportId}`)
      return false
    }

    // Build new state
    const newState: ViewportInstanceState = { ...instance.state }

    // Handle content update (append or replace)
    if (updates.content !== undefined) {
      if (updates.append && newState.content) {
        newState.content = newState.content + updates.content
      } else {
        newState.content = updates.content
      }
    }

    // Update other fields
    if (updates.title !== undefined) newState.title = updates.title
    if (updates.styles !== undefined) newState.styles = updates.styles
    if (updates.isStreaming !== undefined) newState.isStreaming = updates.isStreaming

    set((prev) => ({
      viewportInstances: prev.viewportInstances.map(i =>
        i.id === instance.id ? applyAutoTitle(i, newState) : i
      ),
    }))
    schedulePersist()

    console.log(`[ViewportStore] Updated artifact ${viewportId}:`, {
      contentLength: newState.content?.length,
      isStreaming: newState.isStreaming,
    })

    return true
  },

  wasViewportRecentlyClosed: (keys) => {
    pruneRecentlyClosedViewportKeys()
    return keys.some((key) => {
      const normalized = asNonEmptyString(key)
      return Boolean(normalized && recentlyClosedViewportKeys.has(normalized))
    })
  },

  // Reset viewport store to default state
  resetViewportStore: (options) => {
    const defaults = createDefaultViewportState()
    recentlyClosedViewportKeys.clear()
    set({
      viewportInstances: defaults.viewportInstances,
      activeViewportId: defaults.activeViewportId,
    })
    if (options?.persist !== false) {
      schedulePersist()
    }
  },

  // Move persistence to another account and drop the previous account's tabs.
  syncViewportPersistenceScope: syncPersistenceScope,
})
}

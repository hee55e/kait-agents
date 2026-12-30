import type { AttachmentInput } from './userInputSegments'

const STORAGE_KEY_PREFIX = 'kait:chat:composer-draft:v1:'
const DEFAULT_STORAGE_PAYLOAD_CHAR_LIMIT = 4_000_000
const CONCRETE_KEY_PREFIXES = ['session:', 'session-key:'] as const

type PersistableAttachment = AttachmentInput

export interface ComposerDraftStorageKeyParams {
  sessionId?: string | null
  activeSessionKey?: string | null
  currentAIId?: string | null
  isScopedRuntime?: boolean
  scopeId?: string | null
}

export interface PersistedComposerDraft {
  version: 1
  input: string
  attachments: PersistableAttachment[]
  updatedAt: number
  attachments_persisted: boolean
}

export interface SaveComposerDraftResult {
  mode: 'full' | 'text-only' | 'cleared' | 'skipped'
  payloadChars: number
}

const PERSISTABLE_ATTACHMENT_KEYS = [
  'type',
  'mime',
  'mime_type',
  'filename',
  'file_name',
  'local_id',
  'url',
  'file_url',
  'reference',
  'label',
  'enabled',
] as const

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

const isRecord = (value: unknown): value is Record<string, unknown> => (
  Boolean(value) && typeof value === 'object' && !Array.isArray(value)
)

const isViewportContextAttachment = (attachment: Record<string, unknown>): boolean => (
  attachment.type === 'viewport_context'
  || attachment.source_kind === 'viewport_context'
  || attachment.is_live_context_candidate === true
)

function buildStorageKey(rawKey: string): string {
  return `${STORAGE_KEY_PREFIX}${rawKey}`
}

function safeLocalStorage(): Storage | null {
  if (typeof window === 'undefined') return null
  try {
    return window.localStorage
  } catch {
    return null
  }
}

export function isConcreteComposerDraftStorageKey(key: string | null | undefined): boolean {
  const normalized = normalizeText(key)
  return CONCRETE_KEY_PREFIXES.some((prefix) => normalized.startsWith(prefix))
}

export function isEphemeralComposerDraftStorageKey(key: string | null | undefined): boolean {
  const normalized = normalizeText(key)
  return normalized.length > 0 && !isConcreteComposerDraftStorageKey(normalized)
}

export function resolveComposerDraftStorageKey(params: ComposerDraftStorageKeyParams): string {
  const sessionId = normalizeText(params.sessionId)
  if (sessionId) return `session:${sessionId}`

  const activeSessionKey = normalizeText(params.activeSessionKey)
  if (activeSessionKey && activeSessionKey !== 'default' && !activeSessionKey.startsWith('draft-')) {
    return `session-key:${activeSessionKey}`
  }

  const currentAIId = normalizeText(params.currentAIId)
  const scopeId = normalizeText(params.scopeId)
  if (params.isScopedRuntime) {
    if (scopeId && currentAIId) return `draft-scope-ai:${scopeId}:${currentAIId}`
    if (scopeId) return `draft-scope:${scopeId}`
  }

  if (currentAIId) return `draft-ai:${currentAIId}`
  return 'draft-default'
}

export function normalizePersistableComposerAttachments(
  attachments: Array<AttachmentInput | null | undefined>
): PersistableAttachment[] {
  if (!Array.isArray(attachments) || attachments.length === 0) return []

  return attachments.flatMap((attachment) => {
    if (!isRecord(attachment)) return []
    if (isViewportContextAttachment(attachment)) return []

    const next: Record<string, unknown> = {}
    for (const key of PERSISTABLE_ATTACHMENT_KEYS) {
      const value = attachment[key]
      if (value === undefined) continue
      if (typeof value === 'string') {
        next[key] = value
        continue
      }
      if (typeof value === 'boolean') {
        next[key] = value
      }
    }

    const type = normalizeText(next.type)
    const filename = normalizeText(next.filename ?? next.file_name)
    const hasReference = normalizeText(next.file_url ?? next.url ?? next.reference).length > 0

    // Mobile-safe durable draft policy:
    // - Do not persist inline local payloads (base64/data/file objects/preview URLs).
    // - Only restore attachments that still have a stable remote/reference owner.
    if (!hasReference) return []
    if (!type && !filename) return []
    return [next as PersistableAttachment]
  })
}

export function clearComposerDraftFromStorage(key: string | null | undefined): void {
  const normalized = normalizeText(key)
  if (!normalized) return
  const storage = safeLocalStorage()
  if (!storage) return
  try {
    storage.removeItem(buildStorageKey(normalized))
  } catch {
    // Ignore storage removal errors.
  }
}

export function loadComposerDraftFromStorage(key: string | null | undefined): PersistedComposerDraft | null {
  const normalized = normalizeText(key)
  if (!normalized) return null
  const storage = safeLocalStorage()
  if (!storage) return null

  try {
    const raw = storage.getItem(buildStorageKey(normalized))
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<PersistedComposerDraft> | null
    if (!parsed || typeof parsed !== 'object') return null

    const input = typeof parsed.input === 'string' ? parsed.input : ''
    const attachments = normalizePersistableComposerAttachments(
      Array.isArray(parsed.attachments) ? parsed.attachments : []
    )
    const updatedAt = typeof parsed.updatedAt === 'number'
      ? parsed.updatedAt
      : Date.now()
    const attachmentsPersisted = parsed.attachments_persisted !== false && attachments.length > 0

    if (!input.trim() && attachments.length === 0) return null

    return {
      version: 1,
      input,
      attachments,
      updatedAt,
      attachments_persisted: attachmentsPersisted,
    }
  } catch {
    return null
  }
}

export function saveComposerDraftToStorage(
  key: string | null | undefined,
  params: {
    input?: string | null
    attachments?: Array<AttachmentInput | null | undefined>
    maxPayloadChars?: number
  }
): SaveComposerDraftResult {
  const normalized = normalizeText(key)
  if (!normalized) {
    return { mode: 'skipped', payloadChars: 0 }
  }

  const storage = safeLocalStorage()
  if (!storage) {
    return { mode: 'skipped', payloadChars: 0 }
  }

  const nextInput = typeof params.input === 'string' ? params.input : ''
  const nextAttachments = normalizePersistableComposerAttachments(params.attachments || [])
  if (!nextInput.trim() && nextAttachments.length === 0) {
    clearComposerDraftFromStorage(normalized)
    return { mode: 'cleared', payloadChars: 0 }
  }

  const maxPayloadChars = typeof params.maxPayloadChars === 'number' && Number.isFinite(params.maxPayloadChars)
    ? Math.max(1, Math.trunc(params.maxPayloadChars))
    : DEFAULT_STORAGE_PAYLOAD_CHAR_LIMIT

  const fullPayload: PersistedComposerDraft = {
    version: 1,
    input: nextInput,
    attachments: nextAttachments,
    updatedAt: Date.now(),
    attachments_persisted: nextAttachments.length > 0,
  }

  try {
    const fullRaw = JSON.stringify(fullPayload)
    if (fullRaw.length <= maxPayloadChars) {
      storage.setItem(buildStorageKey(normalized), fullRaw)
      return { mode: 'full', payloadChars: fullRaw.length }
    }
  } catch {
    // Fall through to text-only persistence.
  }

  const textOnlyPayload: PersistedComposerDraft = {
    version: 1,
    input: nextInput,
    attachments: [],
    updatedAt: Date.now(),
    attachments_persisted: false,
  }

  try {
    const textOnlyRaw = JSON.stringify(textOnlyPayload)
    storage.setItem(buildStorageKey(normalized), textOnlyRaw)
    return { mode: 'text-only', payloadChars: textOnlyRaw.length }
  } catch {
    return { mode: 'skipped', payloadChars: 0 }
  }
}

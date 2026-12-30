import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import type {
  PromptPinPolicy,
  PromptPinSource,
  SessionPromptPinsDocument,
} from '../../api/promptPins.contract'
import { readPromptPinsConflict } from '../../api/promptPinsApi'
import type { PromptPinsResource } from '../../resources/promptPinsResource'
import {
  canonicalSelection,
  draftFromDocument,
  isAwaitingFirstCapture,
  isDefaultPromptPinPolicy,
  isDraftDirty,
  resolvePromptPinIntent,
  resolvePromptPinPolicy,
  resolveProcessorStatuses,
  summarizePins,
  supportedSources,
  type PromptPinDraft,
  type PromptPinProcessorStatus,
} from './promptPinsModel'

export type PromptPinErrorKind = 'load' | 'save' | 'conflict' | 'noSession'

export interface PromptPinsController {
  sessionId: string
  /** No session_id means the surface is inert: it cannot read or write. */
  available: boolean
  opened: boolean
  document: SessionPromptPinsDocument | null
  /** Server-owned policy; `null` only while no document is loaded. */
  policy: PromptPinPolicy | null
  /** Untouched default: the system lane is pinned and Late stays live. */
  isDefaultPolicy: boolean
  draft: PromptPinDraft
  supported: PromptPinSource[]
  processors: PromptPinProcessorStatus[]
  summary: ReturnType<typeof summarizePins>
  awaitingFirstCapture: boolean
  loading: boolean
  saving: boolean
  dirty: boolean
  error: PromptPinErrorKind | null
  /** Set after a 409 so the panel can warn about a release the server refused. */
  conflictCode: string | null
  /** A repin/unpin that drops a source needs explicit consent before sending. */
  pendingRelease: PromptPinSource[] | null
  open: () => void
  close: () => void
  reload: () => Promise<void>
  toggleSource: (source: PromptPinSource) => void
  setCorpusSystem: (enabled: boolean) => void
  resetDraft: () => void
  requestRelease: () => void
  confirmRelease: () => void
  cancelRelease: () => void
  save: () => Promise<boolean>
}

interface UsePromptPinsControllerOptions {
  sessionId: string | null | undefined
  resource: PromptPinsResource
  /** Load on mount instead of on first open (used by the always-visible badge). */
  eager?: boolean
}

function normalizeSessionId(sessionId: string | null | undefined): string {
  return typeof sessionId === 'string' ? sessionId.trim() : ''
}

export function usePromptPinsController({
  sessionId: rawSessionId,
  resource,
  eager = false,
}: UsePromptPinsControllerOptions): PromptPinsController {
  const sessionId = normalizeSessionId(rawSessionId)
  const available = sessionId.length > 0
  const [opened, setOpened] = useState(false)
  const [document, setDocument] = useState<SessionPromptPinsDocument | null>(null)
  const [draft, setDraft] = useState<PromptPinDraft>({ filters: [], corpusSystem: false })
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<PromptPinErrorKind | null>(null)
  const [conflictCode, setConflictCode] = useState<string | null>(null)
  const [pendingRelease, setPendingRelease] = useState<PromptPinSource[] | null>(null)
  const requestSeq = useRef(0)

  const applyDocument = useCallback((next: SessionPromptPinsDocument) => {
    setDocument(next)
    setDraft(draftFromDocument(next))
    setConflictCode(null)
    setPendingRelease(null)
  }, [])

  // A conversation switch must not carry a draft, a conflict flag or a pending
  // release confirmation across into the next session.
  useEffect(() => {
    requestSeq.current += 1
    setDocument(null)
    setDraft({ filters: [], corpusSystem: false })
    setError(null)
    setConflictCode(null)
    setPendingRelease(null)
    setLoading(false)
    setSaving(false)
    setOpened(false)
  }, [sessionId])

  const reload = useCallback(async () => {
    if (!sessionId) {
      setError('noSession')
      return
    }
    const seq = ++requestSeq.current
    setLoading(true)
    setError(null)
    try {
      const next = await resource.load(sessionId, { force: true })
      if (requestSeq.current !== seq) return
      applyDocument(next)
    } catch (loadError) {
      if (requestSeq.current !== seq) return
      console.error('[PromptPins] Failed to load session prompt pins:', loadError)
      setError('load')
    } finally {
      if (requestSeq.current === seq) setLoading(false)
    }
  }, [applyDocument, resource, sessionId])

  useEffect(() => {
    if (eager && sessionId) void reload()
    return () => { requestSeq.current += 1 }
  }, [eager, reload, sessionId])

  const open = useCallback(() => {
    if (!sessionId) return
    setOpened(true)
    if (!loading && !saving) void reload()
  }, [loading, reload, saving, sessionId])

  const close = useCallback(() => setOpened(false), [])

  const supported = useMemo(() => supportedSources(document), [document])
  const processors = useMemo(() => resolveProcessorStatuses(document), [document])
  const summary = useMemo(() => summarizePins(document), [document])
  const awaitingFirstCapture = useMemo(() => isAwaitingFirstCapture(document), [document])
  const dirty = useMemo(() => isDraftDirty(document, draft), [document, draft])
  const policy = useMemo(() => resolvePromptPinPolicy(document), [document])
  const isDefaultPolicy = useMemo(() => isDefaultPromptPinPolicy(document), [document])

  const toggleSource = useCallback((source: PromptPinSource) => {
    setError(null)
    setConflictCode(null)
    setPendingRelease(null)
    setDraft((previous) => {
      const has = previous.filters.includes(source)
      const filters = has
        ? previous.filters.filter((item) => item !== source)
        : canonicalSelection([...previous.filters, source])
      return {
        filters,
        // Dropping corpus_filter drops the System override with it; the server
        // would otherwise reject the pair.
        corpusSystem: filters.includes('corpus_filter') ? previous.corpusSystem : false,
      }
    })
  }, [])

  const setCorpusSystem = useCallback((enabled: boolean) => {
    setError(null)
    setConflictCode(null)
    setPendingRelease(null)
    setDraft((previous) => (
      previous.filters.includes('corpus_filter')
        ? { ...previous, corpusSystem: enabled }
        : previous
    ))
  }, [])

  const resetDraft = useCallback(() => {
    setDraft(draftFromDocument(document))
    setError(null)
    setConflictCode(null)
    setPendingRelease(null)
  }, [document])

  const submit = useCallback(async (options?: { skipReleaseGuard?: boolean }): Promise<boolean> => {
    if (!sessionId || !document || loading || saving || (!document.filters.length && !draft.filters.length)) return false
    const intent = resolvePromptPinIntent(document, draft)
    if (intent.requiresReleaseConfirmation && !options?.skipReleaseGuard) {
      setPendingRelease(intent.releasedSources)
      return false
    }
    const seq = ++requestSeq.current
    setSaving(true)
    setError(null)
    setConflictCode(null)
    try {
      const next = await resource.update(sessionId, intent.request)
      if (seq !== requestSeq.current) return false
      applyDocument(next)
      return true
    } catch (saveError) {
      if (seq !== requestSeq.current) return false
      const conflict = readPromptPinsConflict(saveError)
      if (conflict) {
        // The 409 body is the authoritative document. Adopt it so the Owner
        // sees the real state instead of a stale draft, then let them retry.
        if (conflict.current) {
          resource.adopt(sessionId, conflict.current)
          applyDocument(conflict.current)
        } else {
          resource.invalidate(sessionId)
          setDocument(null)
        }
        setConflictCode(conflict.code)
        setError('conflict')
        return false
      }
      console.error('[PromptPins] Failed to save session prompt pins:', saveError)
      setError('save')
      return false
    } finally {
      if (seq === requestSeq.current) setSaving(false)
    }
  }, [applyDocument, document, draft, loading, resource, saving, sessionId])

  const save = useCallback(() => submit(), [submit])

  const requestRelease = useCallback(() => {
    if (!document?.filters.length || loading || saving) return
    setError(null)
    setDraft({ filters: [], corpusSystem: false })
    setPendingRelease(canonicalSelection(document.filters))
  }, [document, loading, saving])

  const confirmRelease = useCallback(() => {
    setPendingRelease(null)
    void submit({ skipReleaseGuard: true })
  }, [submit])

  const cancelRelease = useCallback(() => {
    setPendingRelease(null)
    setDraft(draftFromDocument(document))
  }, [document])

  return {
    sessionId,
    available,
    opened,
    document,
    policy,
    isDefaultPolicy,
    draft,
    supported,
    processors,
    summary,
    awaitingFirstCapture,
    loading,
    saving,
    dirty,
    error,
    conflictCode,
    pendingRelease,
    open,
    close,
    reload,
    toggleSource,
    setCorpusSystem,
    resetDraft,
    requestRelease,
    confirmRelease,
    cancelRelease,
    save,
  }
}

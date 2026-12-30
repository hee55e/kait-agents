import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { shallow } from 'zustand/shallow'

import apiClient, { type SSEEvent } from '../../../../api/client'
import useStore from '../../../../stores/useStore'
import type { ViewportInstance } from '../../../../types/viewport'
import {
  buildCanvasBindingSignature,
  resolveAuthUserProfileId,
  resolveCanvasOwnerProfileId,
  withCanvasViewportBindingConfig,
  type CanvasBindMode,
} from '../../canvasBinding'
import { createGitDiffReviewViewport } from './api'

import {
  createViewportSessionAuthoritySnapshot,
  resolveViewportSessionAuthoritySnapshot,
  type ViewportSessionAuthoritySnapshot,
} from '../../viewportSessionAuthority'
import { asNonEmptyString, isRecord, type GitViewportStreamEvent } from './types'

interface UseGitDiffReviewSessionOptions {
  instance: ViewportInstance
  isActive?: boolean
  canvasNodeId?: string
  canvasBindMode?: CanvasBindMode
  canvasTargetAiId?: string
  onStreamEvent: (event: GitViewportStreamEvent) => void
}

interface UseGitDiffReviewSessionResult {
  sessionId: string | null
  ownerProfileId: string | null
  boundAiId: string | null
  sessionError: string | null
  streamError: string | null
}

function readStateRecord(instance: ViewportInstance): Record<string, unknown> {
  return isRecord(instance.state) ? instance.state : {}
}

function readCurrentAIId(value: unknown): string | undefined {
  if (!isRecord(value)) return undefined
  return asNonEmptyString(value.id)
    || asNonEmptyString(value.instance_id)
    || asNonEmptyString(value.ai_instance_id)
    || undefined
}

function toGitViewportStreamEvent(event: SSEEvent): GitViewportStreamEvent {
  return {
    event: event.event,
    data: event.data,
  }
}

export function useGitDiffReviewSession({
  instance,
  isActive = true,
  canvasNodeId,
  canvasBindMode = 'global',
  canvasTargetAiId,
  onStreamEvent,
}: UseGitDiffReviewSessionOptions): UseGitDiffReviewSessionResult {
  const stateRecord = readStateRecord(instance)
  const initialSessionId = asNonEmptyString(instance.sessionId)
    || asNonEmptyString(stateRecord.session_id)
    || asNonEmptyString(stateRecord.viewport_id)
  const [sessionId, setSessionId] = useState<string | null>(initialSessionId)
  const [sessionError, setSessionError] = useState<string | null>(null)
  const [streamError, setStreamError] = useState<string | null>(null)
  const createPromiseRef = useRef<Promise<string | null> | null>(null)
  const mountedRef = useRef(true)
  const createAborterRef = useRef<AbortController | null>(null)
  const closedSessionIdsRef = useRef<Set<string>>(new Set())

  const sessionAuthorityByIdRef = useRef<Map<string, ViewportSessionAuthoritySnapshot>>(new Map())

  const {
    auth,
    currentAI,
    updateViewportSession,
    updateViewportState,
  } = useStore((store) => {
    const recordStore = store as unknown as Record<string, unknown>
    return {
      auth: recordStore.auth,
      currentAI: recordStore.currentAI,
      updateViewportSession: store.updateViewportSession,
      updateViewportState: store.updateViewportState,
    }
  }, shallow)

  const authUserId = useMemo(() => resolveAuthUserProfileId(isRecord(auth) ? auth.user : undefined), [auth])
  const currentAIId = useMemo(() => readCurrentAIId(currentAI), [currentAI])
  const fallbackOwnerProfileId = asNonEmptyString(stateRecord.owner_profile_id)
    || asNonEmptyString(stateRecord.semantic_owner_id)
    || authUserId
    || null
  const ownerProfileId = useMemo(() => {
    return asNonEmptyString(stateRecord.owner_profile_id)
      || resolveCanvasOwnerProfileId({
        canvasNodeId,
        canvasBindMode,
        canvasTargetAiId,
        fallbackOwnerProfileId: fallbackOwnerProfileId || undefined,
        currentUserId: authUserId,
        currentAiId: currentAIId,
        spatialMode: canvasNodeId ? 'canvas' : 'dock',
      })
      || fallbackOwnerProfileId
      || null
  }, [authUserId, canvasBindMode, canvasNodeId, canvasTargetAiId, currentAIId, fallbackOwnerProfileId, stateRecord.owner_profile_id])
  const boundAiId = asNonEmptyString(stateRecord.bound_ai_id)
    || asNonEmptyString(stateRecord.operator_ai_id)
    || asNonEmptyString(canvasTargetAiId)
    || null
  const canvasTargetAiIdForBinding = canvasTargetAiId || undefined
  const bindingSignature = useMemo(() => buildCanvasBindingSignature({
    canvasNodeId,
    canvasBindMode,
    canvasTargetAiId: canvasTargetAiIdForBinding,
    fallbackOwnerProfileId: ownerProfileId || fallbackOwnerProfileId || undefined,
    currentUserId: authUserId,
    currentAiId: currentAIId,
    spatialMode: canvasNodeId ? 'canvas' : 'dock',
  }), [authUserId, canvasBindMode, canvasNodeId, canvasTargetAiIdForBinding, currentAIId, fallbackOwnerProfileId, ownerProfileId])

  const isInstanceStillRegistered = useCallback(() => {
    const state = typeof useStore.getState === 'function' ? useStore.getState() : null
    if (!state || !Array.isArray(state.viewportInstances)) return true
    return state.viewportInstances.some((viewport) => viewport.id === instance.id)
  }, [instance.id])

  const closeBackendSession = useCallback((
    sid: string,
    reason: string,
    authoritySnapshot: ViewportSessionAuthoritySnapshot,
    attempt = 0,
  ) => {
    if (!sid) return
    if (attempt === 0) {
      if (closedSessionIdsRef.current.has(sid)) return
      closedSessionIdsRef.current.add(sid)
    }
    void apiClient.closeViewport(
      sid,
      authoritySnapshot.ownerProfileId,
      authoritySnapshot.boundAiId,
    ).then(() => {
      sessionAuthorityByIdRef.current.delete(sid)
    }).catch((err) => {
      if (attempt < 3) {
        const delayMs = [350, 1000, 2500][attempt] ?? 2500
        window.setTimeout(
          () => closeBackendSession(sid, reason, authoritySnapshot, attempt + 1),
          delayMs,
        )
        return
      }
      closedSessionIdsRef.current.delete(sid)
      console.warn(`[useGitDiffReviewSession] Failed to close viewport session after ${reason}:`, err)
    })
  }, [])

  const syncSessionBinding = useCallback((nextSessionId: string | null, options: { updateLocalState?: boolean } = {}) => {
    if (options.updateLocalState !== false && mountedRef.current) {
      setSessionId(nextSessionId)
    }
    updateViewportSession(instance.id, nextSessionId)
    updateViewportState(instance.id, {
      session_id: nextSessionId || undefined,
      viewport_id: nextSessionId || undefined,
      slot_kind: 'git_diff_review',
    })
  }, [instance.id, updateViewportSession, updateViewportState])

  const createSession = useCallback(async (): Promise<string | null> => {
    if (createPromiseRef.current) return createPromiseRef.current
    const aborter = new AbortController()
    createAborterRef.current = aborter
    const requestedAuthority = createViewportSessionAuthoritySnapshot(ownerProfileId, boundAiId)
    sessionAuthorityByIdRef.current.set(instance.id, requestedAuthority)
    const promise = (async () => {
      try {
        setSessionError(null)
        const session = await createGitDiffReviewViewport(
          withCanvasViewportBindingConfig({ initial_refresh: false }, {
            canvasNodeId,
            canvasBindMode,
            canvasTargetAiId: canvasTargetAiIdForBinding,
            fallbackOwnerProfileId: ownerProfileId || fallbackOwnerProfileId || undefined,
            currentUserId: authUserId,
            currentAiId: currentAIId,
            spatialMode: canvasNodeId ? 'canvas' : 'dock',
          }),
          { sessionId: instance.id, signal: aborter.signal },
        )
        const nextSessionId = asNonEmptyString(session.session_id) || instance.id
        const resolvedAuthority = resolveViewportSessionAuthoritySnapshot(session, requestedAuthority)
        sessionAuthorityByIdRef.current.set(nextSessionId, resolvedAuthority)
        if (!isInstanceStillRegistered()) {
          closeBackendSession(nextSessionId, 'late git_diff_review session creation', resolvedAuthority)
          return null
        }
        syncSessionBinding(nextSessionId, { updateLocalState: mountedRef.current })
        return nextSessionId
      } catch (error) {
        if (aborter.signal.aborted || (error instanceof Error && error.name === 'AbortError')) {
          return null
        }
        const message = error instanceof Error ? error.message : String(error)
        if (mountedRef.current) {
          setSessionError(message)
        }
        return null
      }
    })().finally(() => {
      if (createAborterRef.current === aborter) {
        createAborterRef.current = null
      }
      createPromiseRef.current = null
    })
    createPromiseRef.current = promise
    return promise
  }, [
    authUserId,
    canvasBindMode,
    canvasNodeId,
    canvasTargetAiIdForBinding,
    currentAIId,
    fallbackOwnerProfileId,
    closeBackendSession,
    instance.id,
    isInstanceStillRegistered,
    ownerProfileId,
    syncSessionBinding,
  ])

  useEffect(() => {
    const nextSessionId = asNonEmptyString(instance.sessionId)
      || asNonEmptyString(readStateRecord(instance).session_id)
      || asNonEmptyString(readStateRecord(instance).viewport_id)
    if (nextSessionId && !sessionAuthorityByIdRef.current.has(nextSessionId)) {
      sessionAuthorityByIdRef.current.set(
        nextSessionId,
        createViewportSessionAuthoritySnapshot(ownerProfileId, boundAiId),
      )
    }
    setSessionId((current) => (current === nextSessionId ? current : nextSessionId))
  }, [boundAiId, instance, ownerProfileId])

  useEffect(() => {
    if (!isActive || sessionId) return
    void createSession()
  }, [createSession, isActive, sessionId])

  useEffect(() => {
    if (!isActive || !sessionId) return
    let disposed = false
    const aborter = new AbortController()
    setStreamError(null)

    apiClient.subscribeViewportStream(
      sessionId,
      (event) => {
        if (disposed) return
        onStreamEvent(toGitViewportStreamEvent(event))
      },
      aborter.signal,
      ownerProfileId,
      boundAiId,
    ).catch((error) => {
      if (disposed || (error instanceof Error && error.name === 'AbortError')) return
      setStreamError(error instanceof Error ? error.message : String(error))
    })

    return () => {
      disposed = true
      aborter.abort()
    }
  }, [bindingSignature, boundAiId, isActive, onStreamEvent, ownerProfileId, sessionId])

  const sessionIdRef = useRef<string | null>(null)
  useEffect(() => {
    sessionIdRef.current = sessionId
  }, [sessionId])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      const removed = !isInstanceStillRegistered()
      if (removed) {
        createAborterRef.current?.abort()
        // The requested backend session id is deterministic (`instance.id`).
        // Close it even when the create request was aborted before a response;
        // otherwise the backend may finish startup later and leave an orphaned
        // Source Control session/discovery task behind.
        const requestedAuthority = sessionAuthorityByIdRef.current.get(instance.id)
          || createViewportSessionAuthoritySnapshot(ownerProfileId, boundAiId)
        closeBackendSession(
          instance.id,
          'pending git_diff_review viewport removal',
          requestedAuthority,
        )
      }
      const sid = sessionIdRef.current
      if (sid && removed) {
        const sessionAuthority = sessionAuthorityByIdRef.current.get(sid)
          || createViewportSessionAuthoritySnapshot(ownerProfileId, boundAiId)
        closeBackendSession(sid, 'git_diff_review viewport removal', sessionAuthority)
      }
    }
  }, [boundAiId, closeBackendSession, instance.id, isInstanceStillRegistered, ownerProfileId])

  return {
    sessionId,
    ownerProfileId,
    boundAiId,
    sessionError,
    streamError,
  }
}

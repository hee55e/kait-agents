import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react'
import { AlertCircle, ArrowLeft, ArrowRight, Camera, ExternalLink, Globe2, Loader2, RefreshCw } from 'lucide-react'

import useStore from '../../../../stores/useStore'
import type { ViewportPresentation } from '../../viewportPresentation'

import apiClient from '../../../../api/client'
import { deriveViewportAuthorityContract } from '../../viewportAuthorityProfile'
import BrowserControlOverlay from './control-presence/BrowserControlOverlay'
import {
  EMPTY_BROWSER_CONTROL_PRESENCE_SNAPSHOT,
  parseBrowserControlPresenceEvent,
  reduceBrowserControlPresenceSnapshot,
  type BrowserControlPresenceSnapshot,
} from './control-presence/types'

interface ViewportInstance {
  id: string
  type: string
  title: string
  state?: Record<string, unknown>
  sessionId?: string | null
}

interface BrowserUseRendererProps {
  instance?: ViewportInstance
  isActive?: boolean
  presentation?: ViewportPresentation
}

interface BrowserUseRuntimeState {
  connected?: boolean
  runtime_mode?: string
  transport?: string
  profile_strategy?: string
  current_url?: string
  current_title?: string
  current_target_id?: string
  interactive_elements?: number
  tab_count?: number
  cdp_url?: string
  screenshot_url?: string
  error?: string
}

function asNonEmptyString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed ? trimmed : null
}

function extractScreenshotUrl(payload: unknown): string | null {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return null
  const record = payload as Record<string, unknown>
  const content = Array.isArray(record.content) ? record.content : []
  for (const item of content) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) continue
    const imageUrl = (item as Record<string, unknown>).image_url
    if (!imageUrl || typeof imageUrl !== 'object' || Array.isArray(imageUrl)) continue
    const url = asNonEmptyString((imageUrl as Record<string, unknown>).url)
    if (url) return url
  }
  const nestedResult = record.result
  if (nestedResult && typeof nestedResult === 'object' && !Array.isArray(nestedResult)) {
    return extractScreenshotUrl(nestedResult)
  }
  const screenshot = asNonEmptyString(record.screenshot)
  if (screenshot) {
    return screenshot.startsWith('data:') ? screenshot : `data:image/png;base64,${screenshot}`
  }
  return null
}

function mergeRuntimeState(
  previous: BrowserUseRuntimeState,
  patch: Record<string, unknown> | null | undefined
): BrowserUseRuntimeState {
  if (!patch) return previous
  const next: BrowserUseRuntimeState = { ...previous }
  const currentUrl = asNonEmptyString(patch.current_url) || asNonEmptyString(patch.url)
  const currentTitle = asNonEmptyString(patch.current_title) || asNonEmptyString(patch.title)
  const currentTargetId = asNonEmptyString(patch.current_target_id) || asNonEmptyString(patch.target_id)
  const runtimeMode = asNonEmptyString(patch.runtime_mode)
  const transport = asNonEmptyString(patch.transport)
  const profileStrategy = asNonEmptyString(patch.profile_strategy)
  const cdpUrl = asNonEmptyString(patch.cdp_url)
  const screenshotUrl = extractScreenshotUrl(patch)
  const error = asNonEmptyString(patch.error)

  if (typeof patch.connected === 'boolean') next.connected = patch.connected
  if (currentUrl) next.current_url = currentUrl
  if (currentTitle) next.current_title = currentTitle
  if (currentTargetId) next.current_target_id = currentTargetId
  if (runtimeMode) next.runtime_mode = runtimeMode
  if (transport) next.transport = transport
  if (profileStrategy) next.profile_strategy = profileStrategy
  if (cdpUrl) next.cdp_url = cdpUrl
  if (typeof patch.interactive_elements === 'number') next.interactive_elements = patch.interactive_elements
  if (typeof patch.tab_count === 'number') next.tab_count = patch.tab_count
  if (screenshotUrl) next.screenshot_url = screenshotUrl
  if (error) next.error = error

  return next
}

export default function BrowserUseRenderer({
  instance,
  isActive = true,
  presentation,
}: BrowserUseRendererProps) {
  const stateRecord = useMemo(
    () => ((instance?.state && typeof instance.state === 'object') ? instance.state : {}) as Record<string, unknown>,
    [instance?.state]
  )
  const sessionId = useMemo(
    () => asNonEmptyString(instance?.sessionId) || asNonEmptyString(stateRecord.session_id),
    [instance?.sessionId, stateRecord.session_id]
  )
  const ownerProfileId = useMemo(
    () => (
      asNonEmptyString(stateRecord.owner_profile_id)
      || asNonEmptyString(stateRecord.owner_id)
      || asNonEmptyString(stateRecord.bound_ai_id)
    ),
    [stateRecord.bound_ai_id, stateRecord.owner_id, stateRecord.owner_profile_id]
  )
  const initialUrl = useMemo(
    () => (
      asNonEmptyString(stateRecord.current_url)
      || asNonEmptyString(stateRecord.url)
      || asNonEmptyString(stateRecord.initial_url)
      || ''
    ),
    [stateRecord.current_url, stateRecord.initial_url, stateRecord.url]
  )
  const authority = useMemo(() => deriveViewportAuthorityContract({
    spatialMode: stateRecord.spatial_mode,
    authorityProfile: stateRecord.authority_profile,
    authorityOwnerKind: stateRecord.authority_owner_kind,
    semanticOwnerId: stateRecord.semantic_owner_id,
    operatorAiId: stateRecord.operator_ai_id,
    handoffPolicy: stateRecord.handoff_policy,
    interruptPolicy: stateRecord.interrupt_policy,
    ownerProfileId: stateRecord.owner_profile_id,
    boundAiId: stateRecord.bound_ai_id,
    currentAiId: stateRecord.bound_ai_id,
  }), [
    stateRecord.authority_owner_kind,
    stateRecord.authority_profile,
    stateRecord.bound_ai_id,
    stateRecord.handoff_policy,
    stateRecord.interrupt_policy,
    stateRecord.operator_ai_id,
    stateRecord.owner_profile_id,
    stateRecord.semantic_owner_id,
    stateRecord.spatial_mode,
  ])
  const authoritySpatialLabel = authority.spatialMode === 'canvas' ? 'Canvas' : 'Dock'
  const authorityProfileLabel = authority.authorityProfile === 'autonomous_terminal' ? 'Autonomous' : 'Collaborative'
  const authorityOwnerLabel = authority.authorityOwnerKind === 'ai_owned' ? 'AI-owned' : 'Human-owned'
  const aiInstances = useStore((state) => (((state as any).aiInstances || []) as Array<Record<string, unknown>>))
  const authorityOwnerId = authority.ownerProfileId || authority.semanticOwnerId || 'unscoped'
  const authorityOperatorId = authority.operatorAiId || 'none'
  const boundAiId = authority.boundAiId || null

  const [urlInput, setUrlInput] = useState(initialUrl)
  const [runtimeState, setRuntimeState] = useState<BrowserUseRuntimeState>({
    current_url: initialUrl || undefined,
    current_title: asNonEmptyString(stateRecord.current_title) || asNonEmptyString(stateRecord.title) || undefined,
  })
  const [viewportStatus, setViewportStatus] = useState(asNonEmptyString(stateRecord.status) || 'pending')
  const [loadError, setLoadError] = useState<string | null>(null)
  const [actionPending, setActionPending] = useState<string | null>(null)

  const [controlPresenceSnapshot, setControlPresenceSnapshot] = useState<BrowserControlPresenceSnapshot>(
    EMPTY_BROWSER_CONTROL_PRESENCE_SNAPSHOT
  )

  useEffect(() => {
    setUrlInput(initialUrl)
  }, [initialUrl])

  useEffect(() => {
    setControlPresenceSnapshot(EMPTY_BROWSER_CONTROL_PRESENCE_SNAPSHOT)
  }, [sessionId])

  const applyActionPayload = useCallback((payload: unknown) => {
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return
    setRuntimeState((previous) => mergeRuntimeState(previous, payload as Record<string, unknown>))
  }, [])

  const loadSessionInfo = useCallback(async () => {
    if (!sessionId) return
    const info = await apiClient.getSessionInfo(sessionId, ownerProfileId)
    setViewportStatus(String(info.status || 'pending'))
    if (info.config && typeof info.config === 'object' && !Array.isArray(info.config)) {
      applyActionPayload(info.config)
    }
  }, [applyActionPayload, ownerProfileId, sessionId])

  const loadLiveState = useCallback(async () => {
    if (!sessionId) return
    const response = await apiClient.viewportAction(sessionId, 'get_state', {}, ownerProfileId)
    if (!response.success) {
      throw new Error(response.error || 'Failed to read Chromium browser state')
    }
    applyActionPayload(response.result)
  }, [applyActionPayload, ownerProfileId, sessionId])

  const refreshScreenshot = useCallback(async () => {
    if (!sessionId) return
    const response = await apiClient.viewportAction(sessionId, 'screenshot', { full: false }, ownerProfileId)
    if (!response.success) {
      throw new Error(response.error || 'Failed to capture Chromium screenshot')
    }
    applyActionPayload(response.result)
  }, [applyActionPayload, ownerProfileId, sessionId])

  const runViewportAction = useCallback(async (
    action: string,
    params: Record<string, unknown> = {},
    options: { refreshState?: boolean; refreshScreenshot?: boolean } = {}
  ) => {
    if (!sessionId) return
    setActionPending(action)
    setLoadError(null)
    try {
      const response = await apiClient.viewportAction(sessionId, action, params, ownerProfileId)
      if (!response.success) {
        throw new Error(response.error || `Browser action failed: ${action}`)
      }
      applyActionPayload(response.result)
      if (options.refreshState !== false) {
        await loadLiveState()
      }
      if (options.refreshScreenshot) {
        await refreshScreenshot()
      }
    } catch (error) {
      setLoadError(error instanceof Error ? error.message : String(error))
    } finally {
      setActionPending(null)
    }
  }, [applyActionPayload, loadLiveState, ownerProfileId, refreshScreenshot, sessionId])


  useEffect(() => {
    if (!isActive || !sessionId) return
    let cancelled = false
    const abortController = new AbortController()

    const bootstrap = async () => {
      try {
        setLoadError(null)
        await loadSessionInfo()
        await loadLiveState()
      } catch (error) {
        if (!cancelled) {
          setLoadError(error instanceof Error ? error.message : String(error))
        }
      }

      try {
        await apiClient.subscribeViewportStream(
          sessionId,
          (sseEvent) => {
            if (cancelled) return
            const eventType = sseEvent.event
            const eventData = sseEvent.data && typeof sseEvent.data === 'object' && !Array.isArray(sseEvent.data)
              ? sseEvent.data as Record<string, unknown>
              : undefined

            if (eventType === 'status_change') {
              const nextStatus = asNonEmptyString(eventData?.status)
              if (nextStatus) setViewportStatus(nextStatus)
              return
            }
            if (eventType === 'browser_state' || eventType === 'browser_update' || eventType === 'state_update') {
              applyActionPayload(eventData)
              return
            }
            if (eventType === 'viewport_state_update') {
              const innerState = eventData?.state
              if (innerState && typeof innerState === 'object' && !Array.isArray(innerState)) {
                const browserControlEvent = parseBrowserControlPresenceEvent(innerState)
                if (browserControlEvent) {
                  setControlPresenceSnapshot((current) => reduceBrowserControlPresenceSnapshot(current, browserControlEvent))
                }
                applyActionPayload(innerState as Record<string, unknown>)
              }
              return
            }
            if (eventType === 'error' || eventType === 'viewport_error') {
              const message = asNonEmptyString(eventData?.message) || asNonEmptyString(eventData?.error)
              if (message) setLoadError(message)
              return
            }
            if (eventType === 'session_closed') {
              setViewportStatus('stopped')
            }
          },
          abortController.signal,
          ownerProfileId,
          boundAiId,
        )
      } catch (error) {
        if (!cancelled) {
          const message = error instanceof Error ? error.message : String(error)
          if (message && message !== 'This operation was aborted') {
            setLoadError(message)
          }
        }
      }
    }

    void bootstrap()

    return () => {
      cancelled = true
      abortController.abort()
    }
  }, [applyActionPayload, boundAiId, isActive, loadLiveState, loadSessionInfo, ownerProfileId, sessionId])

  const currentUrl = runtimeState.current_url || initialUrl || ''
  const currentTitle = runtimeState.current_title || instance?.title || 'Chromium Browser'
  const isConnected = runtimeState.connected === true
  const screenshotUrl = runtimeState.screenshot_url || null

  const handleNavigate = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const normalizedUrl = asNonEmptyString(urlInput)
    if (!normalizedUrl) return
    await runViewportAction('navigate', { url: normalizedUrl }, { refreshState: true, refreshScreenshot: true })
  }

  if (!sessionId) {
    return (
      <div className="h-full flex flex-col items-center justify-center gap-3 p-8 text-ide-muted" style={{ backgroundColor: 'var(--viewport-surface)' }}>
        <AlertCircle className="w-8 h-8 text-amber-400" />
        <div className="text-lg font-semibold text-white">Chromium session not attached</div>
        <div className="max-w-xl text-center text-sm leading-relaxed">
          This browser viewport is reserved for Chromium/browser_use-owned sessions.
          The local tab exists, but no canonical browser runtime session has been bound yet.
        </div>
      </div>
    )
  }

  return (
    <div
      className="h-full flex flex-col"
      style={{ backgroundColor: 'var(--viewport-surface)' }}
      data-browser-presentation={presentation?.immersive ? 'immersive' : 'standard'}
    >
      <div className="border-b border-ide-border/70 px-3 py-2 flex flex-col gap-2 bg-black/20">
        {!presentation?.immersive && (
          <div className="flex items-center gap-2 text-xs text-ide-muted">
            <span className={`inline-flex items-center rounded-full px-2 py-0.5 font-medium ${isConnected ? 'bg-emerald-500/15 text-emerald-300' : 'bg-amber-500/15 text-amber-300'}`}>
              {isConnected ? 'Chromium Connected' : 'Chromium Pending'}
            </span>
            {runtimeState.runtime_mode ? <span>mode: {runtimeState.runtime_mode}</span> : null}
            {runtimeState.transport ? <span>transport: {runtimeState.transport}</span> : null}
            {typeof runtimeState.tab_count === 'number' ? <span>tabs: {runtimeState.tab_count}</span> : null}
            {typeof runtimeState.interactive_elements === 'number' ? <span>interactive: {runtimeState.interactive_elements}</span> : null}
          </div>
        )}

        <form className="flex items-center gap-2" onSubmit={handleNavigate}>
          <button
            type="button"
            className="px-2 py-2 rounded-md border border-ide-border/70 text-ide-muted hover:text-white hover:border-ide-accent/40 disabled:opacity-50"
            onClick={() => void runViewportAction('go_back', {}, { refreshState: true, refreshScreenshot: true })}
            disabled={!sessionId || Boolean(actionPending)}
            aria-label="Go back"
          >
            <ArrowLeft className="w-4 h-4" />
          </button>
          <button
            type="button"
            className="px-2 py-2 rounded-md border border-ide-border/70 text-ide-muted hover:text-white hover:border-ide-accent/40 disabled:opacity-50"
            onClick={() => void runViewportAction('go_forward', {}, { refreshState: true, refreshScreenshot: true })}
            disabled={!sessionId || Boolean(actionPending)}
            aria-label="Go forward"
          >
            <ArrowRight className="w-4 h-4" />
          </button>
          <button
            type="button"
            className="px-2 py-2 rounded-md border border-ide-border/70 text-ide-muted hover:text-white hover:border-ide-accent/40 disabled:opacity-50"
            onClick={() => void runViewportAction('reload', {}, { refreshState: true, refreshScreenshot: true })}
            disabled={!sessionId || Boolean(actionPending)}
            aria-label="Reload"
          >
            <RefreshCw className={`w-4 h-4 ${actionPending === 'reload' ? 'animate-spin' : ''}`} />
          </button>
          <div className="flex-1 flex items-center gap-2 rounded-md border border-ide-border/70 bg-black/20 px-3">
            <Globe2 className="w-4 h-4 text-ide-muted shrink-0" />
            <input
              className="flex-1 bg-transparent py-2 text-sm text-white outline-none"
              value={urlInput}
              onChange={(event) => setUrlInput(event.target.value)}
              placeholder="https://example.com"

              spellCheck={false}
            />
          </div>
          <button
            type="submit"
            className="px-3 py-2 rounded-md bg-ide-accent text-black font-medium disabled:opacity-50"
            disabled={!sessionId || Boolean(actionPending)}
          >
            {actionPending === 'navigate' ? 'Opening…' : 'Open'}
          </button>
          {!presentation?.immersive && (
            <button
              type="button"
              className="px-2 py-2 rounded-md border border-ide-border/70 text-ide-muted hover:text-white hover:border-ide-accent/40 disabled:opacity-50"
              onClick={() => void refreshScreenshot()}
              disabled={!sessionId || Boolean(actionPending)}
              aria-label="Capture screenshot"
            >
              {actionPending === 'screenshot' ? <Loader2 className="w-4 h-4 animate-spin" /> : <Camera className="w-4 h-4" />}
            </button>
          )}
        </form>
      </div>

      <div className={`flex-1 min-h-0 grid ${presentation?.immersive ? 'grid-cols-1' : 'grid-cols-[minmax(0,1fr)_320px]'}`}>
        <div className={`relative min-h-0 flex flex-col ${presentation?.immersive ? '' : 'border-r border-ide-border/60'}`}>
          {!presentation?.immersive && (
            <div className="px-4 py-3 border-b border-ide-border/60">
              <div className="text-sm font-semibold text-white truncate">{currentTitle}</div>
              <div className="text-xs text-ide-muted truncate">{currentUrl || 'No URL yet'}</div>
            </div>
          )}

          <div className="flex-1 min-h-0 overflow-auto bg-black/20">
            <BrowserControlOverlay
              snapshot={controlPresenceSnapshot}
              aiInstances={aiInstances}
              isActive={isActive}
            />
            {screenshotUrl ? (
              <div className="p-4 h-full overflow-auto">
                <img
                  src={screenshotUrl}
                  alt={currentTitle}
                  className="max-w-full rounded-lg border border-ide-border/60 mx-auto"
                />
              </div>
            ) : (
              <div className="h-full flex flex-col items-center justify-center gap-3 text-ide-muted p-8">
                <Camera className="w-8 h-8" />
                <div className="text-lg font-semibold text-white">Chromium managed viewport</div>
                <div className="max-w-lg text-center text-sm leading-relaxed">
                  This browser session is already running under the Chromium/browser_use owner.
                  Use the toolbar to navigate or capture the current page snapshot.
                </div>
              </div>
            )}
          </div>
        </div>

        {!presentation?.immersive && (
        <aside className="min-h-0 overflow-auto p-4 flex flex-col gap-4 bg-black/10">
          <section className="rounded-lg border border-ide-border/60 bg-black/20 p-3">
            <div className="text-xs uppercase tracking-wide text-ide-muted mb-2">Runtime</div>
            <div
              data-testid="browser-use-authority-pill"
              className="mb-3 rounded-full border px-3 py-2 text-xs"
              style={{
                borderColor: authority.authorityProfile === 'autonomous_terminal'
                  ? 'rgba(96, 165, 250, 0.45)'
                  : 'rgba(167, 139, 250, 0.42)',
                background: authority.authorityProfile === 'autonomous_terminal'
                  ? 'linear-gradient(135deg, rgba(59, 130, 246, 0.14), rgba(16, 185, 129, 0.08))'
                  : 'linear-gradient(135deg, rgba(167, 139, 250, 0.12), rgba(251, 191, 36, 0.08))',
              }}
              title={`Authority · ${authoritySpatialLabel} · ${authorityProfileLabel} · ${authorityOwnerLabel} · owner ${authorityOwnerId} · op ${authorityOperatorId} · ${authority.handoffPolicy} · ${authority.interruptPolicy}`}
            >
              <div className="font-medium text-white">{authoritySpatialLabel} · {authorityProfileLabel}</div>
              <div className="mt-1 text-ide-muted">{authorityOwnerLabel} · owner {authorityOwnerId} · op {authorityOperatorId}</div>
              <div className="mt-1 text-ide-muted">handoff {authority.handoffPolicy} · interrupt {authority.interruptPolicy}</div>
            </div>
            <dl className="grid grid-cols-[96px_minmax(0,1fr)] gap-y-2 gap-x-3 text-sm">
              <dt className="text-ide-muted">Owner</dt>
              <dd className="text-white">browser_use</dd>
              <dt className="text-ide-muted">Status</dt>
              <dd className="text-white">{viewportStatus}</dd>
              <dt className="text-ide-muted">Session</dt>
              <dd className="text-white break-all">{sessionId}</dd>
              {runtimeState.cdp_url ? (
                <>
                  <dt className="text-ide-muted">CDP</dt>
                  <dd className="text-white break-all">{runtimeState.cdp_url}</dd>
                </>
              ) : null}
            </dl>
          </section>

          <section className="rounded-lg border border-ide-border/60 bg-black/20 p-3">
            <div className="text-xs uppercase tracking-wide text-ide-muted mb-2">Page</div>
            <div className="flex flex-col gap-2 text-sm text-white">
              <div className="break-all">{currentUrl || 'No page loaded yet'}</div>
              {currentUrl ? (
                <a
                  href={currentUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 text-ide-accent hover:underline"
                >
                  Open in external browser
                  <ExternalLink className="w-3.5 h-3.5" />
                </a>
              ) : null}
            </div>
          </section>

          {loadError ? (
            <section className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-200">
              <div className="font-semibold mb-1">Chromium runtime error</div>
              <div className="break-words">{loadError}</div>
            </section>
          ) : null}
        </aside>
        )}
      </div>
    </div>
  )
}

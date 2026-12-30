import { lazy, memo, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, ChevronLeft, ChevronRight, Loader2 } from 'lucide-react'

import apiClient from '../../../api/client'
import { useTranslation } from '../../../locales'
import useStore from '../../../stores/useStore'
import type { ViewportInstance } from '../../../types/viewport'
import AppHub from './AppHub'
import { projectViewportAppDetail } from './appRegistryProjection'

const ArtifactRenderer = lazy(() => import('./ArtifactRenderer'))
const ProjectRenderer = lazy(() => import('./ProjectRenderer'))

interface AppRendererProps {
  instance: ViewportInstance
  isActive: boolean
}

/**
 * AppRenderer
 *
 * Unified renderer for App viewports. Persisted single-artifact apps are
 * hydrated from the account-owned backend registry before executable source is
 * rendered. Project and live-streaming paths retain their existing behavior.
 */
function AppRenderer({ instance, isActive }: AppRendererProps) {
  const { t } = useTranslation()
  const updateViewportState = useStore((state) => state.updateViewportState)
  const renameViewport = useStore((state) => state.renameViewport)
  const appId = String(instance.state?.app_id || '').trim()
  const isStreaming = instance.state?.isStreaming === true
  const isProject =
    instance.state?.mode === 'directory' ||
    instance.state?.project !== undefined ||
    String(instance.state?.viewport_id || '').startsWith('project_')
  const shouldHydrateRegistry = !isProject && Boolean(appId) && !isStreaming
  const registryRefreshNonce = String(instance.state?.registry_refresh_nonce || '')
  const [hydratedSnapshot, setHydratedSnapshot] = useState<{
    nonce: string
    state: Record<string, unknown>
  } | null>(null)
  const [hydrationFailed, setHydrationFailed] = useState(false)
  const [versionState, setVersionState] = useState<{
    nonce: string
    appId: string
    currentVersion: number
    totalVersions: number
    displayedVersion: number
    targetVersion: number
  } | null>(null)
  const [historicalSnapshot, setHistoricalSnapshot] = useState<{
    nonce: string
    appId: string
    version: number
    state: Record<string, unknown>
  } | null>(null)
  const [versionLoading, setVersionLoading] = useState(false)
  const [versionError, setVersionError] = useState<number | null>(null)
  const [artifactDirty, setArtifactDirty] = useState(false)
  const requestGenerationRef = useRef(0)
  const requestIdentity = `${appId}:${registryRefreshNonce}`
  const requestIdentityRef = useRef(requestIdentity)
  requestIdentityRef.current = requestIdentity

  useEffect(() => {
    const generation = ++requestGenerationRef.current
    if (!shouldHydrateRegistry) {
      setHydratedSnapshot(null)
      setHydrationFailed(false)
      setVersionState(null)
      setHistoricalSnapshot(null)
      setVersionLoading(false)
      setVersionError(null)
      setArtifactDirty(false)
      return
    }
    let cancelled = false
    setHydratedSnapshot(null)
    setHydrationFailed(false)
    setVersionState(null)
    setHistoricalSnapshot(null)
    setVersionLoading(false)
    setVersionError(null)
    setArtifactDirty(false)

    void apiClient.getViewportApp(appId)
      .then((detail) => {
        if (cancelled || generation !== requestGenerationRef.current || requestIdentityRef.current !== requestIdentity) return
        const projected = projectViewportAppDetail(detail)
        const currentVersion = Math.max(1, detail.version || 1)
        setHydratedSnapshot({ nonce: registryRefreshNonce, state: projected })
        setVersionState({
          nonce: registryRefreshNonce,
          appId,
          currentVersion,
          totalVersions: currentVersion,
          displayedVersion: currentVersion,
          targetVersion: currentVersion,
        })
        updateViewportState(instance.id, projected)
        renameViewport(instance.id, detail.title)

        void apiClient.listViewportAppVersions(appId)
          .then((versions) => {
            if (cancelled || generation !== requestGenerationRef.current || requestIdentityRef.current !== requestIdentity) return
            if (versions.current_version !== currentVersion) {
              console.warn('[AppRenderer] Registry head changed during hydration; keeping the loaded snapshot identity.')
              return
            }
            const totalVersions = Math.max(currentVersion, versions.versions.length)
            setVersionState((current) => current && current.nonce === registryRefreshNonce && current.appId === appId
              ? { ...current, totalVersions }
              : current)
          })
          .catch((error) => {
            console.warn('[AppRenderer] Failed to list persisted app versions; using latest version metadata:', error)
          })
      })
      .catch((error) => {
        if (cancelled || generation !== requestGenerationRef.current || requestIdentityRef.current !== requestIdentity) return
        console.error('[AppRenderer] Failed to hydrate persisted app:', error)
        setHydrationFailed(true)
      })

    return () => {
      cancelled = true
      requestGenerationRef.current += 1
    }
  }, [appId, instance.id, registryRefreshNonce, renameViewport, requestIdentity, shouldHydrateRegistry, updateViewportState])

  const hydratedState = hydratedSnapshot?.nonce === registryRefreshNonce
    ? hydratedSnapshot.state
    : null
  const activeVersionState = versionState?.nonce === registryRefreshNonce && versionState.appId === appId
    ? versionState
    : null
  const activeHistoricalState = historicalSnapshot?.nonce === registryRefreshNonce
    && historicalSnapshot.appId === appId
    && historicalSnapshot.version === activeVersionState?.displayedVersion
    ? historicalSnapshot.state
    : null
  const displayedState = activeHistoricalState || hydratedState
  const displayedVersion = activeVersionState?.displayedVersion || 1
  const currentVersion = activeVersionState?.currentVersion || displayedVersion
  const targetVersion = activeVersionState?.targetVersion || displayedVersion
  const isHistoricalVersion = Boolean(activeVersionState && displayedVersion !== currentVersion)

  const selectVersion = useCallback((requestedVersion: number, skipDirtyGuard = false) => {
    if (!activeVersionState || versionLoading) return
    const boundedVersion = Math.min(activeVersionState.currentVersion, Math.max(1, requestedVersion))
    if (boundedVersion === activeVersionState.displayedVersion) return
    if (!skipDirtyGuard && artifactDirty && !window.confirm(t('viewport.appHub.versions.discardDirtyConfirm'))) {
      return
    }

    const generation = ++requestGenerationRef.current
    const identity = requestIdentity
    setVersionLoading(boundedVersion !== activeVersionState.currentVersion)
    setVersionError(null)
    setVersionState((current) => current && current.nonce === registryRefreshNonce && current.appId === appId
      ? { ...current, targetVersion: boundedVersion }
      : current)

    if (boundedVersion === activeVersionState.currentVersion) {
      setHistoricalSnapshot(null)
      setVersionState((current) => current && current.nonce === registryRefreshNonce && current.appId === appId
        ? { ...current, displayedVersion: boundedVersion, targetVersion: boundedVersion }
        : current)
      setVersionLoading(false)
      setArtifactDirty(false)
      return
    }

    void apiClient.getViewportAppVersion(appId, boundedVersion)
      .then((detail) => {
        if (generation !== requestGenerationRef.current || requestIdentityRef.current !== identity) return
        setHistoricalSnapshot({
          nonce: registryRefreshNonce,
          appId,
          version: boundedVersion,
          state: projectViewportAppDetail(detail),
        })
        setVersionState((current) => current && current.nonce === registryRefreshNonce && current.appId === appId
          ? {
              ...current,
              currentVersion: current.currentVersion,
              totalVersions: current.totalVersions,
              displayedVersion: boundedVersion,
              targetVersion: boundedVersion,
            }
          : current)
        setVersionLoading(false)
        setArtifactDirty(false)
      })
      .catch((error) => {
        if (generation !== requestGenerationRef.current || requestIdentityRef.current !== identity) return
        console.error(`[AppRenderer] Failed to load persisted app version ${boundedVersion}:`, error)
        setVersionState((current) => current && current.nonce === registryRefreshNonce && current.appId === appId
          ? { ...current, targetVersion: current.displayedVersion }
          : current)
        setVersionLoading(false)
        setVersionError(boundedVersion)
      })
  }, [activeVersionState, appId, artifactDirty, registryRefreshNonce, requestIdentity, t, versionLoading])

  const versionNavigator = activeVersionState ? (
    <div className="flex items-center gap-1.5 text-xs" data-testid="app-version-navigator">
      <button
        type="button"
        onClick={() => selectVersion(targetVersion - 1)}
        disabled={versionLoading || targetVersion <= 1}
        className="rounded p-1 text-ide-muted hover:bg-ide-hover hover:text-ide-text disabled:cursor-not-allowed disabled:opacity-35"
        title={t('viewport.appHub.versions.previous')}
        aria-label={t('viewport.appHub.versions.previous')}
      >
        <ChevronLeft size={14} />
      </button>
      <span className="min-w-[4.5rem] text-center text-ide-muted">
        {t('viewport.appHub.versions.position', { version: targetVersion, total: activeVersionState.totalVersions })}
      </span>
      {versionLoading && <Loader2 size={12} className="animate-spin text-purple-400" aria-label={t('viewport.appHub.versions.loading')} />}
      <span className={`rounded px-1.5 py-0.5 text-[10px] ${isHistoricalVersion ? 'bg-amber-500/15 text-amber-300' : 'bg-emerald-500/15 text-emerald-300'}`}>
        {isHistoricalVersion ? t('viewport.appHub.versions.readOnly') : t('viewport.appHub.versions.latest')}
      </span>
      <button
        type="button"
        onClick={() => selectVersion(targetVersion + 1)}
        disabled={versionLoading || targetVersion >= currentVersion}
        className="rounded p-1 text-ide-muted hover:bg-ide-hover hover:text-ide-text disabled:cursor-not-allowed disabled:opacity-35"
        title={t('viewport.appHub.versions.next')}
        aria-label={t('viewport.appHub.versions.next')}
      >
        <ChevronRight size={14} />
      </button>
      {versionError !== null && (
        <span className="ml-1 inline-flex items-center gap-1 text-red-400" role="alert">
          <AlertTriangle size={12} />
          <span>{t('viewport.appHub.versions.loadFailed', { version: versionError })}</span>
          <button
            type="button"
            onClick={() => selectVersion(versionError, true)}
            className="rounded px-1.5 py-0.5 font-medium hover:bg-red-500/15"
          >
            {t('viewport.appHub.versions.retry')}
          </button>
        </span>
      )}
    </div>
  ) : null
  const resolvedInstance = useMemo<ViewportInstance>(() => ({
    ...instance,
    state: displayedState || instance.state,
  }), [displayedState, instance])
  const hasArtifactContent = typeof resolvedInstance.state?.content === 'string'
    && resolvedInstance.state.content.trim().length > 0

  if (isProject) {
    return (
      <Suspense fallback={<div className="flex h-full w-full items-center justify-center text-ide-muted">Loading project workspace...</div>}>
        <ProjectRenderer instance={instance} isActive={isActive} />
      </Suspense>
    )
  }

  if (shouldHydrateRegistry && !hydratedState) {
    return (
      <div className="flex h-full w-full items-center justify-center bg-ide-bg px-6 text-center">
        <div className="max-w-md rounded-xl border border-ide-border bg-ide-panel p-6 text-sm text-ide-muted">
          {hydrationFailed ? (
            t('viewport.appHub.errors.hydrationFailed')
          ) : (
            <span className="inline-flex items-center gap-2">
              <Loader2 size={16} className="animate-spin" />
              {t('viewport.appHub.hydrating')}
            </span>
          )}
        </div>
      </div>
    )
  }

  if (hasArtifactContent) {
    return (
      <Suspense fallback={<div className="flex h-full w-full items-center justify-center text-ide-muted">Loading artifact workspace...</div>}>
        <ArtifactRenderer
          instance={resolvedInstance}
          isActive={isActive}
          headerAccessory={versionNavigator}
          readOnly={isHistoricalVersion}
          onDirtyStateChange={setArtifactDirty}
        />
      </Suspense>
    )
  }

  return <AppHub currentInstanceId={instance.id} />
}

export default memo(AppRenderer)

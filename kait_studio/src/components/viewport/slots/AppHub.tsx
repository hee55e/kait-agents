import { memo, useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from 'react'
import { Clock3, Layers, PanelsTopLeft, RefreshCw, Search, Sparkles, X } from 'lucide-react'
import { shallow } from 'zustand/shallow'

import apiClient from '../../../api/client'
import type { ViewportAppDetail, ViewportAppSummary } from '../../../api/uiRuntime.contract'
import { useTranslation, type TranslationKey } from '../../../locales'
import useStore from '../../../stores/useStore'
import AppGalleryCard from './AppGalleryCard'
import {
  filterViewportApps,
  getViewportAppTypes,
  type AppHubScope,
} from './appHubModel'
import { ViewportAppDetailCache } from './appDetailCache'

import { AppPreviewStartScheduler } from './appPreviewStartScheduler'
import { projectViewportAppDetail } from './appRegistryProjection'
import { buildCanvasViewportScopeKey, resolveCanvasViewportScopeKey } from '../canvasBinding'
import { useViewportLocalBinding } from '../ViewportLocalProvider'
import { buildViewportAuthorityState } from '../viewportAuthorityProfile'

interface AppHubProps {
  currentInstanceId: string
}

type AppHubError =
  | { kind: 'load' }
  | { kind: 'open' | 'delete'; title: string }

function getAppHubErrorMessage(
  error: AppHubError,
  t: ReturnType<typeof useTranslation>['t'],
): string {
  if (error.kind === 'load') return t('viewport.appHub.errors.loadFailed')
  if (error.kind === 'open') return t('viewport.appHub.errors.openFailed', { title: error.title })
  return t('viewport.appHub.errors.deleteFailed', { title: error.title })
}

const SCOPE_OPTIONS: Array<{
  id: AppHubScope
  labelKey: TranslationKey
  icon: typeof Layers
}> = [
  { id: 'all', labelKey: 'viewport.appHub.scopes.all', icon: Layers },
  { id: 'recent', labelKey: 'viewport.appHub.scopes.recent', icon: Clock3 },
  { id: 'open', labelKey: 'viewport.appHub.scopes.open', icon: PanelsTopLeft },
]

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

function AppHubLoadingState() {
  const { t } = useTranslation()

  return (
    <div className="space-y-5" aria-label={t('viewport.appHub.loading')}>
      <div className="grid overflow-hidden rounded-xl bg-ide-panel ring-1 ring-inset md:grid-cols-[minmax(0,1.35fr)_minmax(220px,.65fr)]">
        <div className="h-44 animate-pulse bg-ide-sidebar md:h-48" />
        <div className="hidden animate-pulse bg-ide-panel md:block" />
      </div>
      <div
        className="grid gap-x-3 gap-y-5"
        style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(min(100%, 15rem), 1fr))' }}
      >
        {[0, 1, 2].map((item) => (
          <div key={item}>
            <div className="aspect-[16/10] animate-pulse rounded-xl bg-ide-sidebar ring-1 ring-inset" />
            <div className="mx-1 mt-2.5 h-10 animate-pulse rounded-lg bg-ide-panel" />
          </div>
        ))}
      </div>
      <span className="sr-only">{t('viewport.appHub.loading')}</span>
    </div>
  )
}

function AppHub({ currentInstanceId }: AppHubProps) {
  const { t } = useTranslation()
  const localBinding = useViewportLocalBinding()
  const canvasNodeId = normalizeText(localBinding.canvasNodeId)
  const canvasBindMode = localBinding.bindMode
  const canvasTargetAiId = normalizeText(localBinding.aiId)
  const canvasTargetAiName = normalizeText(localBinding.aiName)
  const isCanvasScoped = Boolean(localBinding.isCanvasScoped && canvasNodeId)
  const canvasScopeKey = useMemo(() => buildCanvasViewportScopeKey({
    canvasNodeId,
    canvasBindMode,
    canvasTargetAiId,
  }), [canvasBindMode, canvasNodeId, canvasTargetAiId])
  const {
    viewportInstances,
    activateViewport,
    closeViewport,
    createViewportInstance,
    renameViewport,
    updateViewportState,
  } = useStore(
    (state) => ({
      viewportInstances: state.viewportInstances,
      activateViewport: state.activateViewport,
      closeViewport: state.closeViewport,
      createViewportInstance: state.createViewportInstance,
      renameViewport: state.renameViewport,
      updateViewportState: state.updateViewportState,
    }),
    shallow,
  )
  const [apps, setApps] = useState<ViewportAppSummary[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<AppHubError | null>(null)
  const [pendingAppId, setPendingAppId] = useState<string | null>(null)
  const [searchQuery, setSearchQuery] = useState('')
  const [scope, setScope] = useState<AppHubScope>('all')
  const [typeFilter, setTypeFilter] = useState('all')
  const deferredSearchQuery = useDeferredValue(searchQuery)

  const appDetailCacheRef = useRef(new ViewportAppDetailCache())

  const previewStartScheduler = useMemo(() => new AppPreviewStartScheduler(2), [])

  const loadApps = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const response = await apiClient.listViewportApps()
      appDetailCacheRef.current.retain(response.apps)
      setApps(response.apps)
    } catch (loadError) {
      console.error('[AppHub] Failed to load persisted apps:', loadError)
      setError({ kind: 'load' })
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadApps()
  }, [loadApps])

  const loadAppDetail = useCallback((app: ViewportAppSummary): Promise<ViewportAppDetail> => (
    appDetailCacheRef.current.load(app, (appId) => apiClient.getViewportApp(appId))
  ), [])


  const requestPreviewStart = useCallback(
    (priority = 0) => previewStartScheduler.request(priority),
    [previewStartScheduler],
  )

  const isInstanceInCurrentScope = useCallback((state: Record<string, unknown>): boolean => {
    const instanceCanvasNodeId = normalizeText(state.canvas_node_id)
    if (!isCanvasScoped) return !instanceCanvasNodeId
    if (instanceCanvasNodeId !== canvasNodeId) return false

    const instanceScopeKey = resolveCanvasViewportScopeKey(state)
    if (instanceScopeKey && canvasScopeKey) return instanceScopeKey === canvasScopeKey

    const instanceBindMode = normalizeText(state.bind_mode) || 'global'
    const instanceBoundAiId = normalizeText(state.bound_ai_id)
    const expectedBoundAiId = canvasBindMode === 'pinned' ? canvasTargetAiId : ''
    return instanceBindMode === canvasBindMode && instanceBoundAiId === expectedBoundAiId
  }, [canvasBindMode, canvasNodeId, canvasScopeKey, canvasTargetAiId, isCanvasScoped])

  const buildScopedAppState = useCallback((baseState: Record<string, unknown>): Record<string, unknown> => {
    if (!isCanvasScoped) return baseState

    const nextState: Record<string, unknown> = {
      ...baseState,
      ...buildViewportAuthorityState({
        spatialMode: 'canvas',
        canvasNodeId,
        canvasBindMode,
        canvasTargetAiId,
        currentAiId: canvasTargetAiId,
        ownerProfileId: normalizeText(baseState.owner_profile_id),
        boundAiId: normalizeText(baseState.bound_ai_id),
      }),
      canvas_node_id: canvasNodeId,
      bind_mode: canvasBindMode,
      canvas_scope_key: canvasScopeKey || null,
    }

    if (canvasBindMode === 'pinned' && canvasTargetAiId) {
      nextState.bound_ai_id = canvasTargetAiId
      if (canvasTargetAiName) nextState.bound_ai_name = canvasTargetAiName
    } else {
      nextState.bound_ai_id = null
      nextState.bound_ai_name = null
    }
    return nextState
  }, [canvasBindMode, canvasNodeId, canvasScopeKey, canvasTargetAiId, canvasTargetAiName, isCanvasScoped])

  const openInstanceByAppId = useMemo(() => {
    const entries = viewportInstances
      .filter((instance) => (
        instance.type === 'app'
        && instance.id !== currentInstanceId
        && isInstanceInCurrentScope((instance.state || {}) as Record<string, unknown>)
      ))
      .map((instance) => [String(instance.state?.app_id || ''), instance.id] as const)
      .filter(([appId]) => Boolean(appId))
    return new Map(entries)
  }, [currentInstanceId, isInstanceInCurrentScope, viewportInstances])

  const openAppIds = useMemo(
    () => new Set(openInstanceByAppId.keys()),
    [openInstanceByAppId],
  )
  const appTypes = useMemo(() => getViewportAppTypes(apps), [apps])
  const visibleApps = useMemo(
    () => filterViewportApps(apps, {
      query: deferredSearchQuery,
      scope,
      type: typeFilter,
      openAppIds,
    }),
    [apps, deferredSearchQuery, openAppIds, scope, typeFilter],
  )
  const hasActiveFilters = Boolean(searchQuery.trim()) || Boolean(deferredSearchQuery.trim()) || scope !== 'all' || typeFilter !== 'all'
  const showFeaturedApp = !hasActiveFilters
  const featuredApp = showFeaturedApp ? visibleApps[0] || null : null
  const galleryApps = featuredApp ? visibleApps.slice(1) : visibleApps

  const clearFilters = useCallback(() => {
    setSearchQuery('')
    setScope('all')
    setTypeFilter('all')
  }, [])

  const openApp = useCallback(async (app: ViewportAppSummary) => {
    setPendingAppId(app.app_id)
    setError(null)
    try {
      const detail = await loadAppDetail(app)
      const nextState = buildScopedAppState(projectViewportAppDetail(detail))
      const existingInstanceId = openInstanceByAppId.get(app.app_id)
      if (existingInstanceId) {
        updateViewportState(existingInstanceId, nextState)
        renameViewport(existingInstanceId, detail.title)
        activateViewport(existingInstanceId)
        return
      }

      if (isCanvasScoped) {
        const instanceId = createViewportInstance('app', nextState, detail.title, { activate: false })
        if (instanceId) activateViewport(instanceId)
        return
      }

      createViewportInstance('app', nextState, detail.title)
    } catch (openError) {
      console.error('[AppHub] Failed to open persisted app:', openError)
      setError({ kind: 'open', title: app.title })
    } finally {
      setPendingAppId(null)
    }
  }, [activateViewport, buildScopedAppState, createViewportInstance, isCanvasScoped, loadAppDetail, openInstanceByAppId, renameViewport, updateViewportState])

  const deleteApp = useCallback(async (app: ViewportAppSummary) => {
    if (!window.confirm(t('viewport.appHub.confirmDelete', { title: app.title }))) return

    setPendingAppId(app.app_id)
    setError(null)
    try {
      await apiClient.deleteViewportApp(app.app_id)

      appDetailCacheRef.current.invalidateApp(app.app_id)
      setApps((current) => current.filter((item) => item.app_id !== app.app_id))
      viewportInstances.forEach((instance) => {
        if (instance.type !== 'app' || instance.state?.app_id !== app.app_id) return
        if (instance.pinned) {
          updateViewportState(instance.id, {
            registry_refresh_nonce: Date.now(),
          })
          return
        }
        closeViewport(instance.id)
      })
    } catch (deleteError) {
      console.error('[AppHub] Failed to delete persisted app:', deleteError)
      setError({ kind: 'delete', title: app.title })
    } finally {
      setPendingAppId(null)
    }
  }, [closeViewport, t, updateViewportState, viewportInstances])

  return (
    <div
      className="h-full w-full overflow-auto bg-ide-bg px-4 py-4 sm:px-5 sm:py-5"
      aria-busy={loading}
    >
      <div className="mx-auto w-full max-w-7xl">
        <header className="mb-3 flex min-h-10 items-center gap-3">
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-ide-accent ring-1 ring-inset">
            <Layers size={16} />
          </div>
          <div className="min-w-0">
            <h2 className="text-lg font-semibold tracking-tight text-ide-text">{t('viewport.appHub.title')}</h2>
            <p className="mt-0.5 hidden max-w-2xl truncate text-xs text-ide-muted sm:block">
              {t('viewport.appHub.subtitle')}
            </p>
          </div>
        </header>

        <div className="mb-4 grid gap-2 rounded-xl bg-ide-panel p-2 md:grid-cols-[minmax(0,1fr)_auto_auto] lg:grid-cols-[minmax(240px,1fr)_auto_minmax(112px,auto)_auto] lg:items-center">
          <label className="flex h-9 min-w-0 items-center gap-2 rounded-lg bg-ide-bg px-3 text-ide-muted ring-1 ring-inset transition-colors focus-within:text-ide-text md:col-span-3 lg:col-span-1 motion-reduce:transition-none">
            <Search size={14} className="shrink-0" />
            <span className="sr-only">{t('viewport.appHub.search.label')}</span>
            <input
              type="search"
              value={searchQuery}
              onChange={(event) => setSearchQuery(event.target.value)}
              placeholder={t('viewport.appHub.search.placeholder')}
              className="min-w-0 flex-1 bg-transparent text-sm text-ide-text outline-none"
            />
            {searchQuery && (
              <button
                type="button"
                className="rounded-md p-1 text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text focus-visible:outline-none focus-visible:ring-2 motion-reduce:transition-none"
                onClick={() => setSearchQuery('')}
                aria-label={t('viewport.appHub.search.clear')}
              >
                <X size={13} />
              </button>
            )}
          </label>

          <div className="min-w-0 overflow-x-auto">
            <div className="inline-flex h-9 min-w-max items-center rounded-lg bg-ide-bg p-0.5">
              {SCOPE_OPTIONS.map((option) => {
                const Icon = option.icon
                const active = scope === option.id
                return (
                  <button
                    key={option.id}
                    type="button"
                    className={`inline-flex h-8 items-center gap-1.5 rounded-md px-2.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ide-accent/70 motion-reduce:transition-none ${active
                      ? 'bg-ide-panel text-ide-text'
                      : 'text-ide-muted hover:bg-ide-hover hover:text-ide-text'
                    }`}
                    onClick={() => setScope(option.id)}
                    aria-pressed={active}
                  >
                    <Icon size={12} className={active ? 'text-ide-accent' : ''} />
                    {t(option.labelKey)}
                  </button>
                )
              })}
            </div>
          </div>

          <label className="flex h-9 min-w-0 items-center gap-2 rounded-lg bg-ide-bg px-3 text-xs text-ide-muted ring-1 ring-inset">
            <span className="shrink-0">{t('viewport.appHub.type.label')}</span>
            <select
              value={typeFilter}
              onChange={(event) => setTypeFilter(event.target.value)}
              className="min-w-0 max-w-28 flex-1 truncate bg-transparent text-xs font-medium text-ide-text outline-none"
              aria-label={t('viewport.appHub.type.filterLabel')}
            >
              <option value="all">{t('viewport.appHub.type.all')}</option>
              {appTypes.map((type) => (
                <option key={type} value={type}>{type}</option>
              ))}
            </select>
          </label>

          <div className="flex h-9 items-center justify-end gap-1.5 whitespace-nowrap">
            {!(apps.length === 0 && (loading || error?.kind === 'load')) && (
              <span
                className="px-1 text-xs tabular-nums text-ide-muted"
                aria-label={t('viewport.appHub.savedCount', { count: apps.length })}
                aria-live="polite"
              >
                {visibleApps.length === apps.length
                  ? t('viewport.appHub.counts.all', { count: apps.length })
                  : t('viewport.appHub.counts.filtered', { visible: visibleApps.length, total: apps.length })}
              </span>
            )}
            <button
              type="button"
              className="flex h-8 w-8 items-center justify-center rounded-md text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text focus-visible:outline-none focus-visible:ring-2 disabled:opacity-50 motion-reduce:transition-none"
              onClick={() => void loadApps()}
              disabled={loading}
              title={t('viewport.appHub.refresh')}
              aria-label={t('viewport.appHub.refresh')}
            >
              <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
            </button>
          </div>
        </div>

        {error && (
          <div className="mb-4 rounded-xl border px-4 py-3 text-sm text-ide-error">
            {getAppHubErrorMessage(error, t)}
          </div>
        )}

        {loading && apps.length === 0 ? (
          <AppHubLoadingState />
        ) : apps.length === 0 && error?.kind === 'load' ? null : apps.length === 0 ? (
          <div className="rounded-xl border border-dashed border-ide-border px-6 py-10 text-center">
            <Sparkles size={30} className="mx-auto mb-3" />
            <p className="text-sm text-ide-muted">
              {t('viewport.appHub.empty.registry')}
            </p>
          </div>
        ) : visibleApps.length === 0 ? (
          <div className="rounded-xl border border-dashed border-ide-border px-6 py-10 text-center">
            <Search size={28} className="mx-auto mb-3" />
            <p className="text-sm font-medium text-ide-text">{t('viewport.appHub.empty.filteredTitle')}</p>
            <p className="mt-1 text-xs text-ide-muted">{t('viewport.appHub.empty.filteredDescription')}</p>
            {hasActiveFilters && (
              <button
                type="button"
                className="mt-4 rounded-lg px-3 py-2 text-xs font-medium text-ide-accent transition-colors focus-visible:outline-none focus-visible:ring-2 motion-reduce:transition-none"
                onClick={clearFilters}
              >
                {t('viewport.appHub.empty.showAll')}
              </button>
            )}
          </div>
        ) : (
          <div className="space-y-5">
            {featuredApp && (
              <section aria-labelledby="featured-app-heading">
                <h3 id="featured-app-heading" className="mb-2 text-sm font-semibold text-ide-text">
                  {t('viewport.appHub.sections.featuredTitle')}
                </h3>
                <AppGalleryCard
                  app={featuredApp}
                  featured
                  isOpen={openInstanceByAppId.has(featuredApp.app_id)}
                  isPending={pendingAppId === featuredApp.app_id}
                  loadDetail={loadAppDetail}

                  requestPreviewStart={requestPreviewStart}
                  onOpen={openApp}
                  onDelete={deleteApp}
                />
              </section>
            )}

            {galleryApps.length > 0 && (
              <section aria-labelledby="app-gallery-heading">
                <div className="mb-2.5 flex items-end justify-between gap-3">
                  <div className="min-w-0">
                    <h3 id="app-gallery-heading" className="text-sm font-semibold text-ide-text">
                      {t('viewport.appHub.sections.galleryTitle')}
                    </h3>
                    <p className="mt-0.5 truncate text-xs text-ide-muted">
                      {t('viewport.appHub.sections.galleryDescription')}
                    </p>
                  </div>
                  <span className="shrink-0 text-xs tabular-nums text-ide-muted">
                    {t('viewport.appHub.sections.galleryCount', { count: galleryApps.length })}
                  </span>
                </div>
                <div
                  className="grid gap-x-3 gap-y-5"
                  style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(min(100%, 15rem), 1fr))' }}
                >
                  {galleryApps.map((app) => (
                    <AppGalleryCard
                      key={app.app_id}
                      app={app}
                      isOpen={openInstanceByAppId.has(app.app_id)}
                      isPending={pendingAppId === app.app_id}
                      loadDetail={loadAppDetail}

                      requestPreviewStart={requestPreviewStart}
                      onOpen={openApp}
                      onDelete={deleteApp}
                    />
                  ))}
                </div>
              </section>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

export default memo(AppHub)

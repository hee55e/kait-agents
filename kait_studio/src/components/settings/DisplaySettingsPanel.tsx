import { useCallback, useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import { CheckCircle2, ExternalLink, Maximize2, Monitor, RefreshCw, Ruler, ScanLine, ScreenShare, XCircle, ZoomIn } from 'lucide-react'

import { useTranslation, type TranslationKey } from '../../locales'

type DisplayHostBridge = KaitDisplayHostAPI

type HostActionResult = {
  success: boolean
  error?: string
}

type PlacementMode = NonNullable<KaitDisplayPlacementOptions['placement']>
type BoundsField = 'x' | 'y' | 'width' | 'height'

const PLACEMENT_OPTIONS: PlacementMode[] = [
  'center',
  'top-left',
  'top-right',
  'bottom-left',
  'bottom-right',
  'fill-work-area',
]

const BOUNDS_LABEL_KEYS: Record<BoundsField, TranslationKey> = {
  x: 'userSettings.display.bounds.x',
  y: 'userSettings.display.bounds.y',
  width: 'userSettings.display.bounds.width',
  height: 'userSettings.display.bounds.height',
}

const PLACEMENT_LABEL_KEYS: Record<PlacementMode, TranslationKey> = {
  center: 'userSettings.display.placement.options.center',
  'top-left': 'userSettings.display.placement.options.topLeft',
  'top-right': 'userSettings.display.placement.options.topRight',
  'bottom-left': 'userSettings.display.placement.options.bottomLeft',
  'bottom-right': 'userSettings.display.placement.options.bottomRight',
  'fill-work-area': 'userSettings.display.placement.options.fillWorkArea',
}

const POLICY_OPERATION_LABEL_KEYS: Record<string, TranslationKey> = {
  orientationChange: 'userSettings.display.policy.operations.orientationChange',
  resolutionChange: 'userSettings.display.policy.operations.resolutionChange',
}

const getDisplayHost = (): DisplayHostBridge | null => {
  if (typeof window === 'undefined') return null
  const displayHost = window.kaitDesktop?.displayHost as DisplayHostBridge | undefined
  return displayHost && typeof displayHost.getEnvironment === 'function' ? displayHost : null
}

const formatRect = (rect: KaitDisplayRect | null | undefined): string => {
  if (!rect) return '-'
  return `${Math.round(rect.width)}×${Math.round(rect.height)} @ ${Math.round(rect.x)},${Math.round(rect.y)}`
}

const formatSize = (size: KaitDisplaySize | null | undefined): string => {
  if (!size) return '-'
  return `${Math.round(size.width)}×${Math.round(size.height)}`
}

const formatScale = (scaleFactor: number | null | undefined): string => {
  if (typeof scaleFactor !== 'number' || !Number.isFinite(scaleFactor)) return '-'
  return `${Number(scaleFactor.toFixed(2))}×`
}

const formatDisplayId = (display: KaitDisplayInfo | null | undefined): string => {
  if (!display || display.id === null || display.id === undefined) return '-'
  return String(display.id)
}

const parseInputNumber = (value: string): number | null => {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

const getDisplayLabel = (display: KaitDisplayInfo | null | undefined): string => {
  if (!display) return '-'
  const label = display.label?.trim()
  return label || `Display ${formatDisplayId(display)}`
}

export function DisplaySettingsPanel() {
  const { t } = useTranslation()
  const [environment, setEnvironment] = useState<KaitDisplayEnvironmentResult | null>(null)
  const [policy, setPolicy] = useState<KaitDisplayPolicy | null>(null)
  const [loading, setLoading] = useState(false)
  const [actionPending, setActionPending] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [boundsDraft, setBoundsDraft] = useState({ x: '', y: '', width: '', height: '' })
  const [zoomDraft, setZoomDraft] = useState('1')
  const [selectedDisplayId, setSelectedDisplayId] = useState('')
  const [placement, setPlacement] = useState<PlacementMode>('center')
  const [persistPlacement, setPersistPlacement] = useState(true)
  const [presentationMode, setPresentationMode] = useState(false)

  const hostAvailable = getDisplayHost() !== null
  const displays = environment?.displays ?? []
  const windowState = environment?.window ?? null
  const primaryDisplay = environment?.primaryDisplay ?? null
  const currentDisplay = environment?.currentDisplay ?? windowState?.display ?? null
  const hostWindow = environment?.hostWindow ?? null

  const syncDraftsFromEnvironment = useCallback((nextEnvironment: KaitDisplayEnvironmentResult | null) => {
    const nextWindow = nextEnvironment?.window ?? null
    const nextBounds = nextWindow?.bounds ?? null
    if (nextBounds) {
      setBoundsDraft({
        x: String(Math.round(nextBounds.x)),
        y: String(Math.round(nextBounds.y)),
        width: String(Math.round(nextBounds.width)),
        height: String(Math.round(nextBounds.height)),
      })
    }

    if (typeof nextWindow?.zoomFactor === 'number' && Number.isFinite(nextWindow.zoomFactor)) {
      setZoomDraft(String(Number(nextWindow.zoomFactor.toFixed(2))))
    }

    const preferredDisplayId = nextEnvironment?.currentDisplay?.id ?? nextWindow?.display?.id ?? nextEnvironment?.primaryDisplay?.id ?? nextEnvironment?.displays?.[0]?.id
    if (preferredDisplayId !== null && preferredDisplayId !== undefined) {
      setSelectedDisplayId(String(preferredDisplayId))
    }
  }, [])

  const refreshEnvironment = useCallback(async () => {
    const host = getDisplayHost()
    if (!host) {
      setEnvironment(null)
      setPolicy(null)
      setError(null)
      setLoading(false)
      return
    }

    try {
      setLoading(true)
      setError(null)
      const nextEnvironment = await host.getEnvironment()
      setEnvironment(nextEnvironment)
      setPolicy(nextEnvironment.policy ?? null)
      syncDraftsFromEnvironment(nextEnvironment)
      if (!nextEnvironment.success && nextEnvironment.error) {
        setError(nextEnvironment.error)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t('userSettings.display.messages.loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [syncDraftsFromEnvironment, t])

  useEffect(() => {
    void refreshEnvironment()
  }, [refreshEnvironment])

  useEffect(() => {
    const host = getDisplayHost()
    if (!host?.onMetricsChanged) return undefined
    return host.onMetricsChanged((event) => {
      if (event.environment) {
        setEnvironment(event.environment)
        setPolicy(event.environment.policy ?? null)
        syncDraftsFromEnvironment(event.environment)
        return
      }
      void refreshEnvironment()
    })
  }, [refreshEnvironment, syncDraftsFromEnvironment])

  const runHostAction = useCallback(async (
    actionId: string,
    action: (host: DisplayHostBridge) => Promise<HostActionResult>,
  ) => {
    const host = getDisplayHost()
    if (!host) {
      setError(t('userSettings.display.messages.hostUnavailable'))
      return
    }

    try {
      setActionPending(actionId)
      setError(null)
      const result = await action(host)
      if (!result.success) {
        setError(result.error || t('userSettings.display.messages.actionFailed'))
      }
      await refreshEnvironment()
    } catch (err) {
      setError(err instanceof Error ? err.message : t('userSettings.display.messages.actionFailed'))
    } finally {
      setActionPending(null)
    }
  }, [refreshEnvironment, t])

  const displayOptions = useMemo(() => displays.filter((display) => display.id !== null && display.id !== undefined), [displays])

  const applyWindowBounds = useCallback(() => {
    const nextBounds: Partial<KaitDisplayRect> = {}
    const x = parseInputNumber(boundsDraft.x)
    const y = parseInputNumber(boundsDraft.y)
    const width = parseInputNumber(boundsDraft.width)
    const height = parseInputNumber(boundsDraft.height)

    if (x !== null) nextBounds.x = Math.round(x)
    if (y !== null) nextBounds.y = Math.round(y)
    if (width !== null) nextBounds.width = Math.max(120, Math.round(width))
    if (height !== null) nextBounds.height = Math.max(120, Math.round(height))

    if (Object.keys(nextBounds).length === 0) {
      setError(t('userSettings.display.messages.invalidBounds'))
      return
    }

    void runHostAction('bounds', async (host) => host.setWindowBounds(nextBounds, {
      persist: persistPlacement,
      animate: true,
    }))
  }, [boundsDraft.height, boundsDraft.width, boundsDraft.x, boundsDraft.y, persistPlacement, runHostAction, t])

  const readWindowBounds = useCallback(() => {
    void runHostAction('read-bounds', async (host) => {
      const result = await host.getWindowBounds()
      if (result.bounds) {
        setBoundsDraft({
          x: String(Math.round(result.bounds.x)),
          y: String(Math.round(result.bounds.y)),
          width: String(Math.round(result.bounds.width)),
          height: String(Math.round(result.bounds.height)),
        })
      }
      return result
    })
  }, [runHostAction])

  const applyZoomFactor = useCallback(() => {
    const nextZoom = parseInputNumber(zoomDraft)
    if (nextZoom === null || nextZoom < 0.25 || nextZoom > 3) {
      setError(t('userSettings.display.messages.invalidZoom'))
      return
    }

    void runHostAction('zoom', async (host) => host.setZoomFactor(Number(nextZoom.toFixed(2))))
  }, [runHostAction, t, zoomDraft])

  const moveWindowToSelectedDisplay = useCallback(() => {
    if (!selectedDisplayId) {
      setError(t('userSettings.display.messages.selectDisplay'))
      return
    }

    void runHostAction('move-display', async (host) => host.moveToDisplay(selectedDisplayId, {
      placement,
      persist: persistPlacement,
      animate: true,
    }))
  }, [placement, persistPlacement, runHostAction, selectedDisplayId, t])

  const setFullScreen = useCallback((enabled: boolean) => {
    void runHostAction('fullscreen', async (host) => host.setFullScreen(enabled))
  }, [runHostAction])

  const enterPresentationMode = useCallback(() => {
    void runHostAction('presentation-enter', async (host) => {
      const result = await host.setPresentationMode(true, {
        displayId: selectedDisplayId || undefined,
        placement: 'fill-work-area',
        persist: persistPlacement,
        animate: true,
      })
      if (typeof result.presentationMode === 'boolean') setPresentationMode(result.presentationMode)
      return result
    })
  }, [persistPlacement, runHostAction, selectedDisplayId])

  const exitPresentationMode = useCallback(() => {
    void runHostAction('presentation-exit', async (host) => {
      const result = await host.setPresentationMode(false, { persist: persistPlacement, animate: true })
      if (typeof result.presentationMode === 'boolean') setPresentationMode(result.presentationMode)
      else if (result.success) setPresentationMode(false)
      return result
    })
  }, [persistPlacement, runHostAction])

  const policyRows = useMemo(() => {
    const fallbackPolicy = policy ?? environment?.policy ?? null
    return [
      fallbackPolicy?.orientationChange ?? {
        supported: false,
        operation: 'orientationChange',
        owner: 'Operating system display settings',
        reason: t('userSettings.display.policy.orientationFallback'),
      },
      fallbackPolicy?.resolutionChange ?? {
        supported: false,
        operation: 'resolutionChange',
        owner: 'Operating system display settings',
        reason: t('userSettings.display.policy.resolutionFallback'),
      },
    ]
  }, [environment?.policy, policy, t])

  const effectivePresentationActive = presentationMode || Boolean(windowState?.isFullScreen && actionPending === 'presentation-enter')

  return (
    <div className="mx-auto flex w-full max-w-4xl flex-col gap-5 p-3 sm:gap-6 sm:p-4">
      {/* The page opened with an icon, its own title and a blurb — the same
          words the sidebar item already carries. The reference starts at the
          content, so the refresh control moved into the section it refreshes. */}

      {!hostAvailable ? (
        <div className="settings-note-surface flex items-start gap-3 rounded-lg p-4">
          <XCircle size={18} className="mt-0.5 shrink-0 text-ide-muted" />
          <div className="space-y-1 text-sm">
            <div className="font-medium text-ide-text">{t('userSettings.display.unavailable.title')}</div>
            <div className="text-xs leading-5 text-ide-muted">{t('userSettings.display.unavailable.description')}</div>
          </div>
        </div>
      ) : null}

      {error ? (
        <div className="rounded-lg border px-3 py-2.5 text-sm text-ide-error">
          {error}
        </div>
      ) : null}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <MetricCard label={t('userSettings.display.metrics.host')} value={hostAvailable ? t('userSettings.display.values.connected') : t('userSettings.display.values.unavailable')} accent={hostAvailable} />
        <MetricCard label={t('userSettings.display.metrics.displays')} value={String(displays.length)} />
        <MetricCard label={t('userSettings.display.metrics.currentDisplay')} value={getDisplayLabel(currentDisplay)} />
        <MetricCard label={t('userSettings.display.metrics.zoom')} value={`${formatScale(windowState?.zoomFactor)}`} />
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1.1fr)_minmax(320px,0.9fr)]">
        <section className="settings-note-surface space-y-3 rounded-lg p-4">
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-2 text-sm font-medium text-ide-text">
              <Monitor size={16} className="text-ide-muted" />
              <span>{t('userSettings.display.displays.title')}</span>
            </div>
            <div className="flex items-center gap-3">
              <span className="text-xs text-ide-muted">
                {t('userSettings.display.displays.authority')}
              </span>
              <button
                type="button"
                onClick={() => void refreshEnvironment()}
                disabled={loading || actionPending !== null}
                className="inline-flex items-center gap-1 text-xs text-ide-muted transition-colors hover:text-ide-text disabled:opacity-60"
              >
                <RefreshCw size={13} className={loading ? 'animate-spin' : undefined} />
                {t('common.refresh')}
              </button>
            </div>
          </div>

          {displays.length > 0 ? (
            <div className="space-y-0">
              {displays.map((display) => {
                const isCurrent = formatDisplayId(display) === formatDisplayId(currentDisplay)
                const isPrimary = formatDisplayId(display) === formatDisplayId(primaryDisplay) || display.isPrimary
                return (
                  <div
                    key={formatDisplayId(display)}
                    className={clsx(
                      'border-b border-[var(--settings-hairline)] px-1 py-3 last:border-b-0 transition-colors',
                      isCurrent
                        ? 'bg-[var(--surface-selected)]'
                        : undefined
                    )}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="min-w-0 text-sm text-ide-text">
                        {getDisplayLabel(display)}
                      </div>
                      <div className="flex flex-wrap gap-2 text-xs text-ide-muted">
                        {isCurrent ? <span>{t('userSettings.display.badges.current')}</span> : null}
                        {isPrimary ? <span>{t('userSettings.display.badges.primary')}</span> : null}
                      </div>
                    </div>
                    <div className="mt-2 grid grid-cols-1 gap-1.5 text-xs text-ide-muted sm:grid-cols-2">
                      <InfoLine label={t('userSettings.display.fields.bounds')} value={formatRect(display.bounds)} />
                      <InfoLine label={t('userSettings.display.fields.workArea')} value={formatRect(display.workArea)} />
                      <InfoLine label={t('userSettings.display.fields.size')} value={formatSize(display.size)} />
                      <InfoLine label={t('userSettings.display.fields.scaleFactor')} value={formatScale(display.scaleFactor)} />
                      <InfoLine label={t('userSettings.display.fields.rotation')} value={`${display.rotation}°`} />
                      <InfoLine label={t('userSettings.display.fields.internal')} value={display.internal ? t('userSettings.display.values.yes') : t('userSettings.display.values.no')} />
                    </div>
                  </div>
                )
              })}
            </div>
          ) : (
            <div className="rounded-md border border-ide-border/60 px-3 py-6 text-center text-sm text-ide-muted">              {loading ? t('userSettings.display.messages.loading') : t('userSettings.display.displays.empty')}
            </div>
          )}
        </section>

        <section className="settings-note-surface space-y-4 rounded-lg p-4">
          <div className="flex items-center gap-2 text-sm font-medium text-ide-text">
            <Ruler size={16} />
            <span>{t('userSettings.display.window.title')}</span>
          </div>

          <div className="grid grid-cols-1 gap-2 text-xs text-ide-muted">
            <InfoLine label={t('userSettings.display.fields.role')} value={hostWindow?.role ?? '-'} />
            <InfoLine label={t('userSettings.display.fields.windowBounds')} value={formatRect(windowState?.bounds)} />
            <InfoLine label={t('userSettings.display.fields.contentBounds')} value={formatRect(windowState?.contentBounds)} />
            <InfoLine label={t('userSettings.display.fields.normalBounds')} value={formatRect(windowState?.normalBounds)} />
            <InfoLine label={t('userSettings.display.fields.fullscreen')} value={windowState?.isFullScreen ? t('userSettings.display.values.on') : t('userSettings.display.values.off')} />
            <InfoLine label={t('userSettings.display.fields.persisted')} value={windowState?.persisted?.updatedAt || '-'} />
          </div>

          <div className="grid grid-cols-2 gap-2">
            {(['x', 'y', 'width', 'height'] as const).map((field) => (
              <label key={field} className="space-y-1 text-xs text-ide-muted">
                <span>{t(BOUNDS_LABEL_KEYS[field])}</span>
                <input
                  type="number"
                  value={boundsDraft[field]}
                  onChange={(event) => setBoundsDraft((current) => ({ ...current, [field]: event.currentTarget.value }))}
                  className="input h-9 text-xs"
                />
              </label>
            ))}
          </div>

          <label className="flex items-center gap-2 text-xs text-ide-muted">
            <input
              type="checkbox"
              checked={persistPlacement}
              onChange={(event) => setPersistPlacement(event.currentTarget.checked)}
              className="h-3.5 w-3.5 rounded border-ide-border bg-ide-bg"
            />
            <span>{t('userSettings.display.window.persistToggle')}</span>
          </label>

          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <button type="button" className="btn-secondary text-xs" onClick={readWindowBounds} disabled={!hostAvailable || actionPending !== null}>
              {t('userSettings.display.actions.readBounds')}
            </button>
            <button type="button" className="btn-primary text-xs" onClick={applyWindowBounds} disabled={!hostAvailable || actionPending !== null}>
              {t('userSettings.display.actions.applyBounds')}
            </button>
          </div>
        </section>
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <section className="settings-note-surface space-y-3 rounded-lg p-4">
          <div className="flex items-center gap-2 text-sm font-medium text-ide-text">
            <Maximize2 size={16} />
            <span>{t('userSettings.display.fullscreen.title')}</span>
          </div>
          <p className="text-xs leading-5 text-ide-muted">{t('userSettings.display.fullscreen.description')}</p>
          <button
            type="button"
            className="btn-secondary w-full text-xs"
            onClick={() => setFullScreen(!windowState?.isFullScreen)}
            disabled={!hostAvailable || actionPending !== null}
          >
            {windowState?.isFullScreen ? t('userSettings.display.actions.exitFullscreen') : t('userSettings.display.actions.enterFullscreen')}
          </button>
        </section>

        <section className="settings-note-surface space-y-3 rounded-lg p-4">
          <div className="flex items-center gap-2 text-sm font-medium text-ide-text">
            <ZoomIn size={16} />
            <span>{t('userSettings.display.zoom.title')}</span>
          </div>
          <p className="text-xs leading-5 text-ide-muted">{t('userSettings.display.zoom.description')}</p>
          <div className="flex gap-2">
            <input
              type="number"
              min="0.25"
              max="3"
              step="0.05"
              value={zoomDraft}
              onChange={(event) => setZoomDraft(event.currentTarget.value)}
              className="input h-9 text-xs"
            />
            <button type="button" className="btn-secondary text-xs" onClick={applyZoomFactor} disabled={!hostAvailable || actionPending !== null}>
              {t('userSettings.display.actions.applyZoom')}
            </button>
          </div>
        </section>

        <section className="settings-note-surface space-y-3 rounded-lg p-4">
          <div className="flex items-center gap-2 text-sm font-medium text-ide-text">
            <ScreenShare size={16} />
            <span>{t('userSettings.display.presentation.title')}</span>
          </div>
          <p className="text-xs leading-5 text-ide-muted">{t('userSettings.display.presentation.description')}</p>
          <div className="grid grid-cols-2 gap-2">
            <button type="button" className="btn-secondary text-xs" onClick={enterPresentationMode} disabled={!hostAvailable || actionPending !== null}>
              {effectivePresentationActive ? t('userSettings.display.actions.refreshPresentation') : t('userSettings.display.actions.enterPresentation')}
            </button>
            <button type="button" className="btn-secondary text-xs" onClick={exitPresentationMode} disabled={!hostAvailable || actionPending !== null}>
              {t('userSettings.display.actions.exitPresentation')}
            </button>
          </div>
        </section>
      </div>

      <section className="settings-note-surface space-y-4 rounded-lg p-4">
        <div className="flex items-center gap-2 text-sm font-medium text-ide-text">
          <ScanLine size={16} />
          <span>{t('userSettings.display.placement.title')}</span>
        </div>
        <div className="grid grid-cols-1 gap-3 md:grid-cols-[minmax(0,1fr)_220px_auto]">
          <label className="space-y-1 text-xs text-ide-muted">
            <span>{t('userSettings.display.placement.display')}</span>
            <select
              value={selectedDisplayId}
              onChange={(event) => setSelectedDisplayId(event.currentTarget.value)}
              className="input h-9 text-xs"
            >
              {displayOptions.map((display) => (
                <option key={formatDisplayId(display)} value={formatDisplayId(display)}>
                  {getDisplayLabel(display)} · {formatRect(display.workArea)}
                </option>
              ))}
            </select>
          </label>
          <label className="space-y-1 text-xs text-ide-muted">
            <span>{t('userSettings.display.placement.mode')}</span>
            <select value={placement} onChange={(event) => setPlacement(event.currentTarget.value as PlacementMode)} className="input h-9 text-xs">
              {PLACEMENT_OPTIONS.map((option) => (
                <option key={option} value={option}>{t(PLACEMENT_LABEL_KEYS[option])}</option>
              ))}
            </select>
          </label>
          <div className="flex items-end">
            <button type="button" className="btn-primary h-9 w-full text-xs" onClick={moveWindowToSelectedDisplay} disabled={!hostAvailable || actionPending !== null || displayOptions.length === 0}>
              {t('userSettings.display.actions.moveToDisplay')}
            </button>
          </div>
        </div>
      </section>

      <section className="settings-note-surface space-y-3 rounded-lg p-4">
        <div className="flex items-center gap-2 text-sm font-medium text-ide-text">
          <ExternalLink size={16} />
          <span>{t('userSettings.display.policy.title')}</span>
        </div>
        <div className="grid grid-cols-1 gap-0 md:grid-cols-2 md:gap-x-6">
          {policyRows.map((row) => (
            <div key={row.operation} className="border-b border-[var(--settings-hairline)] py-3 last:border-b-0">
              <div className="flex items-center justify-between gap-2">
                <div className="text-sm text-ide-text">{t(POLICY_OPERATION_LABEL_KEYS[row.operation] ?? 'userSettings.display.policy.operations.unknown')}</div>
                <span className="text-xs text-ide-muted">
                  {row.supported ? t('userSettings.display.values.supported') : t('userSettings.display.values.unsupported')}
                </span>
              </div>
              <div className="mt-1.5 flex items-start gap-2 text-xs leading-5 text-ide-muted">
                {row.supported ? <CheckCircle2 size={13} className="mt-1 shrink-0" /> : <XCircle size={13} className="mt-1 shrink-0" />}
                <span>{row.reason}</span>
              </div>
              <div className="mt-1.5 text-xs text-ide-muted">
                {t('userSettings.display.policy.owner')}: <span className="text-ide-text">{row.owner}</span>
              </div>
            </div>
          ))}
        </div>
      </section>
    </div>
  )
}

interface MetricCardProps {
  label: string
  value: string
  accent?: boolean
}

function MetricCard({ label, value, accent = false }: MetricCardProps) {
  return (
    <div className="settings-metric-card flex min-w-0 flex-col justify-center p-3 sm:p-4">
      <div className="mb-1 truncate text-xs text-ide-muted">{label}</div>
      <div className={clsx('truncate font-mono text-base leading-tight', accent ? 'text-ide-text' : 'text-ide-text')}>
        {value}
      </div>
    </div>
  )
}

interface InfoLineProps {
  label: string
  value: string
}

function InfoLine({ label, value }: InfoLineProps) {
  return (
    <div className="flex min-w-0 items-center justify-between gap-3">
      <span className="shrink-0 text-ide-muted">{label}</span>
      <span className="min-w-0 truncate font-mono text-ide-text">{value}</span>
    </div>
  )
}

export default DisplaySettingsPanel

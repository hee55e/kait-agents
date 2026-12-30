import { useEffect, useState } from 'react'
import { Activity, Zap, Layers, Wind, Gauge, Cpu, EyeOff, Eye, Code2, ShieldCheck, type LucideIcon } from 'lucide-react'
import { usePerformanceStore, QualityPreset } from '../../stores/performanceStore'
import useStore from '../../stores/useStore'
import { clsx } from 'clsx'
import { persistEditorMode, readEditorMode, subscribeEditorMode, VSCODE_EDITOR_MODE_ENABLED, type EditorMode } from '../../services/editorMode'
import { useTranslation, type TranslationKey } from '../../locales'

const PERFORMANCE_PRESETS: QualityPreset[] = ['ultra', 'high', 'medium', 'low', 'potato']
const PERFORMANCE_PRESET_LABEL_KEYS: Record<QualityPreset, TranslationKey> = {
  ultra: 'userSettings.performance.presets.ultra',
  high: 'userSettings.performance.presets.high',
  medium: 'userSettings.performance.presets.medium',
  low: 'userSettings.performance.presets.low',
  potato: 'userSettings.performance.presets.potato',
}

export function PerformanceSettingsPanel() {
  const { t } = useTranslation()
  const metrics = usePerformanceStore((state) => state.metrics)
  const settings = usePerformanceStore((state) => state.settings)
  const counters = usePerformanceStore((state) => state.counters)
  const latestChatSessionOpen = usePerformanceStore((state) => state.latestChatSessionOpen)
  const chatSessionOpenReport = usePerformanceStore((state) => state.chatSessionOpenReport)
  const setQualityPreset = usePerformanceStore((state) => state.setQualityPreset)
  const toggleSetting = usePerformanceStore((state) => state.toggleSetting)
  const openChatSessionTraceInspector = useStore((state) => state.openChatSessionTraceInspector)
  const [editorMode, setEditorMode] = useState<EditorMode>(() => readEditorMode())

  useEffect(() => {
    return subscribeEditorMode(setEditorMode)
  }, [])

  const getHealthColor = (fps: number) => {
    if (fps >= 55) return 'text-green-400'
    if (fps >= 30) return 'text-yellow-400'
    return 'text-red-400'
  }

  const applyEditorMode = (nextMode: EditorMode) => {
    if (nextMode === 'vscode' && !VSCODE_EDITOR_MODE_ENABLED) return
    if (nextMode === editorMode) return
    persistEditorMode(nextMode)
    window.location.reload()
  }

  const formatMs = (value: number | null | undefined): string => (
    typeof value === 'number' && Number.isFinite(value) ? `${Math.round(value)}ms` : '-'
  )

  return (
    <div className="mx-auto flex w-full max-w-2xl flex-col gap-5 p-3 sm:gap-6 sm:p-4">
      {/* 1. Real-time HUD (Heads Up Display)
          Four centred tiles with 2rem bold coloured figures read as a
          dashboard, not a settings row. The reference has no such tile, so
          they are plain label-over-value columns. FPS keeps its health
          colour because that colour is the reading itself; the blue and
          purple were decoration. */}
      <div className="grid grid-cols-2 gap-x-6 gap-y-4 md:grid-cols-4">
        <div className="min-w-0">
          <div className="mb-1 text-xs text-ide-muted">FPS</div>
          <div className={`font-mono text-base leading-tight ${getHealthColor(metrics.fps)}`}>
            {metrics.fps}
          </div>
          <div className="mt-1 text-xs leading-tight text-ide-muted">{metrics.frameTime}ms</div>
        </div>

        <div className="min-w-0">
          <div className="mb-1 text-xs text-ide-muted">{t('userSettings.performance.metrics.eventsPerSecond')}</div>
          <div className="font-mono text-base leading-tight text-ide-text">
            {metrics.eventsPerSecond}
          </div>
          <div className="mt-1 text-xs leading-tight text-ide-muted">SSE: {counters.sse_last_sec} | WS: {counters.ws_last_sec}</div>
        </div>

        <div className="min-w-0">
          <div className="mb-1 text-xs text-ide-muted">{t('userSettings.performance.metrics.memory')}</div>
          <div className="font-mono text-base leading-tight text-ide-text">
            {metrics.memoryUsed} MB
          </div>
          <div className="mt-1 text-xs leading-tight text-ide-muted">{t('userSettings.performance.metrics.jsHeap')}</div>
        </div>

        <div className="min-w-0">
          <div className="mb-1 text-xs text-ide-muted">{t('userSettings.performance.metrics.nodes')}</div>
          <div className="font-mono text-base leading-tight text-ide-text">
            {metrics.graphNodeCount}
          </div>
          <div className="mt-1 text-xs leading-tight text-ide-muted">{t('userSettings.performance.metrics.edges', { count: metrics.graphEdgeCount })}</div>
        </div>
      </div>

      <div className="space-y-3">
        <div className="flex flex-col items-stretch gap-2 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-center gap-2 text-sm font-medium text-ide-text">
            <Activity size={16} className="text-ide-muted" />
            <span>{t('userSettings.performance.chatOpen.title')}</span>
          </div>
          <button
            type="button"
            onClick={openChatSessionTraceInspector}
            className="inline-flex w-full items-center justify-center text-xs text-ide-muted transition-colors hover:text-ide-text sm:w-auto"
          >
            {t('userSettings.performance.chatOpen.openTraceInspector')}
          </button>
        </div>
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-ide-muted">
            <span>{t('userSettings.performance.chatOpen.status', { value: latestChatSessionOpen?.status || 'idle' })}</span>
            <span>{t('userSettings.performance.chatOpen.total', { value: formatMs(latestChatSessionOpen?.totalMs) })}</span>
            <span>{t('userSettings.performance.chatOpen.renderReady', { value: formatMs(latestChatSessionOpen?.renderReadyMs) })}</span>
            <span>{t('userSettings.performance.chatOpen.bottleneck', { value: latestChatSessionOpen?.bottleneckKey || '-' })}</span>
          </div>
          <div className="grid grid-cols-1 gap-2 text-xs text-ide-muted sm:grid-cols-2 md:grid-cols-3">
            <div>{t('userSettings.performance.chatOpen.samplesLabel')} <span className="text-ide-text">{chatSessionOpenReport?.sampleCount ?? 0}</span></div>
            <div>{t('userSettings.performance.chatOpen.avgTotalLabel')} <span className="text-ide-text">{formatMs(chatSessionOpenReport?.avgTotalMs)}</span></div>
            <div>{t('userSettings.performance.chatOpen.p95TotalLabel')} <span className="text-ide-text">{formatMs(chatSessionOpenReport?.p95TotalMs)}</span></div>
            <div>{t('userSettings.performance.chatOpen.avgRenderReadyLabel')} <span className="text-ide-text">{formatMs(chatSessionOpenReport?.avgRenderReadyMs)}</span></div>
            <div>{t('userSettings.performance.chatOpen.avgTokenRecoveryLabel')} <span className="text-ide-text">{formatMs(chatSessionOpenReport?.avgTokenRecoveryMs)}</span></div>
            <div>{t('userSettings.performance.chatOpen.dominantBottleneckLabel')} <span className="text-ide-text">{chatSessionOpenReport?.mostCommonBottleneck || '-'}</span></div>
          </div>
          <div className="grid grid-cols-1 gap-2 text-xs text-ide-muted sm:grid-cols-2 md:grid-cols-3">
            <div>{t('userSettings.performance.chatOpen.historySourceLabel')} <span className="text-ide-text">{latestChatSessionOpen?.historySource || '-'}</span></div>
            <div>{t('userSettings.performance.chatOpen.fetchLabel')} <span className="text-ide-text">{formatMs(latestChatSessionOpen?.historyFetchMs)}</span></div>
            <div>{t('userSettings.performance.chatOpen.buildLabel')} <span className="text-ide-text">{formatMs(latestChatSessionOpen?.historyBuildMs)}</span></div>
            <div>{t('userSettings.performance.chatOpen.preloadLabel')} <span className="text-ide-text">{formatMs(latestChatSessionOpen?.preloadMs)}</span></div>
            <div>{t('userSettings.performance.chatOpen.applyLabel')} <span className="text-ide-text">{formatMs(latestChatSessionOpen?.applyMs)}</span></div>
            <div>{t('userSettings.performance.chatOpen.tokenRecoveryLabel')} <span className="text-ide-text">{formatMs(latestChatSessionOpen?.tokenRecoveryMs)}</span></div>
            <div>{t('userSettings.performance.chatOpen.renderCommitWaitLabel')} <span className="text-ide-text">{formatMs(latestChatSessionOpen?.renderCommitWaitMs)}</span></div>
            <div>{t('userSettings.performance.chatOpen.visibleMessagesLabel')} <span className="text-ide-text">{latestChatSessionOpen?.visibleMessageCount ?? '-'}</span></div>
            <div>{t('userSettings.performance.chatOpen.hiddenAtReadyLabel')} <span className="text-ide-text">{latestChatSessionOpen?.hiddenCountAtReady ?? '-'}</span></div>
          </div>
          <div className="space-y-1 text-xs text-ide-muted">
            {(latestChatSessionOpen?.marks || []).length > 0 ? latestChatSessionOpen?.marks.map((mark) => (
              <div key={mark.key} className="flex items-center justify-between gap-3 border-b border-[var(--settings-hairline)] pb-1 last:border-b-0 last:pb-0">
                <span>{mark.label}</span>
                <span className="font-mono text-ide-text">{formatMs(mark.atMs)}</span>
              </div>
            )) : (
              <div>{t('userSettings.performance.chatOpen.noRecentTrace')}</div>
            )}
          </div>
        </div>
      </div>

      {/* 2. Preset Selector */}
      <div className="space-y-3">
        <div className="text-sm font-medium text-ide-text flex items-center gap-2">
          <Gauge size={16} className="text-ide-muted" />
          <span>{t('userSettings.performance.profile.title')}</span>
        </div>
        <div className="settings-segmented grid grid-cols-2 gap-2 sm:grid-cols-3 lg:flex">
          {PERFORMANCE_PRESETS.map((preset) => (
            <button
              key={preset}
              onClick={() => setQualityPreset(preset)}
              className={clsx(
                'settings-segmented-option min-w-0 rounded-md py-2 text-xs font-medium capitalize lg:flex-1',
                preset === 'potato' && 'col-span-2 sm:col-span-1 lg:col-span-1',
                settings.qualityPreset === preset
                  ? 'settings-segmented-option--active'
                  : 'text-ide-muted'
              )}
            >
              {t(PERFORMANCE_PRESET_LABEL_KEYS[preset])}
            </button>
          ))}
        </div>
      </div>

      <div className="space-y-3">
        <div className="text-sm font-medium text-ide-text flex items-center gap-2">
          <Code2 size={16} className="text-ide-muted" />
          <span>{t('userSettings.performance.editorRuntime.title')}</span>
        </div>

        <div className="grid grid-cols-1 gap-0 md:grid-cols-2 md:gap-x-6">
          <button
            type="button"
            onClick={() => applyEditorMode('stable')}
            className={clsx(
              'flex items-start gap-3 border-b border-[var(--settings-hairline)] px-1 py-3 text-left transition-colors md:last:border-b-0',
              editorMode === 'stable' && 'bg-[var(--surface-selected)]'
            )}
          >
            <ShieldCheck size={16} className="mt-0.5 shrink-0 text-ide-muted" />
            <div className="space-y-1">
              <div className="flex items-center gap-2">
                <div className="text-sm text-ide-text">{t('userSettings.performance.editorRuntime.stableTitle')}</div>
                {editorMode === 'stable' && (
                  <span className="text-xs text-ide-muted">
                    {t('common.active')}
                  </span>
                )}
              </div>
              <div className="text-xs leading-tight text-ide-muted">
                {t('userSettings.performance.editorRuntime.stableDescription')}
              </div>
            </div>
          </button>

          <button
            type="button"
            onClick={() => applyEditorMode('vscode')}
            disabled={!VSCODE_EDITOR_MODE_ENABLED}
            aria-disabled={!VSCODE_EDITOR_MODE_ENABLED}
            className={clsx(
              'flex items-start gap-3 border-b border-[var(--settings-hairline)] px-1 py-3 text-left transition-colors md:last:border-b-0',
              editorMode === 'vscode' && 'bg-[var(--surface-selected)]',
              !VSCODE_EDITOR_MODE_ENABLED && 'cursor-not-allowed opacity-50'
            )}
          >
            <Code2 size={16} className="mt-0.5 shrink-0 text-ide-muted" />
            <div className="space-y-1">
              <div className="flex items-center gap-2">
                <div className="text-sm text-ide-text">{t('userSettings.performance.editorRuntime.vscodeTitle')}</div>
                {editorMode === 'vscode' && (
                  <span className="text-xs text-ide-muted">
                    {t('common.active')}
                  </span>
                )}
              </div>
              <div className="text-xs leading-tight text-ide-muted">
                {VSCODE_EDITOR_MODE_ENABLED
                  ? t('userSettings.performance.editorRuntime.vscodeDescription')
                  : t('userSettings.performance.editorRuntime.vscodeDisabledDescription')}
              </div>
            </div>
          </button>
        </div>

        <div className="text-xs text-ide-muted">
        {t('userSettings.performance.editorRuntime.reloadNote')}
        </div>
      </div>

      {/* 3. Detailed Toggles */}
      <div className="space-y-3">
        <div className="text-sm font-medium text-ide-text flex items-center gap-2">
          <Cpu size={16} className="text-ide-muted" />
          <span>{t('userSettings.performance.graphics.title')}</span>
        </div>

        <div className="grid grid-cols-1 gap-0 sm:grid-cols-2 sm:gap-x-6">
          <ToggleItem
            label={t('userSettings.performance.graphics.glassBlur.label')}
            desc={t('userSettings.performance.graphics.glassBlur.description')}
            icon={Wind}
            active={settings.enableBlur}
            onClick={() => toggleSetting('enableBlur')}
          />
          <ToggleItem
            label={t('userSettings.performance.graphics.dynamicShadows.label')}
            desc={t('userSettings.performance.graphics.dynamicShadows.description')}
            icon={Layers}
            active={settings.enableShadows}
            onClick={() => toggleSetting('enableShadows')}
          />
          <ToggleItem
            label={t('userSettings.performance.graphics.smoothAnimations.label')}
            desc={t('userSettings.performance.graphics.smoothAnimations.description')}
            icon={Activity}
            active={settings.enableAnimations}
            onClick={() => toggleSetting('enableAnimations')}
          />
          <ToggleItem
            label={t('userSettings.performance.graphics.gradientsParticles.label')}
            desc={t('userSettings.performance.graphics.gradientsParticles.description')}
            icon={Zap}
            active={settings.enableGradients}
            onClick={() => toggleSetting('enableGradients')}
          />
          <ToggleItem
            label={t('userSettings.performance.graphics.renderThrottling.label')}
            desc={t('userSettings.performance.graphics.renderThrottling.description')}
            icon={Gauge}
            active={settings.throttleRender}
            onClick={() => toggleSetting('throttleRender')}
            warning
          />
           <ToggleItem
            label={t('userSettings.performance.graphics.performanceOverlay.label')}
            desc={t('userSettings.performance.graphics.performanceOverlay.description')}
            icon={settings.showPerformanceOverlay ? Eye : EyeOff}
            active={settings.showPerformanceOverlay}
            onClick={() => toggleSetting('showPerformanceOverlay')}
          />
           <ToggleItem
            label={t('userSettings.performance.graphics.debugDomDepth.label')}
            desc={t('userSettings.performance.graphics.debugDomDepth.description')}
            icon={Layers}
            active={settings.debugDOMDepth}
            onClick={() => toggleSetting('debugDOMDepth')}
            warning
          />
        </div>
      </div>

      <div className="text-xs text-ide-muted">
        <strong className="text-ide-text">{t('userSettings.performance.proTip.title')}</strong> {t('userSettings.performance.proTip.body')}
      </div>
    </div>
  )
}

interface ToggleItemProps {
  label: string
  desc: string
  icon: LucideIcon
  active: boolean
  onClick: () => void
  warning?: boolean
}

function ToggleItem({ label, desc, icon: Icon, active, onClick, warning: _warning }: ToggleItemProps) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={clsx(
        'flex min-w-0 items-start gap-3 border-b border-[var(--settings-hairline)] px-1 py-3 text-left transition-colors hover:bg-[var(--surface-quiet-hover)]',
        active
          ? 'bg-[var(--surface-selected)]'
          : ''
      )}
    >
      <Icon size={16} className="mt-0.5 shrink-0 text-ide-muted" />
      <div className="min-w-0">
        <div className="text-sm text-ide-text">{label}</div>
        <div className="mt-1 break-words text-xs leading-tight text-ide-muted">{desc}</div>
      </div>
    </button>
  )
}

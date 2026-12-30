import { X, Activity } from 'lucide-react'
import { useMemo } from 'react'

import useStore from '../../stores/useStore'
import { usePerformanceStore } from '../../stores/performanceStore'
import { useTranslation } from '../../locales'

function formatMs(value: number | null | undefined): string {
  return typeof value === 'number' && Number.isFinite(value) ? `${Math.round(value)}ms` : '-'
}

function formatShare(value: number, total: number): string {
  if (!Number.isFinite(value) || !Number.isFinite(total) || total <= 0) return '0%'
  return `${Math.round((value / total) * 100)}%`
}

export default function ChatSessionTraceInspectorModal() {
  const { t } = useTranslation()
  const closeChatSessionTraceInspector = useStore((state) => state.closeChatSessionTraceInspector)
  const latestChatSessionOpen = usePerformanceStore((state) => state.latestChatSessionOpen)
  const chatSessionOpenHistory = usePerformanceStore((state) => state.chatSessionOpenHistory)
  const chatSessionOpenReport = usePerformanceStore((state) => state.chatSessionOpenReport)

  const orderedHistory = useMemo(
    () => [...chatSessionOpenHistory].slice().reverse(),
    [chatSessionOpenHistory]
  )

  const bottleneckEntries = useMemo(
    () => Object.entries(chatSessionOpenReport?.bottleneckCounts || {}).sort((left, right) => right[1] - left[1]),
    [chatSessionOpenReport]
  )

  return (
    <div className="settings-tone-scope fixed inset-0 z-[12000] flex items-center justify-center bg-black/60 p-4">
      <div className="flex h-[min(88vh,860px)] w-[min(1220px,96vw)] flex-col overflow-hidden rounded-2xl border border-ide-border bg-ide-bg">
        <div className="flex items-center justify-between border-b border-ide-border px-5 py-4">
          <div className="flex items-center gap-3">
            <div className="rounded-lg bg-emerald-500/10 p-2 text-emerald-400">
              <Activity size={18} />
            </div>
            <div>
              <div className="text-sm font-semibold text-ide-text">{t('userSettings.performance.traceInspector.title')}</div>
              <div className="text-xs text-ide-muted">{t('userSettings.performance.traceInspector.subtitle')}</div>
            </div>
          </div>
          <button
            type="button"
            onClick={closeChatSessionTraceInspector}
            className="rounded-lg p-2 text-ide-muted transition-colors hover:bg-ide-elevated hover:text-ide-text"
          >
            <X size={18} />
          </button>
        </div>

        <div className="grid min-h-0 flex-1 grid-cols-1 gap-0 lg:grid-cols-[420px_minmax(0,1fr)]">
          <aside className="border-b border-ide-border p-4 lg:border-b-0 lg:border-r">
            <div className="space-y-3">
              <div className="rounded-xl border border-ide-border p-4">
                <div className="mb-2 text-xs font-medium uppercase tracking-[0.12em] text-ide-muted">{t('userSettings.performance.traceInspector.report')}</div>
                <div className="grid grid-cols-2 gap-2 text-xs text-ide-muted">
                  <div>{t('userSettings.performance.traceInspector.labels.samples')} <span className="text-ide-text">{chatSessionOpenReport?.sampleCount ?? 0}</span></div>
                  <div>{t('userSettings.performance.traceInspector.labels.ready')} <span className="text-ide-text">{chatSessionOpenReport?.readyCount ?? 0}</span></div>
                  <div>{t('userSettings.performance.traceInspector.labels.cancelled')} <span className="text-ide-text">{chatSessionOpenReport?.cancelledCount ?? 0}</span></div>
                  <div>{t('userSettings.performance.traceInspector.labels.error')} <span className="text-ide-text">{chatSessionOpenReport?.errorCount ?? 0}</span></div>
                  <div>{t('userSettings.performance.traceInspector.labels.avgTotal')} <span className="text-ide-text">{formatMs(chatSessionOpenReport?.avgTotalMs)}</span></div>
                  <div>{t('userSettings.performance.traceInspector.labels.p95Total')} <span className="text-ide-text">{formatMs(chatSessionOpenReport?.p95TotalMs)}</span></div>
                  <div>{t('userSettings.performance.traceInspector.labels.avgRender')} <span className="text-ide-text">{formatMs(chatSessionOpenReport?.avgRenderReadyMs)}</span></div>
                  <div>{t('userSettings.performance.traceInspector.labels.avgToken')} <span className="text-ide-text">{formatMs(chatSessionOpenReport?.avgTokenRecoveryMs)}</span></div>
                  <div className="col-span-2">{t('userSettings.performance.traceInspector.labels.dominantBottleneck')} <span className="text-ide-text">{chatSessionOpenReport?.mostCommonBottleneck || '-'}</span></div>
                </div>
              </div>

              <div className="rounded-xl border border-ide-border p-4">
                <div className="mb-2 text-xs font-medium uppercase tracking-[0.12em] text-ide-muted">{t('userSettings.performance.traceInspector.bottleneckCounts')}</div>
                <div className="space-y-2 text-xs text-ide-muted">
                  {bottleneckEntries.length === 0 ? (
                    <div className="rounded-lg border border-dashed border-ide-border px-3 py-2">{t('userSettings.performance.traceInspector.emptyBottlenecks')}</div>
                  ) : bottleneckEntries.map(([key, count]) => (
                    <div key={key} className="space-y-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-ide-text">{key}</span>
                        <span>{count} · {formatShare(count, chatSessionOpenReport?.sampleCount ?? 0)}</span>
                      </div>
                      <div className="h-2 overflow-hidden rounded-full bg-ide-elevated">
                        <div
                          className="h-full rounded-full bg-emerald-400/80"
                          style={{ width: formatShare(count, chatSessionOpenReport?.sampleCount ?? 0) }}
                        />
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              <div className="rounded-xl border border-ide-border p-4">
                <div className="mb-2 text-xs font-medium uppercase tracking-[0.12em] text-ide-muted">{t('userSettings.performance.traceInspector.phaseRanking')}</div>
                <div className="space-y-2 text-xs text-ide-muted">
                  {(chatSessionOpenReport?.phaseRanking || []).length === 0 ? (
                    <div className="rounded-lg border border-dashed border-ide-border px-3 py-2">{t('userSettings.performance.traceInspector.emptyPhaseRanking')}</div>
                  ) : (chatSessionOpenReport?.phaseRanking || []).map((phase) => (
                    <div key={phase.key} className="rounded-lg border border-ide-border/70 px-3 py-2">
                      <div className="flex items-center justify-between gap-3">
                        <span className="font-medium text-ide-text">{phase.label}</span>
                        <span>{t('userSettings.performance.traceInspector.dominantCount', { count: phase.dominantCount })}</span>
                      </div>
                      <div className="mt-1 grid grid-cols-3 gap-2">
                        <div>{t('userSettings.performance.traceInspector.labels.avg')} <span className="text-ide-text">{formatMs(phase.avgMs)}</span></div>
                        <div>{t('userSettings.performance.traceInspector.labels.p95')} <span className="text-ide-text">{formatMs(phase.p95Ms)}</span></div>
                        <div>{t('userSettings.performance.traceInspector.labels.max')} <span className="text-ide-text">{formatMs(phase.maxMs)}</span></div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              <div className="rounded-xl border border-ide-border p-4">
                <div className="mb-2 text-xs font-medium uppercase tracking-[0.12em] text-ide-muted">{t('userSettings.performance.traceInspector.latestSnapshot')}</div>
                <div className="space-y-2 text-xs text-ide-muted">
                  <div>{t('userSettings.performance.traceInspector.labels.status')} <span className="text-ide-text">{latestChatSessionOpen?.status || 'idle'}</span></div>
                  <div>{t('userSettings.performance.traceInspector.labels.action')} <span className="text-ide-text">{latestChatSessionOpen?.actionLabel || '-'}</span></div>
                  <div>{t('userSettings.performance.traceInspector.labels.session')} <span className="break-all text-ide-text">{latestChatSessionOpen?.sessionKey || '-'}</span></div>
                  <div>{t('userSettings.performance.traceInspector.labels.total')} <span className="text-ide-text">{formatMs(latestChatSessionOpen?.totalMs)}</span></div>
                  <div>{t('userSettings.performance.traceInspector.labels.renderReady')} <span className="text-ide-text">{formatMs(latestChatSessionOpen?.renderReadyMs)}</span></div>
                  <div>{t('userSettings.performance.traceInspector.labels.bottleneck')} <span className="text-ide-text">{latestChatSessionOpen?.bottleneckKey || '-'}</span></div>
                </div>
              </div>
            </div>
          </aside>

          <section className="min-h-0 overflow-y-auto p-4">
            <div className="mb-4 grid grid-cols-1 gap-3 xl:grid-cols-2">
              <div className="rounded-xl border border-ide-border p-4">
                <div className="mb-2 text-xs font-medium uppercase tracking-[0.12em] text-ide-muted">{t('userSettings.performance.traceInspector.actionComparisons')}</div>
                <div className="space-y-2 text-xs text-ide-muted">
                  {(chatSessionOpenReport?.actionComparisons || []).length === 0 ? (
                    <div className="rounded-lg border border-dashed border-ide-border px-3 py-2">{t('userSettings.performance.traceInspector.emptyActionBuckets')}</div>
                  ) : (chatSessionOpenReport?.actionComparisons || []).map((action) => (
                    <div key={action.actionLabel} className="rounded-lg border border-ide-border/70 px-3 py-2">
                      <div className="flex items-center justify-between gap-3">
                        <span className="font-medium text-ide-text">{action.actionLabel}</span>
                        <span>{t('userSettings.performance.traceInspector.samplesCount', { count: action.sampleCount })}</span>
                      </div>
                      <div className="mt-1 grid grid-cols-2 gap-2">
                        <div>{t('userSettings.performance.traceInspector.labels.ready')} <span className="text-ide-text">{action.readyCount}</span></div>
                        <div>{t('userSettings.performance.traceInspector.labels.dominant')} <span className="text-ide-text">{action.dominantBottleneck || '-'}</span></div>
                        <div>{t('userSettings.performance.traceInspector.labels.avgTotal')} <span className="text-ide-text">{formatMs(action.avgTotalMs)}</span></div>
                        <div>{t('userSettings.performance.traceInspector.labels.p95Total')} <span className="text-ide-text">{formatMs(action.p95TotalMs)}</span></div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              <div className="rounded-xl border border-ide-border p-4">
                <div className="mb-2 text-xs font-medium uppercase tracking-[0.12em] text-ide-muted">{t('userSettings.performance.traceInspector.recentTraces')}</div>
                <div className="space-y-2 text-xs text-ide-muted">
                  {orderedHistory.length === 0 ? (
                    <div className="rounded-lg border border-dashed border-ide-border px-3 py-2">{t('userSettings.performance.traceInspector.emptyTraceSamples')}</div>
                  ) : orderedHistory.slice(0, 4).map((snapshot, index) => (
                    <div key={`${snapshot.sessionKey}-${index}-${snapshot.totalMs ?? 'na'}`} className="rounded-lg border border-ide-border/70 px-3 py-2">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium text-ide-text">{snapshot.actionLabel || 'unknown'}</span>
                        <span>{snapshot.status}</span>
                      </div>
                      <div className="mt-1 break-all text-ide-text">{snapshot.sessionKey}</div>
                      <div className="mt-1 grid grid-cols-2 gap-2">
                        <div>{t('userSettings.performance.traceInspector.labels.total')} <span className="text-ide-text">{formatMs(snapshot.totalMs)}</span></div>
                        <div>{t('userSettings.performance.traceInspector.labels.render')} <span className="text-ide-text">{formatMs(snapshot.renderReadyMs)}</span></div>
                        <div>{t('userSettings.performance.traceInspector.labels.bottleneck')} <span className="text-ide-text">{snapshot.bottleneckKey || '-'}</span></div>
                        <div>{t('userSettings.performance.traceInspector.labels.visible')} <span className="text-ide-text">{snapshot.visibleMessageCount ?? '-'}</span></div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>

            <div className="mb-3 text-xs font-medium uppercase tracking-[0.12em] text-ide-muted">{t('userSettings.performance.traceInspector.traceHistory')}</div>
            <div className="space-y-3">
              {orderedHistory.length === 0 ? (
                <div className="rounded-xl border border-dashed border-ide-border p-6 text-sm text-ide-muted">
                  {t('userSettings.performance.traceInspector.emptyTraceSamples')}
                </div>
              ) : orderedHistory.map((snapshot, index) => (
                <div key={`${snapshot.sessionKey}-${index}-${snapshot.totalMs ?? 'na'}`} className="rounded-xl border border-ide-border p-4">
                  <div className="mb-2 flex flex-wrap items-center gap-2 text-xs">
                    <span className="rounded-full border border-ide-border px-2 py-1 text-ide-text">{snapshot.status}</span>
                    <span className="rounded-full border border-ide-border px-2 py-1 text-ide-text">{t('userSettings.performance.traceInspector.badges.action', { value: snapshot.actionLabel || '-' })}</span>
                    <span className="rounded-full border border-ide-border px-2 py-1 text-ide-text">{t('userSettings.performance.traceInspector.badges.total', { value: formatMs(snapshot.totalMs) })}</span>
                    <span className="rounded-full border border-ide-border px-2 py-1 text-ide-text">{t('userSettings.performance.traceInspector.badges.render', { value: formatMs(snapshot.renderReadyMs) })}</span>
                    <span className="rounded-full border border-ide-border px-2 py-1 text-ide-text">{t('userSettings.performance.traceInspector.badges.bottleneck', { value: snapshot.bottleneckKey || '-' })}</span>
                  </div>
                  <div className="mb-3 break-all text-sm font-medium text-ide-text">{snapshot.sessionKey}</div>
                  <div className="grid grid-cols-2 gap-2 text-xs text-ide-muted md:grid-cols-4">
                    <div>{t('userSettings.performance.traceInspector.labels.historySource')} <span className="text-ide-text">{snapshot.historySource || '-'}</span></div>
                    <div>{t('userSettings.performance.traceInspector.labels.fetch')} <span className="text-ide-text">{formatMs(snapshot.historyFetchMs)}</span></div>
                    <div>{t('userSettings.performance.traceInspector.labels.build')} <span className="text-ide-text">{formatMs(snapshot.historyBuildMs)}</span></div>
                    <div>{t('userSettings.performance.traceInspector.labels.preload')} <span className="text-ide-text">{formatMs(snapshot.preloadMs)}</span></div>
                    <div>{t('userSettings.performance.traceInspector.labels.apply')} <span className="text-ide-text">{formatMs(snapshot.applyMs)}</span></div>
                    <div>{t('userSettings.performance.traceInspector.labels.token')} <span className="text-ide-text">{formatMs(snapshot.tokenRecoveryMs)}</span></div>
                    <div>{t('userSettings.performance.traceInspector.labels.renderWait')} <span className="text-ide-text">{formatMs(snapshot.renderCommitWaitMs)}</span></div>
                    <div>{t('userSettings.performance.traceInspector.labels.visible')} <span className="text-ide-text">{snapshot.visibleMessageCount ?? '-'}</span></div>
                  </div>
                </div>
              ))}
            </div>
          </section>
        </div>
      </div>
    </div>
  )
}

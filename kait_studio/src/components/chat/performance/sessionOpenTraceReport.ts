import type { ChatSessionOpenSnapshot } from '../../../stores/performanceStore'

export interface ChatSessionOpenPhaseSummary {
  key: NonNullable<ChatSessionOpenSnapshot['bottleneckKey']>
  label: string
  sampleCount: number
  dominantCount: number
  avgMs: number | null
  p95Ms: number | null
  maxMs: number | null
}

export interface ChatSessionOpenActionComparison {
  actionLabel: string
  sampleCount: number
  readyCount: number
  avgTotalMs: number | null
  p95TotalMs: number | null
  dominantBottleneck: ChatSessionOpenSnapshot['bottleneckKey']
}

export interface ChatSessionOpenReport {
  sampleCount: number
  readyCount: number
  cancelledCount: number
  errorCount: number
  avgTotalMs: number | null
  avgRenderReadyMs: number | null
  avgTokenRecoveryMs: number | null
  maxTotalMs: number | null
  p95TotalMs: number | null
  mostCommonBottleneck: ChatSessionOpenSnapshot['bottleneckKey']
  bottleneckCounts: Partial<Record<NonNullable<ChatSessionOpenSnapshot['bottleneckKey']>, number>>
  phaseRanking: ChatSessionOpenPhaseSummary[]
  actionComparisons: ChatSessionOpenActionComparison[]
}

const PHASE_LABELS: Record<NonNullable<ChatSessionOpenSnapshot['bottleneckKey']>, string> = {
  history_fetch: 'History Fetch',
  history_build: 'History Build',
  preload: 'Segment Preload',
  apply: 'Message Apply',
  token_recovery: 'Token Recovery',
  render_commit_wait: 'Render Commit Wait',
}

function average(values: number[]): number | null {
  if (values.length === 0) return null
  return values.reduce((sum, value) => sum + value, 0) / values.length
}

function percentile(values: number[], ratio: number): number | null {
  if (values.length === 0) return null
  const sorted = [...values].sort((left, right) => left - right)
  const index = Math.min(sorted.length - 1, Math.max(0, Math.ceil(sorted.length * ratio) - 1))
  return sorted[index] ?? null
}

function pickDominantBottleneck(snapshots: ChatSessionOpenSnapshot[]): ChatSessionOpenSnapshot['bottleneckKey'] {
  const counts = snapshots.reduce<Partial<Record<NonNullable<ChatSessionOpenSnapshot['bottleneckKey']>, number>>>(
    (acc, snapshot) => {
      if (!snapshot.bottleneckKey) return acc
      acc[snapshot.bottleneckKey] = (acc[snapshot.bottleneckKey] || 0) + 1
      return acc
    },
    {}
  )

  return (Object.entries(counts)
    .sort((left, right) => right[1] - left[1])[0]?.[0] || null) as ChatSessionOpenSnapshot['bottleneckKey']
}

export function buildChatSessionOpenReport(snapshots: ChatSessionOpenSnapshot[]): ChatSessionOpenReport | null {
  if (!Array.isArray(snapshots) || snapshots.length === 0) return null

  const terminalSnapshots = snapshots.filter((snapshot) => snapshot.status !== 'loading')
  if (terminalSnapshots.length === 0) return null

  const totalValues = terminalSnapshots
    .map((snapshot) => snapshot.totalMs)
    .filter((value): value is number => typeof value === 'number' && Number.isFinite(value))
  const renderReadyValues = terminalSnapshots
    .map((snapshot) => snapshot.renderReadyMs)
    .filter((value): value is number => typeof value === 'number' && Number.isFinite(value))
  const tokenRecoveryValues = terminalSnapshots
    .map((snapshot) => snapshot.tokenRecoveryMs)
    .filter((value): value is number => typeof value === 'number' && Number.isFinite(value))

  const bottleneckCounts = terminalSnapshots.reduce<Partial<Record<NonNullable<ChatSessionOpenSnapshot['bottleneckKey']>, number>>>(
    (acc, snapshot) => {
      if (!snapshot.bottleneckKey) return acc
      acc[snapshot.bottleneckKey] = (acc[snapshot.bottleneckKey] || 0) + 1
      return acc
    },
    {}
  )

  const mostCommonBottleneck = pickDominantBottleneck(terminalSnapshots)

  const phaseSources: Array<{ key: NonNullable<ChatSessionOpenSnapshot['bottleneckKey']>; pick: (snapshot: ChatSessionOpenSnapshot) => number | null }> = [
    { key: 'history_fetch', pick: (snapshot) => snapshot.historyFetchMs },
    { key: 'history_build', pick: (snapshot) => snapshot.historyBuildMs },
    { key: 'preload', pick: (snapshot) => snapshot.preloadMs },
    { key: 'apply', pick: (snapshot) => snapshot.applyMs },
    { key: 'token_recovery', pick: (snapshot) => snapshot.tokenRecoveryMs },
    { key: 'render_commit_wait', pick: (snapshot) => snapshot.renderCommitWaitMs },
  ]

  const phaseRanking = phaseSources
    .map(({ key, pick }) => {
      const values = terminalSnapshots
        .map((snapshot) => pick(snapshot))
        .filter((value): value is number => typeof value === 'number' && Number.isFinite(value))
      return {
        key,
        label: PHASE_LABELS[key],
        sampleCount: values.length,
        dominantCount: terminalSnapshots.filter((snapshot) => snapshot.bottleneckKey === key).length,
        avgMs: average(values),
        p95Ms: percentile(values, 0.95),
        maxMs: values.length > 0 ? Math.max(...values) : null,
      }
    })
    .filter((entry) => entry.sampleCount > 0)
    .sort((left, right) => {
      const rightValue = right.avgMs ?? right.maxMs ?? 0
      const leftValue = left.avgMs ?? left.maxMs ?? 0
      return rightValue - leftValue
    })

  const actionComparisons = Array.from(
    terminalSnapshots.reduce<Map<string, ChatSessionOpenSnapshot[]>>((acc, snapshot) => {
      const key = (typeof snapshot.actionLabel === 'string' && snapshot.actionLabel.trim().length > 0)
        ? snapshot.actionLabel.trim()
        : 'unknown'
      const bucket = acc.get(key)
      if (bucket) {
        bucket.push(snapshot)
      } else {
        acc.set(key, [snapshot])
      }
      return acc
    }, new Map())
  )
    .map(([actionLabel, actionSnapshots]) => {
      const actionTotals = actionSnapshots
        .map((snapshot) => snapshot.totalMs)
        .filter((value): value is number => typeof value === 'number' && Number.isFinite(value))
      return {
        actionLabel,
        sampleCount: actionSnapshots.length,
        readyCount: actionSnapshots.filter((snapshot) => snapshot.status === 'ready').length,
        avgTotalMs: average(actionTotals),
        p95TotalMs: percentile(actionTotals, 0.95),
        dominantBottleneck: pickDominantBottleneck(actionSnapshots),
      }
    })
    .sort((left, right) => {
      const rightValue = right.avgTotalMs ?? right.p95TotalMs ?? 0
      const leftValue = left.avgTotalMs ?? left.p95TotalMs ?? 0
      return rightValue - leftValue
    })

  return {
    sampleCount: terminalSnapshots.length,
    readyCount: terminalSnapshots.filter((snapshot) => snapshot.status === 'ready').length,
    cancelledCount: terminalSnapshots.filter((snapshot) => snapshot.status === 'cancelled').length,
    errorCount: terminalSnapshots.filter((snapshot) => snapshot.status === 'error').length,
    avgTotalMs: average(totalValues),
    avgRenderReadyMs: average(renderReadyValues),
    avgTokenRecoveryMs: average(tokenRecoveryValues),
    maxTotalMs: totalValues.length > 0 ? Math.max(...totalValues) : null,
    p95TotalMs: percentile(totalValues, 0.95),
    mostCommonBottleneck,
    bottleneckCounts,
    phaseRanking,
    actionComparisons,
  }
}

const STARTUP_TIMING_START_KEY = '__KAIT_STARTUP_TIMING_START__'
const STARTUP_TIMING_SEQUENCE_KEY = '__KAIT_STARTUP_TIMING_SEQUENCE__'
const STARTUP_TIMING_MARKS_KEY = '__KAIT_STARTUP_TIMING_MARKS__'
const STARTUP_TIMING_RESOURCES_KEY = '__KAIT_STARTUP_TIMING_RESOURCES__'
const STARTUP_TIMING_ACTIVE_RESOURCES_KEY = '__KAIT_STARTUP_TIMING_ACTIVE_RESOURCES__'
const STARTUP_TIMING_FRAME_KEY = '__KAIT_STARTUP_TIMING_FRAME__'
const STARTUP_TIMING_LONG_TASKS_KEY = '__KAIT_STARTUP_TIMING_LONG_TASKS__'
const STARTUP_TIMING_LONG_TASK_OBSERVER_KEY = '__KAIT_STARTUP_TIMING_LONG_TASK_OBSERVER__'
const STARTUP_TIMING_SNAPSHOT_KEY = '__KAIT_STARTUP_TIMING_SNAPSHOT__'
const STARTUP_TIMING_READY_GATES_KEY = '__KAIT_STARTUP_TIMING_READY_GATES__'

const MAX_STARTUP_MARKS = 200
const MAX_STARTUP_RESOURCES = 100
const MAX_FRAME_GAPS = 2400
const MAX_LONG_TASKS = 200
const REQUIRED_STARTUP_READY_GATES = ['shell_presented', 'store_sync_ready', 'sidebar_critical_data'] as const

export type StartupReadyGate = typeof REQUIRED_STARTUP_READY_GATES[number]

export interface StartupTimingMark {
  sequence: number
  label: string
  atMs: number
  elapsedMs: number
  details?: Record<string, unknown>
}

export interface StartupResourceTiming {
  key: string
  startedAtMs: number
  completedAtMs: number
  durationMs: number
  status: 'success' | 'error'
  details?: Record<string, unknown>
}

export interface StartupNavigationTiming {
  type: string | null
  responseStartMs: number | null
  domInteractiveMs: number | null
  domContentLoadedMs: number | null
  loadEventEndMs: number | null
  transferSize: number | null
  encodedBodySize: number | null
  decodedBodySize: number | null
}

export interface StartupFrameSummary {
  sampleCount: number
  assumedFrameIntervalMs: number
  p50Ms: number | null
  p95Ms: number | null
  p99Ms: number | null
  maxMs: number | null
  over32Ms: number
  over50Ms: number
  over100Ms: number
  estimatedDroppedFrames: number
}

export interface StartupLongTaskSummary {
  count: number
  totalMs: number
  p50Ms: number | null
  p95Ms: number | null
  maxMs: number | null
  over100Ms: number
  over200Ms: number
}

export interface StartupTimingSnapshot {
  schemaVersion: 1
  status: 'collecting' | 'ready'
  capturedAt: string
  elapsedMs: number
  readyLabel: string | null
  navigation: StartupNavigationTiming | null
  marks: StartupTimingMark[]
  resources: StartupResourceTiming[]
  frames: StartupFrameSummary
  longTasks: StartupLongTaskSummary
}

interface StartupFrameState {
  previousAtMs: number | null
  gaps: number[]
}

interface StartupLongTaskSample {
  startTime: number
  duration: number
}

interface StartupTimingWindow extends Window {
  [STARTUP_TIMING_START_KEY]?: number
  [STARTUP_TIMING_SEQUENCE_KEY]?: number
  [STARTUP_TIMING_MARKS_KEY]?: StartupTimingMark[]
  [STARTUP_TIMING_RESOURCES_KEY]?: StartupResourceTiming[]
  [STARTUP_TIMING_ACTIVE_RESOURCES_KEY]?: Record<string, number>
  [STARTUP_TIMING_FRAME_KEY]?: StartupFrameState
  [STARTUP_TIMING_LONG_TASKS_KEY]?: StartupLongTaskSample[]
  [STARTUP_TIMING_LONG_TASK_OBSERVER_KEY]?: PerformanceObserver
  [STARTUP_TIMING_SNAPSHOT_KEY]?: StartupTimingSnapshot
  [STARTUP_TIMING_READY_GATES_KEY]?: Partial<Record<StartupReadyGate, number>>
  __KAIT_STARTUP_PERFORMANCE__?: StartupTimingSnapshot
}

function nowMs(): number {
  if (typeof performance !== 'undefined' && typeof performance.now === 'function') {
    return performance.now()
  }
  return Date.now()
}

function roundMs(value: number): number {
  return Math.round(value * 10) / 10
}

function readNavigationStartMs(): number | null {
  if (typeof performance === 'undefined' || typeof performance.getEntriesByType !== 'function') return null
  const entry = performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming | undefined
  return entry && Number.isFinite(entry.startTime) ? entry.startTime : null
}

function getStartupTimingWindow(): StartupTimingWindow | null {
  if (typeof window === 'undefined') return null
  return window as StartupTimingWindow
}

function getOrCreateStartMs(timingWindow: StartupTimingWindow): number {
  if (typeof timingWindow[STARTUP_TIMING_START_KEY] === 'number') {
    return timingWindow[STARTUP_TIMING_START_KEY] as number
  }
  const start = readNavigationStartMs() ?? nowMs()
  timingWindow[STARTUP_TIMING_START_KEY] = start
  return start
}

function isStartupTimingQueryEnabled(): boolean {
  if (typeof window === 'undefined') return false
  try {
    const params = new URLSearchParams(window.location.search)
    return params.get('startup_timing') === '1' || params.get('debug_startup') === '1'
  } catch {
    return false
  }
}

function isStartupTimingStorageEnabled(): boolean {
  if (typeof window === 'undefined') return false
  try {
    return window.localStorage.getItem('kait-startup-timing') === '1'
  } catch {
    return false
  }
}

function formatStartupTimingDetails(details: Record<string, unknown>): string {
  try {
    return JSON.stringify(details)
  } catch {
    return String(details)
  }
}

function percentile(values: number[], ratio: number): number | null {
  if (values.length === 0) return null
  const sorted = [...values].sort((left, right) => left - right)
  const index = Math.min(sorted.length - 1, Math.max(0, Math.ceil(sorted.length * ratio) - 1))
  return roundMs(sorted[index] ?? 0)
}

function summarizeFrames(gaps: number[]): StartupFrameSummary {
  const assumedFrameIntervalMs = 16.667
  return {
    sampleCount: gaps.length,
    assumedFrameIntervalMs,
    p50Ms: percentile(gaps, 0.5),
    p95Ms: percentile(gaps, 0.95),
    p99Ms: percentile(gaps, 0.99),
    maxMs: gaps.length > 0 ? roundMs(Math.max(...gaps)) : null,
    over32Ms: gaps.filter((value) => value > 32).length,
    over50Ms: gaps.filter((value) => value > 50).length,
    over100Ms: gaps.filter((value) => value > 100).length,
    estimatedDroppedFrames: gaps.reduce(
      (total, value) => total + Math.max(0, Math.floor(value / assumedFrameIntervalMs) - 1),
      0,
    ),
  }
}

function summarizeLongTasks(samples: StartupLongTaskSample[]): StartupLongTaskSummary {
  const durations = samples.map((sample) => sample.duration)
  return {
    count: durations.length,
    totalMs: roundMs(durations.reduce((total, value) => total + value, 0)),
    p50Ms: percentile(durations, 0.5),
    p95Ms: percentile(durations, 0.95),
    maxMs: durations.length > 0 ? roundMs(Math.max(...durations)) : null,
    over100Ms: durations.filter((value) => value > 100).length,
    over200Ms: durations.filter((value) => value > 200).length,
  }
}

function readNavigationTiming(): StartupNavigationTiming | null {
  if (typeof performance === 'undefined' || typeof performance.getEntriesByType !== 'function') return null
  const entry = performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming | undefined
  if (!entry) return null
  const nullable = (value: number): number | null => Number.isFinite(value) && value > 0 ? roundMs(value - entry.startTime) : null
  return {
    type: typeof entry.type === 'string' ? entry.type : null,
    responseStartMs: nullable(entry.responseStart),
    domInteractiveMs: nullable(entry.domInteractive),
    domContentLoadedMs: nullable(entry.domContentLoadedEventEnd),
    loadEventEndMs: nullable(entry.loadEventEnd),
    transferSize: Number.isFinite(entry.transferSize) ? entry.transferSize : null,
    encodedBodySize: Number.isFinite(entry.encodedBodySize) ? entry.encodedBodySize : null,
    decodedBodySize: Number.isFinite(entry.decodedBodySize) ? entry.decodedBodySize : null,
  }
}

export function isStartupTimingEnabled(): boolean {
  return Boolean(import.meta.env.DEV || isStartupTimingQueryEnabled() || isStartupTimingStorageEnabled())
}

export function markStartupTiming(label: string, details?: Record<string, unknown>): void {
  if (!isStartupTimingEnabled()) return
  const timingWindow = getStartupTimingWindow()
  if (!timingWindow) return

  const current = nowMs()
  const start = getOrCreateStartMs(timingWindow)
  const sequence = (timingWindow[STARTUP_TIMING_SEQUENCE_KEY] ?? 0) + 1
  timingWindow[STARTUP_TIMING_SEQUENCE_KEY] = sequence
  const elapsedMs = roundMs(Math.max(0, current - start))
  const marks = timingWindow[STARTUP_TIMING_MARKS_KEY] ?? []
  const nextMark: StartupTimingMark = {
    sequence,
    label,
    atMs: roundMs(current),
    elapsedMs,
    ...(details && Object.keys(details).length > 0 ? { details } : {}),
  }
  timingWindow[STARTUP_TIMING_MARKS_KEY] = [...marks, nextMark].slice(-MAX_STARTUP_MARKS)

  if (details && Object.keys(details).length > 0) {
    console.info(`[StartupTiming] #${sequence} +${Math.round(elapsedMs)}ms ${label} ${formatStartupTimingDetails(details)}`)
    return
  }

  console.info(`[StartupTiming] #${sequence} +${Math.round(elapsedMs)}ms ${label}`)
}

export function startStartupResourceTiming(key: string, details?: Record<string, unknown>): void {
  if (!isStartupTimingEnabled()) return
  const timingWindow = getStartupTimingWindow()
  if (!timingWindow) return
  const active = timingWindow[STARTUP_TIMING_ACTIVE_RESOURCES_KEY] ?? {}
  if (typeof active[key] !== 'number') active[key] = nowMs()
  timingWindow[STARTUP_TIMING_ACTIVE_RESOURCES_KEY] = active
  markStartupTiming(`renderer:startup-resource:${key}:start`, details)
}

export function finishStartupResourceTiming(
  key: string,
  status: StartupResourceTiming['status'] = 'success',
  details?: Record<string, unknown>,
): void {
  if (!isStartupTimingEnabled()) return
  const timingWindow = getStartupTimingWindow()
  if (!timingWindow) return
  const active = timingWindow[STARTUP_TIMING_ACTIVE_RESOURCES_KEY] ?? {}
  const startedAtMs = active[key]
  if (typeof startedAtMs !== 'number') return
  delete active[key]
  const completedAtMs = nowMs()
  const resources = timingWindow[STARTUP_TIMING_RESOURCES_KEY] ?? []
  timingWindow[STARTUP_TIMING_RESOURCES_KEY] = [
    ...resources,
    {
      key,
      startedAtMs: roundMs(startedAtMs),
      completedAtMs: roundMs(completedAtMs),
      durationMs: roundMs(Math.max(0, completedAtMs - startedAtMs)),
      status,
      ...(details && Object.keys(details).length > 0 ? { details } : {}),
    },
  ].slice(-MAX_STARTUP_RESOURCES)
  markStartupTiming(`renderer:startup-resource:${key}:${status}`, details)
}

export function recordStartupFrame(atMs = nowMs()): void {
  if (!isStartupTimingEnabled()) return
  const timingWindow = getStartupTimingWindow()
  if (!timingWindow) return
  const state = timingWindow[STARTUP_TIMING_FRAME_KEY] ?? { previousAtMs: null, gaps: [] }
  if (typeof state.previousAtMs === 'number') {
    const gap = atMs - state.previousAtMs
    if (Number.isFinite(gap) && gap > 0) {
      state.gaps.push(roundMs(gap))
      if (state.gaps.length > MAX_FRAME_GAPS) {
        state.gaps.splice(0, state.gaps.length - MAX_FRAME_GAPS)
      }
    }
  }
  state.previousAtMs = atMs
  timingWindow[STARTUP_TIMING_FRAME_KEY] = state
}

export function startStartupLongTaskObserver(): () => void {
  if (!isStartupTimingEnabled() || typeof PerformanceObserver === 'undefined') return () => {}
  const timingWindow = getStartupTimingWindow()
  if (!timingWindow) return () => {}
  if (timingWindow[STARTUP_TIMING_LONG_TASK_OBSERVER_KEY]) return () => {}

  try {
    const observer = new PerformanceObserver((list) => {
      const samples = timingWindow[STARTUP_TIMING_LONG_TASKS_KEY] ?? []
      for (const entry of list.getEntries()) {
        samples.push({ startTime: roundMs(entry.startTime), duration: roundMs(entry.duration) })
      }
      timingWindow[STARTUP_TIMING_LONG_TASKS_KEY] = samples.slice(-MAX_LONG_TASKS)
    })
    observer.observe({ type: 'longtask', buffered: true })
    timingWindow[STARTUP_TIMING_LONG_TASK_OBSERVER_KEY] = observer
    return () => {
      if (timingWindow[STARTUP_TIMING_LONG_TASK_OBSERVER_KEY] === observer) {
        timingWindow[STARTUP_TIMING_LONG_TASK_OBSERVER_KEY] = undefined
      }
      observer.disconnect()
    }
  } catch {
    return () => {}
  }
}

export function getStartupTimingSnapshot(): StartupTimingSnapshot | null {
  if (!isStartupTimingEnabled()) return null
  const timingWindow = getStartupTimingWindow()
  if (!timingWindow) return null
  const start = getOrCreateStartMs(timingWindow)
  return {
    schemaVersion: 1,
    status: timingWindow[STARTUP_TIMING_SNAPSHOT_KEY]?.status ?? 'collecting',
    capturedAt: new Date().toISOString(),
    elapsedMs: roundMs(Math.max(0, nowMs() - start)),
    readyLabel: timingWindow[STARTUP_TIMING_SNAPSHOT_KEY]?.readyLabel ?? null,
    navigation: readNavigationTiming(),
    marks: [...(timingWindow[STARTUP_TIMING_MARKS_KEY] ?? [])],
    resources: [...(timingWindow[STARTUP_TIMING_RESOURCES_KEY] ?? [])],
    frames: summarizeFrames(timingWindow[STARTUP_TIMING_FRAME_KEY]?.gaps ?? []),
    longTasks: summarizeLongTasks(timingWindow[STARTUP_TIMING_LONG_TASKS_KEY] ?? []),
  }
}

export function markStartupReadinessGate(
  gate: StartupReadyGate,
  details?: Record<string, unknown>,
): void {
  if (!isStartupTimingEnabled()) return
  const timingWindow = getStartupTimingWindow()
  if (!timingWindow) return
  const gates = timingWindow[STARTUP_TIMING_READY_GATES_KEY] ?? {}
  if (typeof gates[gate] !== 'number') {
    gates[gate] = nowMs()
    timingWindow[STARTUP_TIMING_READY_GATES_KEY] = gates
    markStartupTiming(`renderer:startup-ready-gate:${gate}`, details)
  }
  if (REQUIRED_STARTUP_READY_GATES.every((requiredGate) => typeof gates[requiredGate] === 'number')) {
    finalizeStartupTimingAfterNextPaint('renderer:studio:interaction-ready')
  }
}

export function finalizeStartupTimingAfterNextPaint(readyLabel: string): () => void {
  if (!isStartupTimingEnabled() || typeof window === 'undefined') return () => {}
  if (typeof window.requestAnimationFrame !== 'function') {
    finalizeStartupTiming(readyLabel)
    return () => {}
  }

  let frameId: number | null = null
  let timeoutId: number | null = null
  frameId = window.requestAnimationFrame(() => {
    frameId = null
    timeoutId = window.setTimeout(() => {
      timeoutId = null
      finalizeStartupTiming(readyLabel)
    }, 0)
  })

  return () => {
    if (frameId !== null) window.cancelAnimationFrame(frameId)
    if (timeoutId !== null) window.clearTimeout(timeoutId)
  }
}

export function finalizeStartupTiming(readyLabel: string): StartupTimingSnapshot | null {
  if (!isStartupTimingEnabled()) return null
  const existingWindow = getStartupTimingWindow()
  if (existingWindow?.[STARTUP_TIMING_SNAPSHOT_KEY]?.status === 'ready') {
    return existingWindow[STARTUP_TIMING_SNAPSHOT_KEY] as StartupTimingSnapshot
  }
  markStartupTiming(readyLabel)
  const timingWindow = getStartupTimingWindow()
  if (!timingWindow) return null
  const snapshot = getStartupTimingSnapshot()
  if (!snapshot) return null
  const finalized: StartupTimingSnapshot = {
    ...snapshot,
    status: 'ready',
    readyLabel,
  }
  timingWindow[STARTUP_TIMING_SNAPSHOT_KEY] = finalized
  timingWindow.__KAIT_STARTUP_PERFORMANCE__ = finalized
  timingWindow.dispatchEvent(new CustomEvent<StartupTimingSnapshot>('kait:startup-performance-ready', {
    detail: finalized,
  }))
  console.info('[StartupTiming] snapshot', finalized)
  return finalized
}

export function resetStartupTimingForTests(): void {
  const timingWindow = getStartupTimingWindow()
  if (!timingWindow) return
  timingWindow[STARTUP_TIMING_LONG_TASK_OBSERVER_KEY]?.disconnect()
  timingWindow[STARTUP_TIMING_START_KEY] = undefined
  timingWindow[STARTUP_TIMING_SEQUENCE_KEY] = undefined
  timingWindow[STARTUP_TIMING_MARKS_KEY] = undefined
  timingWindow[STARTUP_TIMING_RESOURCES_KEY] = undefined
  timingWindow[STARTUP_TIMING_ACTIVE_RESOURCES_KEY] = undefined
  timingWindow[STARTUP_TIMING_FRAME_KEY] = undefined
  timingWindow[STARTUP_TIMING_LONG_TASKS_KEY] = undefined
  timingWindow[STARTUP_TIMING_LONG_TASK_OBSERVER_KEY] = undefined
  timingWindow[STARTUP_TIMING_READY_GATES_KEY] = undefined
  timingWindow[STARTUP_TIMING_SNAPSHOT_KEY] = undefined
  timingWindow.__KAIT_STARTUP_PERFORMANCE__ = undefined
}

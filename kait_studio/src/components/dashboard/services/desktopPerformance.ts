import { writeReactScanStorageOverride } from '../../../utils/reactScan'

export const DESKTOP_PERFORMANCE_ALERT_EVENT = 'kait:desktop-performance-alert'
const RENDERER_SURGE_THRESHOLD_KB = 96 * 1024
const RENDERER_HEAVY_THRESHOLD_KB = 768 * 1024

export interface DesktopPerformanceAlert {
  id: string
  severity: 'warning' | 'critical'
  title: string
  message: string
  createdAt: number
  processId?: number | null
  windowId?: number | null
}

export interface DesktopProfilerSampleLike {
  timestamp?: number
  isoTime?: string
  main?: {
    memory?: {
      workingSetSize?: number | null
      privateBytes?: number | null
      [key: string]: unknown
    } | null
    heap?: {
      usedHeapSize?: number | null
      [key: string]: unknown
    } | null
    [key: string]: unknown
  } | null
  summary?: {
    totalWorkingSetSize?: number | null
    mainUsedHeapSize?: number | null
    totalProcessCount?: number | null
    [key: string]: unknown
  }
  processes?: Array<{
    pid?: number | null
    type?: string | null
    memory?: {
      workingSetSize?: number | null
      privateBytes?: number | null
      [key: string]: unknown
    } | null
    [key: string]: unknown
  }>
  windows?: Array<{
    windowId?: number | null
    role?: string | null
    visible?: boolean | null
    title?: string | null
    url?: string | null
    renderer?: {
      processId?: number | null
      osProcessId?: number | null
      backgroundThrottling?: boolean | null
      [key: string]: unknown
    } | null
    devTools?: {
      processId?: number | null
      osProcessId?: number | null
      url?: string | null
      [key: string]: unknown
    } | null
    [key: string]: unknown
  }>
  [key: string]: unknown
}

export interface DesktopProfilerStatusLike {
  active?: boolean
  startedAt?: number | null
  startedBy?: string | null
  latestSample?: DesktopProfilerSampleLike | null
  latestSummary?: Record<string, unknown> | null
  recentSamples?: DesktopProfilerSampleLike[] | null
  lastHeapSnapshotPath?: string | null
  capabilities?: {
    mainHeapSnapshot?: boolean
    rendererHeapSnapshot?: boolean
    optimizeRuntime?: boolean
    [key: string]: unknown
  } | null
  [key: string]: unknown
}

interface DesktopPerformanceTraceBridge {
  profilerStart?: () => Promise<Record<string, unknown>>
  profilerStop?: () => Promise<Record<string, unknown>>
  profilerStatus?: () => Promise<Record<string, unknown>>
  profilerSnapshot?: () => Promise<Record<string, unknown>>
  openProfilerDir?: () => Promise<Record<string, unknown>>
  captureHeapSnapshot?: (target?: string) => Promise<Record<string, unknown>>
  optimizeRuntime?: () => Promise<Record<string, unknown>>
  onProfilerStatus?: (callback: (data: Record<string, unknown>) => void) => () => void
}

function toNumberOrNull(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

export function kilobytesToMegabytes(value: unknown): number {
  const normalized = toNumberOrNull(value)
  if (normalized === null) return 0
  return Math.round((normalized / 1024) * 10) / 10
}

export function getDesktopPerformanceBridge(): DesktopPerformanceTraceBridge | null {
  if (typeof window === 'undefined') return null
  const bridge = window.kaitDesktop?.performanceTrace
  return bridge && typeof bridge === 'object' ? bridge : null
}

export function normalizeDesktopProfilerStatus(raw: unknown): DesktopProfilerStatusLike {
  const source = raw && typeof raw === 'object' ? raw as DesktopProfilerStatusLike : {}
  return {
    ...source,
    active: source.active === true,
    recentSamples: Array.isArray(source.recentSamples) ? source.recentSamples : [],
    latestSample: source.latestSample && typeof source.latestSample === 'object' ? source.latestSample : null,
    latestSummary: source.latestSummary && typeof source.latestSummary === 'object' ? source.latestSummary : null,
    capabilities: source.capabilities && typeof source.capabilities === 'object' ? source.capabilities : null,
  }
}

export async function fetchDesktopProfilerStatus(): Promise<DesktopProfilerStatusLike | null> {
  const bridge = getDesktopPerformanceBridge()
  if (!bridge?.profilerStatus) return null
  const status = await bridge.profilerStatus()
  return normalizeDesktopProfilerStatus(status)
}

export async function startDesktopProfiler(): Promise<Record<string, unknown> | null> {
  const bridge = getDesktopPerformanceBridge()
  if (!bridge?.profilerStart) return null
  return bridge.profilerStart()
}

export async function stopDesktopProfiler(): Promise<Record<string, unknown> | null> {
  const bridge = getDesktopPerformanceBridge()
  if (!bridge?.profilerStop) return null
  return bridge.profilerStop()
}

export async function snapshotDesktopProfiler(): Promise<Record<string, unknown> | null> {
  const bridge = getDesktopPerformanceBridge()
  if (!bridge?.profilerSnapshot) return null
  return bridge.profilerSnapshot()
}

export async function captureDesktopHeapSnapshot(target = 'main'): Promise<Record<string, unknown> | null> {
  const bridge = getDesktopPerformanceBridge()
  if (!bridge?.captureHeapSnapshot) return null
  return bridge.captureHeapSnapshot(target)
}

export async function openDesktopProfilerDir(): Promise<Record<string, unknown> | null> {
  const bridge = getDesktopPerformanceBridge()
  if (!bridge?.openProfilerDir) return null
  return bridge.openProfilerDir()
}

export async function optimizeDesktopRuntime(): Promise<Record<string, unknown> | null> {
  const bridge = getDesktopPerformanceBridge()
  if (!bridge?.optimizeRuntime) return null
  return bridge.optimizeRuntime()
}

export function subscribeDesktopProfilerStatus(
  callback: (status: DesktopProfilerStatusLike) => void,
): (() => void) | null {
  const bridge = getDesktopPerformanceBridge()
  if (!bridge?.onProfilerStatus) return null
  return bridge.onProfilerStatus((payload) => {
    callback(normalizeDesktopProfilerStatus(payload))
  })
}

export function buildDesktopTrendPoints(status: DesktopProfilerStatusLike | null): Array<{
  label: string
  mainHeapMb: number
  totalWorkingSetMb: number
  rendererWorkingSetMb: number
}> {
  const samples = Array.isArray(status?.recentSamples) ? status?.recentSamples : []
  return samples.map((sample, index) => {
    const rendererWorkingSetKb = (Array.isArray(sample.processes) ? sample.processes : [])
      .filter((process) => isRendererProcessType(process?.type))
      .reduce((sum, process) => sum + (toNumberOrNull(process?.memory?.workingSetSize) || 0), 0)

    return {
      label: typeof sample.isoTime === 'string' && sample.isoTime
        ? new Date(sample.isoTime).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
        : `#${index + 1}`,
      mainHeapMb: kilobytesToMegabytes(sample.summary?.mainUsedHeapSize),
      totalWorkingSetMb: kilobytesToMegabytes(sample.summary?.totalWorkingSetSize),
      rendererWorkingSetMb: kilobytesToMegabytes(rendererWorkingSetKb),
    }
  })
}

export function buildDesktopProcessBreakdown(status: DesktopProfilerStatusLike | null): Array<{
  label: string
  workingSetMb: number
  privateMb: number
}> {
  const latestSample = status?.latestSample
  const buckets = new Map<string, { workingSetKb: number; privateKb: number }>()

  const push = (label: string, workingSetKb: number, privateKb: number) => {
    const current = buckets.get(label) || { workingSetKb: 0, privateKb: 0 }
    current.workingSetKb += workingSetKb
    current.privateKb += privateKb
    buckets.set(label, current)
  }

  // The main process is deliberately NOT pushed as its own bucket. `summary`
  // (totalWorkingSetSize / totalProcessCount, rendered as the "Total working set" and
  // "Processes" KPIs) iterates `sample.processes` only, so adding a synthetic 'Main'
  // bar here made the breakdown sum exceed the total printed next to it. The main
  // process already appears in `processes` as its Browser-typed entry.

  const latestProcesses = latestSample && Array.isArray(latestSample.processes)
    ? latestSample.processes
    : []
  for (const process of latestProcesses) {
    const label = mapProcessTypeToLabel(process?.type)
    push(
      label,
      toNumberOrNull(process?.memory?.workingSetSize) || 0,
      toNumberOrNull(process?.memory?.privateBytes) || 0,
    )
  }

  return Array.from(buckets.entries())
    .map(([label, values]) => ({
      label,
      workingSetMb: kilobytesToMegabytes(values.workingSetKb),
      privateMb: kilobytesToMegabytes(values.privateKb),
    }))
    .sort((a, b) => b.workingSetMb - a.workingSetMb)
}

export function buildDesktopWindowRows(status: DesktopProfilerStatusLike | null): Array<{
  windowId: number | null
  role: string
  title: string
  url: string
  visible: boolean | null
  processId: number | null
  osProcessId: number | null
  backgroundThrottling: boolean | null
}> {
  const latestSample = status?.latestSample
  const latestWindows = latestSample && Array.isArray(latestSample.windows)
    ? latestSample.windows
    : []
  return latestWindows.map((windowInfo) => {
    const renderer = windowInfo && typeof windowInfo === 'object'
      ? ((windowInfo.renderer as Record<string, any> | null) ?? null)
      : null

    return {
      windowId: toNumberOrNull(windowInfo?.windowId),
      role: String(windowInfo?.role || 'window'),
      title: String(windowInfo?.title || ''),
      url: String(windowInfo?.url || ''),
      visible: typeof windowInfo?.visible === 'boolean' ? windowInfo.visible : null,
      processId: toNumberOrNull(renderer?.processId),
      osProcessId: toNumberOrNull(renderer?.osProcessId),
      backgroundThrottling:
        typeof renderer?.backgroundThrottling === 'boolean'
          ? renderer.backgroundThrottling
          : null,
    }
  })
}

export function buildHeapSnapshotTargets(status: DesktopProfilerStatusLike | null): Array<{
  value: string
  label: string
}> {
  const rows = buildDesktopWindowRows(status)
  const targets = [{ value: 'main', label: 'Main process' }]
  for (const row of rows) {
    if (row.windowId === null) continue
    targets.push({
      value: `window:${row.windowId}`,
      label: `${row.role} window #${row.windowId}`,
    })
  }
  return targets
}

function isRendererProcessType(type: unknown): boolean {
  const normalized = String(type || '').trim().toLowerCase()
  return normalized === 'tab' || normalized === 'renderer'
}

function mapProcessTypeToLabel(type: unknown): string {
  const normalized = String(type || '').trim().toLowerCase()
  if (!normalized) return 'Other'
  if (normalized === 'tab' || normalized === 'renderer') return 'Renderer'
  if (normalized === 'gpu') return 'GPU'
  if (normalized === 'utility') return 'Utility'
  if (normalized === 'browser') return 'Browser'
  return normalized.charAt(0).toUpperCase() + normalized.slice(1)
}

export function detectDesktopPerformanceAlerts(
  previousStatus: DesktopProfilerStatusLike | null,
  nextStatus: DesktopProfilerStatusLike | null,
): DesktopPerformanceAlert[] {
  const previousSample = previousStatus?.latestSample
  const nextSample = nextStatus?.latestSample
  if (!nextSample || !Array.isArray(nextSample.processes)) return []

  const previousByPid = new Map<number, { workingSetSize: number }>()
  for (const process of Array.isArray(previousSample?.processes) ? previousSample.processes : []) {
    const pid = toNumberOrNull(process?.pid)
    const workingSetSize = toNumberOrNull(process?.memory?.workingSetSize)
    if (pid === null || workingSetSize === null) continue
    previousByPid.set(pid, { workingSetSize })
  }

  const windowByProcessId = new Map<number, { windowId: number | null; role: string }>()
  for (const row of buildDesktopWindowRows(nextStatus)) {
    if (row.processId === null) continue
    windowByProcessId.set(row.processId, { windowId: row.windowId, role: row.role })
  }

  const sampleTimestamp = toNumberOrNull(nextSample.timestamp) || Date.now()
  const alerts: DesktopPerformanceAlert[] = []

  for (const process of nextSample.processes) {
    if (!isRendererProcessType(process?.type)) continue
    const pid = toNumberOrNull(process?.pid)
    const workingSetSize = toNumberOrNull(process?.memory?.workingSetSize)
    if (pid === null || workingSetSize === null) continue

    // A pid absent from the previous sample has NO measured growth. Treating the
    // missing baseline as 0 made the first sighting of any renderer report its whole
    // working set as a surge, so opening the card fired "Renderer memory surge
    // detected" for a process that had not grown at all.
    const previousEntry = previousByPid.get(pid)
    const delta = previousEntry ? workingSetSize - previousEntry.workingSetSize : null
    const windowInfo = windowByProcessId.get(pid)

    if (delta !== null && delta >= RENDERER_SURGE_THRESHOLD_KB) {
      alerts.push({
        id: `renderer-surge:${pid}:${sampleTimestamp}`,
        severity: 'warning',
        title: 'Renderer memory surge detected',
        message: `${windowInfo?.role || 'renderer'} process ${pid} grew by ${kilobytesToMegabytes(delta)} MB.`,
        createdAt: sampleTimestamp,
        processId: pid,
        windowId: windowInfo?.windowId ?? null,
      })
    }

    if (workingSetSize >= RENDERER_HEAVY_THRESHOLD_KB) {
      alerts.push({
        id: `renderer-heavy:${pid}:${sampleTimestamp}`,
        severity: 'critical',
        title: 'Renderer memory is heavy',
        message: `${windowInfo?.role || 'renderer'} process ${pid} is using ${kilobytesToMegabytes(workingSetSize)} MB working set.`,
        createdAt: sampleTimestamp,
        processId: pid,
        windowId: windowInfo?.windowId ?? null,
      })
    }
  }

  return alerts
}

export function emitDesktopPerformanceAlert(alert: DesktopPerformanceAlert): void {
  if (typeof window === 'undefined') return
  window.dispatchEvent(new CustomEvent(DESKTOP_PERFORMANCE_ALERT_EVENT, {
    detail: alert,
  }))
}

export async function runDesktopOptimizationPill(): Promise<{
  profilerStarted: boolean
  optimizeResult: Record<string, unknown> | null
  snapshotResult: Record<string, unknown> | null
  reactScanDisabledForNextReload: boolean
}> {
  let profilerStarted = false
  const bridge = getDesktopPerformanceBridge()
  if (bridge?.profilerStart) {
    const status = await fetchDesktopProfilerStatus()
    if (!status?.active) {
      await bridge.profilerStart()
      profilerStarted = true
    }
  }

  if (typeof window !== 'undefined') {
    writeReactScanStorageOverride(false, window.localStorage)
  }

  const optimizeResult = await optimizeDesktopRuntime()
  const snapshotResult = await snapshotDesktopProfiler()

  return {
    profilerStarted,
    optimizeResult,
    snapshotResult,
    reactScanDisabledForNextReload: true,
  }
}

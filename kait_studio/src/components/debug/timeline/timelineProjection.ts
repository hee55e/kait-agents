import type { Trace, TraceNode } from '../trace'

/**
 * Pure projection of a Trace into the three timeline geometries.
 *
 * chain  — sequential entries where parallel groups fold their slot nodes
 *          into branches (slots never render twice in the main rail).
 * scope  — per-node spikes on a time axis (x = start offset, h = duration).
 * lanes  — per-node clips grouped by lane (node family), packed into
 *          sub-rows when clips overlap.
 *
 * Time axis honesty: offsets prefer real block timestamps; when coverage is
 * too sparse the projection falls back to a cumulative (sequential) axis and
 * says so via `timeAxis`, so views can label the approximation.
 */

export type TimelineMode = 'chain' | 'scope' | 'lanes'

export interface TimelineEntry {
  kind: 'node' | 'parallel'
  node: TraceNode
  branches: TraceNode[]
}

export interface TimelinePoint {
  node: TraceNode
  offsetMs: number
  durationMs: number
  lane: TimelineLaneId
  inParallel: boolean
}

export type TimelineLaneId = 'llm' | 'tool' | 'script' | 'merge' | 'other'

export const TIMELINE_LANE_ORDER: TimelineLaneId[] = ['llm', 'tool', 'script', 'merge', 'other']

export interface TimelineLaneClip {
  point: TimelinePoint
  leftPct: number
  widthPct: number
  subRow: number
}

export interface TimelineLane {
  id: TimelineLaneId
  clips: TimelineLaneClip[]
  subRowCount: number
}

export interface TimelineProjection {
  entries: TimelineEntry[]
  maxDuration: number
  parallelGroupCount: number
  points: TimelinePoint[]
  totalSpanMs: number
  timeAxis: 'timestamp' | 'cumulative'
  lanes: TimelineLane[]
}

const TIMESTAMP_COVERAGE_THRESHOLD = 0.6
const MIN_CLIP_WIDTH_PCT = 0.6
const MAX_LANE_SUB_ROWS = 3

export function isParallelSlotNode(node: TraceNode): boolean {
  const groupId = node.metadata?.groupId
  if (!(typeof groupId === 'string' && groupId.trim())) return false
  return node.id.includes('-parallel-slot-') || node.type === 'parallel_slot'
}

export function resolveTimelineLane(node: TraceNode): TimelineLaneId {
  switch ((node.type || '').toLowerCase()) {
    case 'llm':
    case 'llm_node':
    case 'llm_output':
      return 'llm'
    case 'tool':
    case 'tool_node':
    case 'native_tool':
      return 'tool'
    case 'script':
    case 'script_node':
      return 'script'
    case 'merge':
    case 'merge_node':
    case 'aggregator':
      return 'merge'
    default:
      return 'other'
  }
}

function parseNodeTimestamp(node: TraceNode): number | null {
  const raw = node.metadata?.timestamp
  if (typeof raw !== 'string' || !raw) return null
  const parsed = Date.parse(raw)
  return Number.isNaN(parsed) ? null : parsed
}

function buildEntries(nodes: TraceNode[]): { entries: TimelineEntry[]; parallelGroupCount: number } {
  const slotsByGroup = new Map<string, TraceNode[]>()
  for (const node of nodes) {
    if (!isParallelSlotNode(node)) continue
    const groupId = String(node.metadata?.groupId)
    const bucket = slotsByGroup.get(groupId)
    if (bucket) bucket.push(node)
    else slotsByGroup.set(groupId, [node])
  }

  const entries: TimelineEntry[] = []
  const consumedGroups = new Set<string>()
  let parallelGroupCount = 0

  for (const node of nodes) {
    if (isParallelSlotNode(node)) {
      // Folded into its group's branches; orphan slots (no group node) fall
      // back to plain rows so nothing silently disappears.
      const groupId = String(node.metadata?.groupId)
      if (consumedGroups.has(groupId) || nodes.some((candidate) => candidate.type === 'parallel' && candidate.metadata?.groupId === groupId)) {
        continue
      }
      entries.push({ kind: 'node', node, branches: [] })
      continue
    }

    if (node.type === 'parallel' && typeof node.metadata?.groupId === 'string') {
      const groupId = node.metadata.groupId
      consumedGroups.add(groupId)
      parallelGroupCount += 1
      entries.push({ kind: 'parallel', node, branches: slotsByGroup.get(groupId) ?? [] })
      continue
    }

    entries.push({ kind: 'node', node, branches: [] })
  }

  return { entries, parallelGroupCount }
}

function buildPoints(entries: TimelineEntry[]): { points: TimelinePoint[]; timeAxis: 'timestamp' | 'cumulative'; totalSpanMs: number } {
  const executable: Array<{ node: TraceNode; inParallel: boolean; groupIndex: number }> = []
  entries.forEach((entry, index) => {
    if (entry.kind === 'parallel') {
      entry.branches.forEach((branch) => executable.push({ node: branch, inParallel: true, groupIndex: index }))
      return
    }
    executable.push({ node: entry.node, inParallel: false, groupIndex: index })
  })

  const timestamps = executable.map(({ node }) => parseNodeTimestamp(node))
  const covered = timestamps.filter((value): value is number => value !== null)
  const useTimestamps = executable.length > 0
    && covered.length / executable.length >= TIMESTAMP_COVERAGE_THRESHOLD
    && Math.max(...covered) > Math.min(...covered)

  const points: TimelinePoint[] = []

  if (useTimestamps) {
    const base = Math.min(...covered)
    let fallbackCursor = 0
    executable.forEach(({ node, inParallel }, index) => {
      const ts = timestamps[index]
      const offsetMs = ts !== null ? ts - base : fallbackCursor
      const durationMs = Math.max(node.duration || 0, 0)
      fallbackCursor = offsetMs + durationMs
      points.push({ node, offsetMs, durationMs, lane: resolveTimelineLane(node), inParallel })
    })
  } else {
    let cursor = 0
    entries.forEach((entry) => {
      if (entry.kind === 'parallel') {
        let widest = 0
        for (const branch of entry.branches) {
          const durationMs = Math.max(branch.duration || 0, 0)
          points.push({ node: branch, offsetMs: cursor, durationMs, lane: resolveTimelineLane(branch), inParallel: true })
          widest = Math.max(widest, durationMs)
        }
        cursor += widest
        return
      }
      const durationMs = Math.max(entry.node.duration || 0, 0)
      points.push({ node: entry.node, offsetMs: cursor, durationMs, lane: resolveTimelineLane(entry.node), inParallel: false })
      cursor += durationMs
    })
  }

  const totalSpanMs = points.reduce((span, point) => Math.max(span, point.offsetMs + point.durationMs), 0)
  return { points, timeAxis: useTimestamps ? 'timestamp' : 'cumulative', totalSpanMs }
}

function buildLanes(points: TimelinePoint[], totalSpanMs: number): TimelineLane[] {
  const span = totalSpanMs > 0 ? totalSpanMs : 1
  const byLane = new Map<TimelineLaneId, TimelinePoint[]>()
  for (const point of points) {
    const bucket = byLane.get(point.lane)
    if (bucket) bucket.push(point)
    else byLane.set(point.lane, [point])
  }

  const lanes: TimelineLane[] = []
  for (const laneId of TIMELINE_LANE_ORDER) {
    const lanePoints = byLane.get(laneId)
    if (!lanePoints || lanePoints.length === 0) continue

    lanePoints.sort((a, b) => a.offsetMs - b.offsetMs)
    const subRowEnds: number[] = []
    const clips: TimelineLaneClip[] = lanePoints.map((point) => {
      const leftPct = (point.offsetMs / span) * 100
      const widthPct = Math.max((point.durationMs / span) * 100, MIN_CLIP_WIDTH_PCT)
      let subRow = subRowEnds.findIndex((end) => point.offsetMs >= end)
      if (subRow === -1) {
        subRow = subRowEnds.length < MAX_LANE_SUB_ROWS ? subRowEnds.length : subRowEnds.length - 1
      }
      subRowEnds[subRow] = Math.max(subRowEnds[subRow] ?? 0, point.offsetMs + point.durationMs)
      return { point, leftPct, widthPct, subRow }
    })

    lanes.push({ id: laneId, clips, subRowCount: Math.min(subRowEnds.length || 1, MAX_LANE_SUB_ROWS) })
  }

  return lanes
}

export function buildTimelineProjection(trace: Trace | null): TimelineProjection {
  const nodes = trace?.nodes ?? []
  const { entries, parallelGroupCount } = buildEntries(nodes)
  const { points, timeAxis, totalSpanMs } = buildPoints(entries)

  let maxDuration = 1
  for (const point of points) maxDuration = Math.max(maxDuration, point.durationMs)
  for (const entry of entries) maxDuration = Math.max(maxDuration, entry.node.duration || 0)

  return {
    entries,
    maxDuration,
    parallelGroupCount,
    points,
    totalSpanMs,
    timeAxis,
    lanes: buildLanes(points, totalSpanMs),
  }
}

export function formatTimelineDuration(ms: number): string {
  if (ms >= 10000) return `${(ms / 1000).toFixed(1)}s`
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)}s`
  return `${Math.round(ms)}ms`
}

/**
 * Auto-fit is retried rather than run once: a 600-node simulation is still
 * expanding well after the first second, and fitting only early leaves the graph
 * as a small island in the middle of the pane.
 */
export const INITIAL_AUTO_FIT_ATTEMPTS_MS = [140, 360, 760, 1250, 2200, 3600] as const

/** Viewport padding for `zoomToFit`, in px. Tight enough to actually fill the pane. */
export const AUTO_FIT_PADDING_PX = 46

const LOW_DETAIL_NODE_COUNT_THRESHOLD = 180
const LOW_DETAIL_GLOBAL_SCALE_THRESHOLD = 1.65

const clamp01 = (value: number): number => Math.min(1, Math.max(0, value))

export interface CorpusGraphSimulationRelief {
  pressure: number
  cooldownScale: number
  warmupScale: number
  chargeDistancePenalty: number
}

export const resolveCorpusGraphSimulationRelief = (nodeCount: number): CorpusGraphSimulationRelief => {
  const pressure = clamp01((nodeCount - 220) / 260)
  return {
    pressure,
    cooldownScale: 1 - pressure * 0.36,
    warmupScale: 1 - pressure * 0.42,
    chargeDistancePenalty: pressure * 0.9,
  }
}

export interface CorpusGraphLowDetailNodePaintInput {
  nodeCount: number
  globalScale: number
  isActive: boolean
  isNew?: boolean
}

export const shouldUseLowDetailCorpusGraphNodePaint = ({
  nodeCount,
  globalScale,
  isActive,
  isNew = false,
}: CorpusGraphLowDetailNodePaintInput): boolean => {
  if (isActive || isNew) return false
  if (nodeCount < LOW_DETAIL_NODE_COUNT_THRESHOLD) return false
  return globalScale < LOW_DETAIL_GLOBAL_SCALE_THRESHOLD
}

/**
 * Label painting costs a `measureText` plus a rounded-rect fill and stroke per node.
 * Unbudgeted, "always show labels" on a 600-node corpus means 600 text measurements
 * per frame — and the labels overlap into an unreadable mat anyway. The budget keeps
 * the highest-degree nodes labeled (the ones that orient you) and lets interaction
 * reveal the rest.
 */
export interface CorpusGraphLabelPolicy {
  /** Number of degree-ranked nodes eligible for a resting label. */
  maxRestingLabels: number
  /** Below this zoom, only interaction can produce a label. */
  minGlobalScale: number
}

const LABEL_BUDGET_TIERS: ReadonlyArray<{ upToNodeCount: number; maxRestingLabels: number }> = [
  { upToNodeCount: 60, maxRestingLabels: 60 },
  { upToNodeCount: 140, maxRestingLabels: 90 },
  { upToNodeCount: 320, maxRestingLabels: 70 },
  { upToNodeCount: 700, maxRestingLabels: 48 },
]

const LABEL_BUDGET_FLOOR = 32

export const resolveCorpusGraphLabelPolicy = (nodeCount: number): CorpusGraphLabelPolicy => {
  const tier = LABEL_BUDGET_TIERS.find((candidate) => nodeCount <= candidate.upToNodeCount)

  return {
    maxRestingLabels: tier ? tier.maxRestingLabels : LABEL_BUDGET_FLOOR,
    minGlobalScale: nodeCount <= 140 ? 1 : nodeCount <= 320 ? 1.35 : 1.75,
  }
}

export interface CorpusGraphLabelPaintInput {
  policy: CorpusGraphLabelPolicy
  /** Node position when sorted by descending degree. 0 is the most connected node. */
  degreeRank: number
  globalScale: number
  interaction: number
  alwaysShowLabels: boolean
  isNeighbor?: boolean
}

const LABEL_INTERACTION_THRESHOLD = 0.16

export const shouldPaintCorpusGraphLabel = ({
  policy,
  degreeRank,
  globalScale,
  interaction,
  alwaysShowLabels,
}: CorpusGraphLabelPaintInput): boolean => {
  // Interaction always wins: hovering must name what you are pointing at.
  if (interaction > LABEL_INTERACTION_THRESHOLD) return true
  if (globalScale < policy.minGlobalScale) return false
  if (alwaysShowLabels) return degreeRank < policy.maxRestingLabels
  // Zoomed in far enough that the viewport itself is the budget.
  return globalScale > 2.55 && degreeRank < policy.maxRestingLabels
}

/**
 * Directional particles are the "signal propagation" cue. They are re-simulated
 * every frame per link, so they are only ever granted to the focused node's
 * incident edges, and the count drops as that neighborhood grows.
 */
export const resolveCorpusGraphSignalParticleCount = (neighborLinkCount: number): number => {
  if (neighborLinkCount <= 0) return 0
  if (neighborLinkCount <= 12) return 3
  if (neighborLinkCount <= 40) return 2
  if (neighborLinkCount <= 120) return 1
  return 0
}

/** Canvas labels use fixed screen pixels, independent of graph zoom. */
export const CORPUS_GRAPH_LABEL_WIDTH_PX = 156
export const CORPUS_GRAPH_LABEL_HEIGHT_PX = 18
export const CORPUS_GRAPH_LABEL_SCREEN_LIMIT = 24
export const CORPUS_GRAPH_TIMELAPSE_CADENCE_MS = 100

export interface CorpusGraphLabelBox {
  x: number
  y: number
  width: number
  height: number
}

/** Reserve only fully visible, non-overlapping boxes; the array is reset each frame. */
export const reserveCorpusGraphLabelBox = (
  boxes: CorpusGraphLabelBox[],
  box: CorpusGraphLabelBox,
  viewport: { width: number; height: number }
): boolean => {
  if (boxes.length >= CORPUS_GRAPH_LABEL_SCREEN_LIMIT) return false
  if (![box.x, box.y, box.width, box.height].every(Number.isFinite)) return false
  if (box.width <= 0 || box.height <= 0 || box.width > CORPUS_GRAPH_LABEL_WIDTH_PX
    || box.height > CORPUS_GRAPH_LABEL_HEIGHT_PX) return false
  if (box.x < 4 || box.y < 4 || box.x + box.width > viewport.width - 4
    || box.y + box.height > viewport.height - 4) return false
  const gap = 4
  if (boxes.some((other) => box.x < other.x + other.width + gap
    && box.x + box.width + gap > other.x && box.y < other.y + other.height + gap
    && box.y + box.height + gap > other.y)) return false
  boxes.push(box)
  return true
}

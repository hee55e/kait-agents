import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type MutableRefObject,
} from 'react'
import ForceGraph2D, { type ForceGraphMethods } from 'react-force-graph-2d'
import * as d3 from 'd3-force'
import {
  Loader2,
  ChevronDown,
  ChevronRight,
  Search,
  Play,
  Pause,
  Settings,
  X,
  Plus,
  Minus,
  RotateCcw,
  Orbit,
} from 'lucide-react'
import clsx from 'clsx'
import useNeuralStore, { RELATION_TYPES, selectNeuralProcessorState } from '../../../stores/neuralStore'
import useStore from '../../../stores/useStore'
import type { CorpusContextProjection } from '../../../api/conversationCorpus.contract'
import { normalizeCorpusContextProjection } from '../../../utils/corpusProjection'
import { rampAt } from './corpusGraphColor'
import {
  CORPUS_NODE_GLYPH_FILLED,
  CORPUS_NODE_GLYPH_PATHS,
  CORPUS_NODE_SHAPE_EXTENTS,
  CORPUS_NODE_SHAPE_PATHS,
  getNodeGlyphPath,
  getNodeShapePath,
  resolveNodeShapeKey,
  type CorpusNodeShapeKey,
} from './corpusGraphNodeShapes'
import {
  buildCorpusGraphPalette,
  getThemeSignature,
  type CorpusGraphPalette,
} from './corpusGraphPalette'
import { buildCorpusGraphPaintKit, type CorpusGraphPaintKit } from './corpusGraphPaintKit'
import {
  analyzeCorpusGraphHierarchy,
  buildCorpusGraphBackbone,
  buildLayeredLayoutModel,
  getLayeredTargetRadius,
  stableUnitFromId,
  type LayeredLayoutModel,
} from './corpusGraphLayoutModel'
import {
  AUTO_FIT_PADDING_PX,
  CORPUS_GRAPH_LABEL_WIDTH_PX,
  CORPUS_GRAPH_LABEL_HEIGHT_PX,
  CORPUS_GRAPH_TIMELAPSE_CADENCE_MS,
  reserveCorpusGraphLabelBox,
  type CorpusGraphLabelBox,
  INITIAL_AUTO_FIT_ATTEMPTS_MS,
  resolveCorpusGraphLabelPolicy,
  resolveCorpusGraphSignalParticleCount,
  resolveCorpusGraphSimulationRelief,
  shouldPaintCorpusGraphLabel,
  shouldUseLowDetailCorpusGraphNodePaint,
  type CorpusGraphLabelPolicy,
} from './corpusGraphPerformancePolicy'

interface GraphNode {
  id: string
  name: string
  nodeType: 'memory' | 'tag' | 'folder' | 'module' | 'default' | string
  imprintType?: string
  isOn: boolean
  contextProjection: CorpusContextProjection
  val: number
  connectionCount: number
  createdAt?: string
  isNew?: boolean
  x?: number
  y?: number
  vx?: number
  vy?: number
  fx?: number
  fy?: number
}

interface GraphLink {
  source: string | GraphNode
  target: string | GraphNode
  type: string
  weight: number
  overviewAnchor?: boolean
}

interface GraphData {
  nodes: GraphNode[]
  links: GraphLink[]
}

interface NeuralImprint {
  imprint_id: string
  name?: string
  node_type?: string
  imprint_type?: string
  is_on?: boolean
  created_at?: string
  context_projection?: CorpusContextProjection
}

interface CorpusEdge {
  source_id: string
  target_id: string
  relation_type?: string
}

interface CorpusGraphViewProps {
  processorId?: string
  onNodeSelect?: (nodeId: string, node: GraphNode) => void
  className?: string
}

interface ToggleSwitchProps {
  checked: boolean
  onChange: (checked: boolean) => void
}

/**
 * Focus state the paint loop reads. Held in a ref rather than React state: hover
 * intensity animates every frame, and committing it to state would re-render the
 * whole widget ~30 times a second while nothing in the DOM actually changed.
 */
interface GraphFocusState {
  activeNodeId: string | null
  neighborIds: ReadonlySet<string> | null
  intensity: number
}

type LayoutMode = 'organic' | 'layered'

const TIMELAPSE_DURATION_MS = 9000
const HOVER_RISE_DURATION_MS = 130
const HOVER_FALL_DURATION_MS = 230
const CAMERA_FOCUS_DURATION_MS = 780
const ZOOM_STEP_DURATION_MS = 360
const VIEW_RESET_DURATION_MS = 720
const DRAG_RELEASE_DURATION_MS = 520
const ZOOM_STEP_RATIO = 1.16
const CHARGE_DISTANCE_MIN = 10
const MOTION_SETTLE_EPSILON = 0.01
const ISOLATED_OUT_OF_SCOPE_ALPHA = 0.09

/**
 * Container breakpoints, measured from the graph pane itself rather than the
 * viewport: this view is commonly docked into a ~480px split where a fixed
 * 264px legend and a 288px inspector cannot both fit side by side.
 */
const CHROME_ROOMY_MIN_WIDTH = 620
const CHROME_COMPACT_MIN_WIDTH = 430

type ChromeSize = 'roomy' | 'compact' | 'tight'

const resolveChromeSize = (width: number): ChromeSize => {
  if (width >= CHROME_ROOMY_MIN_WIDTH) return 'roomy'
  if (width >= CHROME_COMPACT_MIN_WIDTH) return 'compact'
  return 'tight'
}
const LAYERED_RADIAL_STRENGTH = 0.42
const RESIZE_REFIT_DEBOUNCE_MS = 220
const GRAPH_CHROME_TOP_PX = 84

const DEFAULT_RELATION_LAYOUT_RULE = { distanceScale: 1, strengthScale: 1 }
const RELATION_LAYOUT_RULES: Record<string, { distanceScale: number; strengthScale: number }> = {
  part_of: { distanceScale: 0.82, strengthScale: 1.08 },
  requires: { distanceScale: 0.94, strengthScale: 1.03 },
  supports: { distanceScale: 0.98, strengthScale: 0.98 },
  tagged_with: { distanceScale: 0.88, strengthScale: 0.96 },
  references: { distanceScale: 1.12, strengthScale: 0.86 },
  contradicts: { distanceScale: 1.16, strengthScale: 0.78 },
  related_to: { distanceScale: 1, strengthScale: 0.94 },
}

const NODE_LEGEND_ITEMS = [
  { type: 'module', label: 'Knowledge' },
  { type: 'memory', label: 'Memory' },
  { type: 'folder', label: 'Folder' },
  { type: 'tag', label: 'Tag' },
  { type: 'default', label: 'Node' },
] as const

const PROJECTION_LEGEND_ITEMS: Array<{
  projection: CorpusContextProjection
  label: string
  hint: string
}> = [
  { projection: 'content', label: 'Content', hint: 'Full text is in the model context' },
  { projection: 'index', label: 'Index only', hint: 'Title is listed, body is fetched on demand' },
  { projection: 'none', label: 'None', hint: 'Stored but not projected into context' },
]

// Near-opaque on purpose. At /70 two overlapping panels showed through each other
// and the canvas behind them, which is what made the readouts unreadable.
//
// Separation comes from the border rather than the shadow: now that the fill is
// opaque, a heavy drop shadow only added a dark halo over the canvas.
const GRAPH_CHROME_PANEL_CLASS =
  'rounded-2xl border border-ide-border/60 bg-ide-panel/95 shadow-[0_2px_10px_rgba(0,0,0,0.12)] backdrop-blur-xl'
const GRAPH_BUTTON_BASE_CLASS =
  'rounded-xl border p-1.5 text-ide-muted transition-colors duration-200 ease-out focus:outline-none focus:ring-1 focus:ring-ide-accent/35'
const GRAPH_BUTTON_IDLE_CLASS =
  'border-ide-border/50 bg-ide-bg/40 hover:border-ide-accent/40 hover:bg-ide-accent/10 hover:text-ide-text'
const GRAPH_BUTTON_ACTIVE_CLASS = 'border-ide-accent/35 bg-ide-accent/10 text-ide-accent'
const GRAPH_FIELD_CLASS =
  'rounded-xl border border-ide-border/40 bg-ide-bg/40 text-ide-text outline-none transition-colors focus:border-ide-accent/60 focus:bg-ide-bg/50'
const PANEL_SECTION_LABEL_CLASS =
  'text-[10px] font-semibold uppercase tracking-[0.16em] text-ide-muted'

type LocalGraphForce = ((alpha: number) => void) & { initialize?: (nodes: GraphNode[]) => void }

/**
 * The rendered theme lives on `<html>`, not in the store: the store value can lag,
 * and switching color style never touches it at all. Subscribing to the attribute
 * is what makes the graph repaint on a theme change.
 */
const THEME_ATTRIBUTES = ['data-theme', 'data-color-style', 'class', 'style']
const SERVER_THEME_SIGNATURE = 'dark|default'

const subscribeToThemeSignature = (onStoreChange: () => void): (() => void) => {
  if (typeof MutationObserver === 'undefined' || typeof document === 'undefined') return () => {}
  const observer = new MutationObserver(onStoreChange)
  observer.observe(document.documentElement, { attributes: true, attributeFilter: THEME_ATTRIBUTES })
  return () => observer.disconnect()
}

const clamp01 = (value: number): number => Math.min(1, Math.max(0, value))
const easeOutCubic = (value: number): number => 1 - Math.pow(1 - clamp01(value), 3)

const approachValue = (current: number, target: number, deltaMs: number, durationMs: number): number => {
  const safeDuration = Math.max(1, durationMs)
  const amount = 1 - Math.exp(-Math.max(0, deltaMs) / safeDuration)
  return current + (target - current) * amount
}

const traceRoundedRectPath = (
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  width: number,
  height: number,
  radius: number
) => {
  const r = Math.min(radius, width / 2, height / 2)
  ctx.moveTo(x + r, y)
  ctx.lineTo(x + width - r, y)
  ctx.quadraticCurveTo(x + width, y, x + width, y + r)
  ctx.lineTo(x + width, y + height - r)
  ctx.quadraticCurveTo(x + width, y + height, x + width - r, y + height)
  ctx.lineTo(x + r, y + height)
  ctx.quadraticCurveTo(x, y + height, x, y + height - r)
  ctx.lineTo(x, y + r)
  ctx.quadraticCurveTo(x, y, x + r, y)
  ctx.closePath()
}

const TAU = Math.PI * 2
const NONE_OUTLINE_DASH = [0.39, 0.29]
const SOLID_OUTLINE_DASH: number[] = []
const REFERENCE_EDGE_DASH = [4, 4]

const traceUnitCircle = (ctx: CanvasRenderingContext2D) => {
  ctx.beginPath()
  ctx.arc(0, 0, 1, 0, TAU)
}

interface NodeBodyPaint {
  fill: string
  stroke: string
  lineWidth: number
  dashed: boolean
  glyph: { style: string; lineWidth: number } | null
}

/**
 * Draws one node under a single transform, so fill, rim and interior mark cost one
 * `save`/`restore` pair rather than one per element. Line widths are divided by the
 * scale because the transform would otherwise multiply them.
 */
const paintNodeBody = (
  ctx: CanvasRenderingContext2D,
  shapeKey: CorpusNodeShapeKey,
  x: number,
  y: number,
  scale: number,
  paint: NodeBodyPaint
) => {
  const shape = getNodeShapePath(shapeKey)

  ctx.save()
  ctx.translate(x, y)
  ctx.scale(scale, scale)
  ctx.lineJoin = 'round'
  ctx.lineCap = 'round'

  ctx.fillStyle = paint.fill
  if (shape) ctx.fill(shape)
  else {
    traceUnitCircle(ctx)
    ctx.fill()
  }

  ctx.strokeStyle = paint.stroke
  ctx.lineWidth = paint.lineWidth / scale
  if (paint.dashed) ctx.setLineDash(NONE_OUTLINE_DASH)
  if (shape) ctx.stroke(shape)
  else {
    traceUnitCircle(ctx)
    ctx.stroke()
  }

  if (paint.glyph) {
    if (paint.dashed) ctx.setLineDash(SOLID_OUTLINE_DASH)
    const glyph = getNodeGlyphPath(shapeKey)
    if (glyph) {
      if (CORPUS_NODE_GLYPH_FILLED[shapeKey]) {
        ctx.fillStyle = paint.glyph.style
        ctx.fill(glyph)
      } else {
        ctx.strokeStyle = paint.glyph.style
        ctx.lineWidth = paint.glyph.lineWidth / scale
        ctx.stroke(glyph)
      }
    }
  }

  ctx.restore()
}

/** Outline-only pass, used for the activation halo and the timelapse "new" ring. */
const strokeNodeOutline = (
  ctx: CanvasRenderingContext2D,
  shapeKey: CorpusNodeShapeKey,
  x: number,
  y: number,
  scale: number,
  strokeStyle: string,
  lineWidth: number
) => {
  const shape = getNodeShapePath(shapeKey)

  ctx.save()
  ctx.translate(x, y)
  ctx.scale(scale, scale)
  ctx.lineJoin = 'round'
  ctx.strokeStyle = strokeStyle
  ctx.lineWidth = lineWidth / scale
  if (shape) ctx.stroke(shape)
  else {
    traceUnitCircle(ctx)
    ctx.stroke()
  }
  ctx.restore()
}

const fillNodeHitArea = (
  ctx: CanvasRenderingContext2D,
  shapeKey: CorpusNodeShapeKey,
  x: number,
  y: number,
  scale: number
) => {
  const shape = getNodeShapePath(shapeKey)
  ctx.save()
  ctx.translate(x, y)
  ctx.scale(scale, scale)
  if (shape) ctx.fill(shape)
  else {
    traceUnitCircle(ctx)
    ctx.fill()
  }
  ctx.restore()
}

const replaceNodeCanvasObjectMode = () => 'replace' as const
const getNodeGraphValue = (node: GraphNode): number => node.val || 1

const getRelationLayoutRule = (relationType?: string) =>
  (relationType ? RELATION_LAYOUT_RULES[relationType] : undefined) || DEFAULT_RELATION_LAYOUT_RULE

const getNodeMass = (node: GraphNode): number => {
  const degreeMass = Math.min(1.55, Math.log2(node.connectionCount + 1) * 0.32)
  const typeMass = node.nodeType === 'folder' ? 0.3 : node.nodeType === 'module' ? 0.16 : 0
  return 1 + degreeMass + typeMass
}

const getNodeCollisionRadius = (node: GraphNode, visualRadius: number): number => {
  const extent = CORPUS_NODE_SHAPE_EXTENTS[resolveNodeShapeKey(node.nodeType)]
  return Math.max(extent.x, extent.y) * visualRadius + 2.4
}

const createMotionStabilizerForce = (
  getCollisionRadius: (node: GraphNode) => number,
  speedScale: number
) => {
  let nodes: GraphNode[] = []
  const speedLimits = new Map<string, number>()

  const force = ((alpha: number) => {
    const thermalBoost = Math.min(1.35, alpha * 2.2)

    for (const node of nodes) {
      if (typeof node.vx !== 'number' || typeof node.vy !== 'number') continue

      const speed = Math.hypot(node.vx, node.vy)
      if (speed < MOTION_SETTLE_EPSILON) {
        node.vx = 0
        node.vy = 0
        continue
      }

      const baseLimit = speedLimits.get(node.id) ?? 2.8
      const limit = baseLimit * speedScale + thermalBoost
      if (speed > limit) {
        const ratio = limit / speed
        node.vx *= ratio
        node.vy *= ratio
      }
    }
  }) as LocalGraphForce

  force.initialize = (assignedNodes: GraphNode[]) => {
    nodes = assignedNodes
    speedLimits.clear()
    for (const node of assignedNodes) {
      const radiusLimit = Math.min(1.25, getCollisionRadius(node) * 0.045)
      const degreeLimit = Math.min(0.75, Math.log2(node.connectionCount + 1) * 0.12)
      speedLimits.set(node.id, 2.35 + radiusLimit + degreeLimit)
    }
  }

  return force
}

const dampNodeMotion = (node: GraphNode, factor: number): void => {
  if (typeof node.vx === 'number') node.vx *= factor
  if (typeof node.vy === 'number') node.vy *= factor
}

const getNodeType = (imprint: NeuralImprint): GraphNode['nodeType'] => {
  if (imprint.imprint_type === 'memory') return 'memory'
  if (imprint.node_type === 'tag' || imprint.name?.startsWith('#')) return 'tag'
  if (imprint.node_type === 'folder') return 'folder'
  if (imprint.imprint_type === 'module') return 'module'
  return 'default'
}

const resolveContextProjection = (imprint: NeuralImprint): CorpusContextProjection =>
  normalizeCorpusContextProjection(imprint.context_projection, imprint.is_on)

const getProjectionLabel = (projection: CorpusContextProjection): string => {
  return PROJECTION_LEGEND_ITEMS.find((item) => item.projection === projection)?.label ?? projection
}

const getNodeTypeLabel = (nodeType: string): string => {
  if (nodeType === 'memory') return 'Memory'
  if (nodeType === 'tag') return 'Tag'
  if (nodeType === 'folder') return 'Folder'
  if (nodeType === 'module') return 'Knowledge'
  return 'Node'
}

const endpointId = (value: string | GraphNode): string => {
  if (typeof value === 'string') return value
  return value.id
}

const formatCreatedAt = (value?: string): string => {
  if (!value) return 'Unknown'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return 'Unknown'
  return date.toLocaleString()
}

function CorpusGraphView({ processorId, onNodeSelect, className }: CorpusGraphViewProps) {
  const graphRef = useRef<ForceGraphMethods<GraphNode, GraphLink> | undefined>(undefined)
  const containerRef = useRef<HTMLDivElement>(null)
  const hasAutoFittedRef = useRef(false)
  const hasSettledFitRef = useRef(false)
  const timelapseRAFRef = useRef<number | null>(null)
  const timelapseProgressRef = useRef(100)
  const hoverTransitionRAFRef = useRef<number | null>(null)
  const previousVisibleNodeCountRef = useRef(0)
  const interactionIntensityRef = useRef<Map<string, number>>(new Map())
  const dragReleaseTimersRef = useRef<Map<string, number>>(new Map())
  const autoFitTimersRef = useRef<number[]>([])
  const focusRef = useRef<GraphFocusState>({ activeNodeId: null, neighborIds: null, intensity: 0 })
  const degreeRankRef = useRef<Map<string, number>>(new Map())
  const nodeCountRef = useRef(0)
  const labelBoxesRef = useRef<CorpusGraphLabelBox[]>([])
  const hoverLabelRef = useRef<HTMLDivElement>(null)
  const pointerRef = useRef({ x: 8, y: 56 })
  const clientPointerRef = useRef({ x: 0, y: 0 })
  const focusEdgeScaleRef = useRef(1)
  const [focusAnimating, setFocusAnimating] = useState(false)

  const theme = useStore((state) => ((state as any).theme || 'dark') as string)
  const {
    neuralImprints,
    corpusEdges,
    isLoading,
    fetchNeuralImprints,
    fetchCorpusEdges,
  } = useNeuralStore((state: any) => {
    const scoped = selectNeuralProcessorState(state, processorId)
    return {
      neuralImprints: scoped.neuralImprints,
      corpusEdges: scoped.corpusEdges,
      isLoading: scoped.isLoading,
      fetchNeuralImprints: state.fetchNeuralImprints,
      fetchCorpusEdges: state.fetchCorpusEdges,
    }
  }) as any

  const themeSignature = useSyncExternalStore(
    subscribeToThemeSignature,
    getThemeSignature,
    () => SERVER_THEME_SIGNATURE
  )
  const palette = useMemo<CorpusGraphPalette>(
    () => buildCorpusGraphPalette(),
    // `theme` participates so a store-driven switch also rebuilds, even in the
    // window before the attribute lands on the document.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [theme, themeSignature]
  )
  const paintKit = useMemo<CorpusGraphPaintKit>(() => buildCorpusGraphPaintKit(palette), [palette])

  const clearAutoFitTimers = useCallback(() => {
    for (const timer of autoFitTimersRef.current) {
      window.clearTimeout(timer)
    }
    autoFitTimersRef.current = []
  }, [])

  const graphSurfaceStyle = useMemo(() => ({
    backgroundColor: palette.canvas,
    '--corpus-graph-chrome-top': `${GRAPH_CHROME_TOP_PX}px`,
  }), [palette.canvas])
  const [dimensions, setDimensions] = useState({ width: 1, height: 1 })

  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [hoveredNodeId, setHoveredNodeId] = useState<string | null>(null)
  const [searchQuery, setSearchQuery] = useState('')
  const [isPaused, setIsPaused] = useState(false)
  const [isolatedProjection, setIsolatedProjection] = useState<CorpusContextProjection | null>(null)
  const [legendOverride, setLegendOverride] = useState(false)
  const [selectionExpanded, setSelectionExpanded] = useState(false)

  const [showTags, setShowTags] = useState(true)
  const [showOrphans, setShowOrphans] = useState(true)
  const [showInactive, setShowInactive] = useState(true)

  const [showArrows, setShowArrows] = useState(false)
  const [showLabels, setShowLabels] = useState(false)
  const [showSignals, setShowSignals] = useState(false)
  const [nodeSize, setNodeSize] = useState(4.2)
  const [linkWidth, setLinkWidth] = useState(0.62)

  const [layoutMode, setLayoutMode] = useState<LayoutMode | null>(null)

  const [centerForce, setCenterForce] = useState(0.13)
  const [chargeForce, setChargeForce] = useState(-42)
  const [linkForceStrength, setLinkForceStrength] = useState(0.24)
  const [linkDistance, setLinkDistance] = useState(72)
  const [collisionForce, setCollisionForce] = useState(0.76)

  const [showSettingsPanel, setShowSettingsPanel] = useState(false)
  const [showFilters, setShowFilters] = useState(true)
  const [showDisplay, setShowDisplay] = useState(false)
  const [showPhysics, setShowPhysics] = useState(false)

  const [isTimelapse, setIsTimelapse] = useState(false)
  const [timelapseProgress, setTimelapseProgress] = useState(100)
  const [timelapseSpeed, setTimelapseSpeed] = useState(1)

  useEffect(() => {
    if (!processorId) return
    fetchNeuralImprints(processorId)
    fetchCorpusEdges(processorId)
  }, [processorId, fetchNeuralImprints, fetchCorpusEdges])

  useEffect(() => {
    hasAutoFittedRef.current = false
    hasSettledFitRef.current = false
    interactionIntensityRef.current.clear()
    focusRef.current = { activeNodeId: null, neighborIds: null, intensity: 0 }
    previousVisibleNodeCountRef.current = 0
    setLayoutMode(null)
    setIsolatedProjection(null)
    clearAutoFitTimers()
    for (const timer of dragReleaseTimersRef.current.values()) {
      window.clearTimeout(timer)
    }
    dragReleaseTimersRef.current.clear()
  }, [clearAutoFitTimers, processorId])

  useEffect(() => () => {
    if (hoverTransitionRAFRef.current != null) {
      cancelAnimationFrame(hoverTransitionRAFRef.current)
      hoverTransitionRAFRef.current = null
    }

    for (const timer of dragReleaseTimersRef.current.values()) {
      window.clearTimeout(timer)
    }
    dragReleaseTimersRef.current.clear()
    clearAutoFitTimers()
  }, [clearAutoFitTimers])

  useEffect(() => {
    const element = containerRef.current
    if (!element) return

    const update = () => {
      setDimensions({
        width: Math.max(element.clientWidth, 1),
        height: Math.max(element.clientHeight, 1),
      })
    }

    update()

    if (typeof ResizeObserver !== 'undefined') {
      const observer = new ResizeObserver(update)
      observer.observe(element)
      return () => observer.disconnect()
    }

    window.addEventListener('resize', update)
    return () => window.removeEventListener('resize', update)
  }, [])

  const sortedImprints = useMemo<NeuralImprint[]>(() => {
    return [...(neuralImprints as NeuralImprint[])].sort((a, b) => {
      const aTs = new Date(a.created_at || 0).getTime()
      const bTs = new Date(b.created_at || 0).getTime()
      return aTs - bTs
    })
  }, [neuralImprints])

  const timelapseVisibleCount = useMemo(() => {
    if (!isTimelapse) return sortedImprints.length
    if (sortedImprints.length === 0) return 0
    return Math.max(1, Math.ceil((timelapseProgress / 100) * sortedImprints.length))
  }, [isTimelapse, timelapseProgress, sortedImprints.length])

  const graphData = useMemo<GraphData>(() => {
    const edgeList = (corpusEdges as CorpusEdge[]).filter((edge) => edge.source_id && edge.target_id)
    const connectedIds = new Set<string>()
    const connectionCountMap = new Map<string, number>()

    for (const edge of edgeList) {
      connectedIds.add(edge.source_id)
      connectedIds.add(edge.target_id)
      connectionCountMap.set(edge.source_id, (connectionCountMap.get(edge.source_id) || 0) + 1)
      connectionCountMap.set(edge.target_id, (connectionCountMap.get(edge.target_id) || 0) + 1)
    }

    const candidateEntries = sortedImprints
      .slice(0, timelapseVisibleCount)
      .map((imprint, index) => ({ imprint, appearedAt: index + 1 }))

    const filteredNodes: GraphNode[] = candidateEntries
      .filter(({ imprint }) => {
        if (!showTags && getNodeType(imprint) === 'tag') return false
        if (!showOrphans && !connectedIds.has(imprint.imprint_id)) return false
        if (!showInactive && resolveContextProjection(imprint) !== 'content') return false

        if (searchQuery.trim()) {
          const query = searchQuery.toLowerCase()
          return (imprint.name || '').toLowerCase().includes(query)
        }

        return true
      })
      .map(({ imprint, appearedAt }) => {
        const connectionCount = connectionCountMap.get(imprint.imprint_id) || 0
        const contextProjection = resolveContextProjection(imprint)
        const nodeType = getNodeType(imprint)
        const nodeId = imprint.imprint_id

        return {
          id: nodeId,
          name: imprint.name || 'Untitled',
          nodeType,
          imprintType: imprint.imprint_type,
          isOn: contextProjection === 'content',
          contextProjection,
          val: 1 + Math.min(3, Math.log2(connectionCount + 1)),
          connectionCount,
          createdAt: imprint.created_at,
          isNew: isTimelapse && timelapseVisibleCount - appearedAt <= 2,
        }
      })

    const nodeIds = new Set(filteredNodes.map((node) => node.id))

    const links: GraphLink[] = edgeList
      .filter((edge) => nodeIds.has(edge.source_id) && nodeIds.has(edge.target_id))
      .map((edge) => ({
        source: edge.source_id,
        target: edge.target_id,
        type: edge.relation_type || 'related_to',
        weight: 1,
      }))

    const backbone = buildCorpusGraphBackbone(links.map((link) => ({
      source: endpointId(link.source), target: endpointId(link.target), type: link.type,
    })))
    for (const [index, link] of links.entries()) link.overviewAnchor = backbone.has(index)

    return { nodes: filteredNodes, links }
  }, [
    corpusEdges,
    isTimelapse,
    searchQuery,
    showInactive,
    showOrphans,
    showTags,
    sortedImprints,
    timelapseVisibleCount,
  ])

  const layoutLinkInputs = useMemo(
    () => graphData.links.map((link) => ({
      source: endpointId(link.source),
      target: endpointId(link.target),
      type: link.type,
    })),
    [graphData.links]
  )

  const hierarchySignal = useMemo(
    () => analyzeCorpusGraphHierarchy(layoutLinkInputs),
    [layoutLinkInputs]
  )

  // Layered is the better default for containment-shaped corpora, but an explicit
  // toggle always wins so the operator can fall back to a free layout.
  const effectiveLayoutMode: LayoutMode =
    layoutMode ?? (hierarchySignal.isHierarchyDominant ? 'layered' : 'organic')

  const layeredModel = useMemo<LayeredLayoutModel | null>(() => {
    if (effectiveLayoutMode !== 'layered') return null
    if (graphData.nodes.length === 0) return null

    return buildLayeredLayoutModel({
      nodeIds: graphData.nodes.map((node) => node.id),
      links: layoutLinkInputs,
      nodeSpacing: Math.max(12, nodeSize * 3.4),
    })
  }, [effectiveLayoutMode, graphData.nodes, layoutLinkInputs, nodeSize])

  const layoutMetrics = useMemo(() => {
    const nodeCount = graphData.nodes.length
    const linkCount = graphData.links.length
    const averageDegree = nodeCount > 0 ? (linkCount * 2) / nodeCount : 0
    const nodeLoad = clamp01((nodeCount - 70) / 280)
    const densityLoad = clamp01((averageDegree - 2.4) / 4.6)
    const stress = clamp01(nodeLoad * 0.64 + densityLoad * 0.36)

    return { nodeCount, linkCount, averageDegree, stress }
  }, [graphData.links.length, graphData.nodes.length])

  const simulationProfile = useMemo(() => {
    const stress = layoutMetrics.stress
    const relief = resolveCorpusGraphSimulationRelief(layoutMetrics.nodeCount)

    if (isTimelapse) {
      return {
        velocityDecay: 0.54 + stress * 0.04 + relief.pressure * 0.04,
        alphaDecay: 0.06 + stress * 0.012 + relief.pressure * 0.01,
        cooldownTicks: Math.max(58, Math.round((122 - stress * 34) * relief.cooldownScale)),
        warmupTicks: Math.max(4, Math.round((10 - stress * 3) * relief.warmupScale)),
        centerScale: 0.72 + stress * 0.08,
        chargeScale: 0.7 - stress * 0.05 - relief.pressure * 0.08,
        linkStrengthScale: 1.04 - stress * 0.12,
        linkDistanceScale: 0.92 - stress * 0.04,
        collisionScale: 1.02 + stress * 0.06,
        chargeDistanceScale: 4.2 - stress * 1.1 - relief.chargeDistancePenalty,
        chargeTheta: 0.92 + stress * 0.04 + relief.pressure * 0.02,
        linkIterations: 1,
        collisionIterations: 1,
        motionLimitScale: 0.96 - stress * 0.12 - relief.pressure * 0.06,
      }
    }

    return {
      velocityDecay: 0.5 + stress * 0.08 + relief.pressure * 0.06,
      alphaDecay: 0.036 + stress * 0.018 + relief.pressure * 0.012,
      cooldownTicks: Math.max(82, Math.round((220 - stress * 82) * relief.cooldownScale)),
      warmupTicks: Math.max(8, Math.round((34 - stress * 14) * relief.warmupScale)),
      centerScale: 0.78 + stress * 0.12,
      chargeScale: 0.78 - stress * 0.08 - relief.pressure * 0.1,
      linkStrengthScale: 0.8 - stress * 0.1,
      linkDistanceScale: 1.08 - stress * 0.16,
      collisionScale: 0.88 + stress * 0.08,
      chargeDistanceScale: 4.6 - stress * 1.4 - relief.chargeDistancePenalty,
      chargeTheta: 0.91 + stress * 0.05 + relief.pressure * 0.025,
      linkIterations: 1,
      collisionIterations: 1,
      motionLimitScale: 1 - stress * 0.16 - relief.pressure * 0.08,
    }
  }, [isTimelapse, layoutMetrics.nodeCount, layoutMetrics.stress])

  const nodeMap = useMemo(() => {
    const map = new Map<string, GraphNode>()
    for (const node of graphData.nodes) map.set(node.id, node)
    return map
  }, [graphData.nodes])

  const adjacencyMap = useMemo(() => {
    const adjacency = new Map<string, Set<string>>()
    for (const node of graphData.nodes) {
      adjacency.set(node.id, new Set())
    }

    for (const link of graphData.links) {
      const source = endpointId(link.source)
      const target = endpointId(link.target)
      if (!adjacency.has(source)) adjacency.set(source, new Set())
      if (!adjacency.has(target)) adjacency.set(target, new Set())
      adjacency.get(source)?.add(target)
      adjacency.get(target)?.add(source)
    }

    return adjacency
  }, [graphData.links, graphData.nodes])

  const labelPolicy = useMemo<CorpusGraphLabelPolicy>(
    () => resolveCorpusGraphLabelPolicy(graphData.nodes.length),
    [graphData.nodes.length]
  )

  // Degree rank decides which nodes may keep a resting label. Computed once per
  // graph change so the paint loop only does a map lookup.
  useEffect(() => {
    const ranked = [...graphData.nodes].sort((a, b) => b.connectionCount - a.connectionCount)
    const rankById = new Map<string, number>()
    ranked.forEach((node, index) => rankById.set(node.id, index))
    degreeRankRef.current = rankById
    nodeCountRef.current = graphData.nodes.length
  }, [graphData.nodes])

  const linkTypeCounts = useMemo(() => {
    const counts = new Map<string, number>()
    for (const link of graphData.links) {
      const type = link.type || 'related_to'
      counts.set(type, (counts.get(type) || 0) + 1)
    }
    return counts
  }, [graphData.links])

  const nodeTypeCounts = useMemo(() => {
    const counts = new Map<string, number>()
    for (const node of graphData.nodes) {
      counts.set(node.nodeType, (counts.get(node.nodeType) || 0) + 1)
    }
    return counts
  }, [graphData.nodes])

  const projectionCounts = useMemo(() => {
    const counts: Record<CorpusContextProjection, number> = { content: 0, index: 0, none: 0 }
    for (const node of graphData.nodes) {
      counts[node.contextProjection] += 1
    }
    return counts
  }, [graphData.nodes])

  const activeNodeId = hoveredNodeId || selectedNodeId

  const activeNeighborIds = useMemo(() => {
    if (!activeNodeId) return null
    return adjacencyMap.get(activeNodeId) || new Set<string>()
  }, [activeNodeId, adjacencyMap])

  useEffect(() => {
    // Only latch a new focus here. Clearing is left to the easing loop so the
    // neighborhood stays highlighted while the halo fades instead of snapping off.
    if (activeNodeId) {
      focusRef.current.activeNodeId = activeNodeId
      focusRef.current.neighborIds = activeNeighborIds
      // Reduce accumulated ink for hubs, without dropping any relations.
      focusEdgeScaleRef.current = Math.min(1, Math.sqrt(40 / Math.max(1, activeNeighborIds?.size ?? 0)))
    }
  }, [activeNeighborIds, activeNodeId])

  const selectedNode = selectedNodeId ? nodeMap.get(selectedNodeId) || null : null
  const hoveredNode = hoveredNodeId ? nodeMap.get(hoveredNodeId) || null : null
  const inspectorNode = selectedNode

  const inspectorRelatedNodes = useMemo(() => {
    if (!inspectorNode || !selectionExpanded) return []
    const neighbors = adjacencyMap.get(inspectorNode.id)
    if (!neighbors || neighbors.size === 0) return []

    return Array.from(neighbors)
      .map((id) => nodeMap.get(id))
      .filter((node): node is GraphNode => Boolean(node))
      .sort((a, b) => b.connectionCount - a.connectionCount)
      .slice(0, 10)
  }, [adjacencyMap, inspectorNode, nodeMap, selectionExpanded])

  useEffect(() => {
    if (selectedNodeId && !nodeMap.has(selectedNodeId)) {
      setSelectedNodeId(null)
    }
    if (hoveredNodeId && !nodeMap.has(hoveredNodeId)) {
      setHoveredNodeId(null)
    }
  }, [hoveredNodeId, nodeMap, selectedNodeId])

  /**
   * Ref-based easing, with autoPauseRedraw disabled only during this finite
   * transition. A settled selection does not require perpetual canvas painting.
   */
  useEffect(() => {
    if (hoverTransitionRAFRef.current != null) {
      cancelAnimationFrame(hoverTransitionRAFRef.current)
      hoverTransitionRAFRef.current = null
    }

    const targets = new Map<string, number>()
    if (selectedNodeId) targets.set(selectedNodeId, 0.92)
    if (hoveredNodeId) targets.set(hoveredNodeId, hoveredNodeId === selectedNodeId ? 1 : 0.76)

    const releaseFocus = () => {
      focusRef.current.intensity = 0
      focusRef.current.activeNodeId = null
      focusRef.current.neighborIds = null
    }

    if (targets.size === 0 && interactionIntensityRef.current.size === 0) {
      releaseFocus()
      setFocusAnimating(false)
      return
    }

    setFocusAnimating(true)
    let lastTick = typeof performance !== 'undefined' ? performance.now() : Date.now()

    const tick = (time: number) => {
      const deltaMs = Math.min(48, time - lastTick)
      lastTick = time
      const ids = new Set([...interactionIntensityRef.current.keys(), ...targets.keys()])
      let shouldContinue = false
      let strongest = 0

      for (const id of ids) {
        const current = interactionIntensityRef.current.get(id) || 0
        const target = targets.get(id) || 0
        const duration = target > current ? HOVER_RISE_DURATION_MS : HOVER_FALL_DURATION_MS
        const next = approachValue(current, target, deltaMs, duration)

        if (target === 0 && next < 0.012) {
          interactionIntensityRef.current.delete(id)
        } else {
          interactionIntensityRef.current.set(id, next)
          if (next > strongest) strongest = next
        }

        if (Math.abs(next - target) > 0.012) shouldContinue = true
      }

      focusRef.current.intensity = easeOutCubic(strongest)
      if (targets.size === 0 && strongest < 0.02) releaseFocus()

      if (shouldContinue) {
        hoverTransitionRAFRef.current = requestAnimationFrame(tick)
      } else {
        hoverTransitionRAFRef.current = null
        // Leave one canvas frame after the final ref write before auto-pausing.
        hoverTransitionRAFRef.current = requestAnimationFrame(() => {
          setFocusAnimating(false)
          hoverTransitionRAFRef.current = null
        })
      }
    }

    hoverTransitionRAFRef.current = requestAnimationFrame(tick)

    return () => {
      if (hoverTransitionRAFRef.current != null) {
        cancelAnimationFrame(hoverTransitionRAFRef.current)
        hoverTransitionRAFRef.current = null
      }
    }
  }, [hoveredNodeId, selectedNodeId])

  const searchMatches = useMemo(() => {
    const query = searchQuery.trim().toLowerCase()
    if (!query) return []
    return graphData.nodes.filter((node) => node.name.toLowerCase().includes(query))
  }, [graphData.nodes, searchQuery])

  const getNodeRadius = useCallback((node: GraphNode): number => {
    const structuralBoost = Math.min(4.5, Math.log2(node.connectionCount + 1) * 1.6)
    const typeBoost = node.nodeType === 'folder' ? 1.5 : node.nodeType === 'tag' ? 0.6 : 0
    const valueBoost = Math.max(0, (node.val - 1) * 0.85)
    return Math.max(2.4, nodeSize + structuralBoost + typeBoost + valueBoost)
  }, [nodeSize])

  const getLayoutCollisionRadius = useCallback((node: GraphNode): number => {
    return getNodeCollisionRadius(node, getNodeRadius(node))
  }, [getNodeRadius])

  const getLayoutNodeCharge = useCallback((node: GraphNode): number => {
    return chargeForce * simulationProfile.chargeScale * getNodeMass(node)
  }, [chargeForce, simulationProfile.chargeScale])

  const getLayoutLinkDistance = useCallback((link: GraphLink): number => {
    const sourceNode = nodeMap.get(endpointId(link.source))
    const targetNode = nodeMap.get(endpointId(link.target))
    const relationRule = getRelationLayoutRule(link.type)
    const sourceRadius = sourceNode ? getLayoutCollisionRadius(sourceNode) : nodeSize + 3
    const targetRadius = targetNode ? getLayoutCollisionRadius(targetNode) : nodeSize + 3
    const sourceDegree = sourceNode?.connectionCount ?? 0
    const targetDegree = targetNode?.connectionCount ?? 0
    const hubRelief = Math.min(28, Math.log2(Math.max(sourceDegree, targetDegree) + 1) * 5.2)

    return Math.max(42,
      linkDistance * simulationProfile.linkDistanceScale * relationRule.distanceScale
      + (sourceRadius + targetRadius) * 0.72
      + hubRelief
    )
  }, [getLayoutCollisionRadius, linkDistance, nodeMap, nodeSize, simulationProfile.linkDistanceScale])

  const getLayoutLinkStrength = useCallback((link: GraphLink): number => {
    const sourceNode = nodeMap.get(endpointId(link.source))
    const targetNode = nodeMap.get(endpointId(link.target))
    const relationRule = getRelationLayoutRule(link.type)
    const endpointDegree = Math.max(1, Math.min(
      sourceNode?.connectionCount || 1,
      targetNode?.connectionCount || 1
    ))
    const hubDamping = 1 / Math.sqrt(endpointDegree)

    return Math.min(0.46, Math.max(0.035,
      linkForceStrength * simulationProfile.linkStrengthScale * relationRule.strengthScale * hubDamping
    ))
  }, [linkForceStrength, nodeMap, simulationProfile.linkStrengthScale])

  const seedNodePosition = useCallback((node: GraphNode) => {
    const angle = stableUnitFromId(node.id) * Math.PI * 2

    // In layered mode a node's band is already known, so seed it on its own ring:
    // starting every node at the core would force the radial force to unwind a
    // hairball it never needed to form.
    if (layeredModel) {
      const radius = getLayeredTargetRadius(layeredModel, node.id)
      node.x = Math.cos(angle) * radius
      node.y = Math.sin(angle) * radius
      node.vx = 0
      node.vy = 0
      return
    }

    const neighbors = adjacencyMap.get(node.id)
    const offset = getLayoutCollisionRadius(node) + 18

    if (neighbors && neighbors.size > 0) {
      let xTotal = 0
      let yTotal = 0
      let positionedNeighborCount = 0

      for (const neighborId of neighbors) {
        const neighbor = nodeMap.get(neighborId)
        if (!neighbor || !Number.isFinite(neighbor.x) || !Number.isFinite(neighbor.y)) continue
        xTotal += neighbor.x as number
        yTotal += neighbor.y as number
        positionedNeighborCount += 1
      }

      if (positionedNeighborCount > 0) {
        node.x = xTotal / positionedNeighborCount + Math.cos(angle) * offset
        node.y = yTotal / positionedNeighborCount + Math.sin(angle) * offset
        node.vx = 0
        node.vy = 0
        return
      }
    }

    const orbit = 22 + stableUnitFromId(`${node.id}:orbit`) * 36
    node.x = Math.cos(angle) * orbit
    node.y = Math.sin(angle) * orbit
    node.vx = 0
    node.vy = 0
  }, [adjacencyMap, getLayoutCollisionRadius, layeredModel, nodeMap])

  const focusNode = useCallback((node: GraphNode, zoomLevel: number = 1.9) => {
    if (!graphRef.current) return

    if (Number.isFinite(node.x) && Number.isFinite(node.y)) {
      graphRef.current.centerAt(node.x as number, node.y as number, CAMERA_FOCUS_DURATION_MS)
      graphRef.current.zoom(zoomLevel, CAMERA_FOCUS_DURATION_MS)
    } else {
      graphRef.current.d3ReheatSimulation()
    }
  }, [])

  const handleNodeClick = useCallback((node: GraphNode) => {
    setSelectedNodeId(node.id)
    setSelectionExpanded(false)
    setHoveredNodeId(null)
    containerRef.current?.focus({ preventScroll: true })
    if (onNodeSelect) onNodeSelect(node.id, node)
  }, [onNodeSelect])

  const handleNodeHover = useCallback((node: GraphNode | null) => {
    const nextNodeId = node?.id || null
    setHoveredNodeId((previousNodeId) => (previousNodeId === nextNodeId ? previousNodeId : nextNodeId))
    if (containerRef.current) {
      containerRef.current.style.cursor = node ? 'pointer' : 'default'
    }
  }, [])

  const dampNeighborMotion = useCallback((nodeId: string, factor: number) => {
    const neighborIds = adjacencyMap.get(nodeId)
    if (!neighborIds) return

    for (const neighborId of neighborIds) {
      const neighbor = nodeMap.get(neighborId)
      if (neighbor) dampNodeMotion(neighbor, factor)
    }
  }, [adjacencyMap, nodeMap])

  const handleNodeDrag = useCallback((node: GraphNode) => {
    dampNodeMotion(node, 0)
    dampNeighborMotion(node.id, 0.34)
  }, [dampNeighborMotion])

  const handleNodeDragEnd = useCallback((node: GraphNode) => {
    const existingTimer = dragReleaseTimersRef.current.get(node.id)
    if (existingTimer != null) window.clearTimeout(existingTimer)

    dampNodeMotion(node, 0)
    dampNeighborMotion(node.id, 0.18)

    if (Number.isFinite(node.x)) node.fx = node.x
    if (Number.isFinite(node.y)) node.fy = node.y

    const timer = window.setTimeout(() => {
      node.fx = undefined
      node.fy = undefined
      dampNodeMotion(node, 0.15)
      dragReleaseTimersRef.current.delete(node.id)
    }, DRAG_RELEASE_DURATION_MS)

    dragReleaseTimersRef.current.set(node.id, timer)
  }, [dampNeighborMotion])

  const focusNodeById = useCallback((nodeId: string) => {
    const node = nodeMap.get(nodeId)
    if (!node) return
    handleNodeClick(node)
    focusNode(node)
  }, [focusNode, handleNodeClick, nodeMap])

  const focusFirstSearchMatch = useCallback(() => {
    if (!searchMatches.length) return
    focusNodeById(searchMatches[0].id)
  }, [focusNodeById, searchMatches])

  const handleZoomIn = useCallback(() => {
    if (!graphRef.current) return
    const current = graphRef.current.zoom() ?? 1
    graphRef.current.zoom(current * ZOOM_STEP_RATIO, ZOOM_STEP_DURATION_MS)
  }, [])

  const handleZoomOut = useCallback(() => {
    if (!graphRef.current) return
    const current = graphRef.current.zoom() ?? 1
    graphRef.current.zoom(current / ZOOM_STEP_RATIO, ZOOM_STEP_DURATION_MS)
  }, [])

  const handleResetView = useCallback(() => {
    if (!graphRef.current) return
    hasSettledFitRef.current = true
    graphRef.current.zoomToFit(VIEW_RESET_DURATION_MS, AUTO_FIT_PADDING_PX)
    setHoveredNodeId(null)
    setSelectedNodeId(null)
    if (isPaused) {
      graphRef.current.resumeAnimation()
      setIsPaused(false)
    }
  }, [isPaused])

  // Pause physics, not the entire library RAF: pointer detection and selection
  // redraw must remain live even when the simulation is stopped.
  const toggleSimulation = useCallback(() => {
    setIsPaused((prev) => !prev)
  }, [])

  const reheatSimulation = useCallback(() => {
    graphRef.current?.d3ReheatSimulation()
  }, [])

  const toggleLayoutMode = useCallback(() => {
    setLayoutMode(effectiveLayoutMode === 'layered' ? 'organic' : 'layered')
    hasAutoFittedRef.current = false
    hasSettledFitRef.current = false
  }, [effectiveLayoutMode])

  const toggleProjectionIsolation = useCallback((projection: CorpusContextProjection) => {
    setIsolatedProjection((current) => (current === projection ? null : projection))
  }, [])

  const startTimelapse = useCallback(() => {
    previousVisibleNodeCountRef.current = 0
    setTimelapseProgress(0)
    setIsTimelapse(true)
  }, [])

  const stopTimelapse = useCallback(() => {
    previousVisibleNodeCountRef.current = 0
    setIsTimelapse(false)
    setTimelapseProgress(100)
  }, [])

  useEffect(() => {
    timelapseProgressRef.current = timelapseProgress
  }, [timelapseProgress])

  useEffect(() => {
    if (isTimelapse) return
    previousVisibleNodeCountRef.current = graphData.nodes.length
  }, [isTimelapse, graphData.nodes.length])

  useEffect(() => {
    if (!isTimelapse) {
      if (timelapseRAFRef.current != null) {
        cancelAnimationFrame(timelapseRAFRef.current)
        timelapseRAFRef.current = null
      }
      return
    }

    const startProgress = timelapseProgressRef.current
    const startedAt = performance.now()
    let lastPublishedAt = startedAt

    const tick = (now: number) => {
      const elapsed = now - startedAt
      const delta = (elapsed / TIMELAPSE_DURATION_MS) * 100 * timelapseSpeed
      const next = Math.min(100, startProgress + delta)
      if (now - lastPublishedAt >= CORPUS_GRAPH_TIMELAPSE_CADENCE_MS || next >= 100) {
        setTimelapseProgress(next)
        timelapseProgressRef.current = next
        lastPublishedAt = now
      }

      if (next >= 100) {
        setIsTimelapse(false)
        return
      }

      timelapseRAFRef.current = requestAnimationFrame(tick)
    }

    timelapseRAFRef.current = requestAnimationFrame(tick)

    return () => {
      if (timelapseRAFRef.current != null) {
        cancelAnimationFrame(timelapseRAFRef.current)
        timelapseRAFRef.current = null
      }
    }
  }, [isTimelapse, timelapseSpeed])

  useEffect(() => {
    if (graphData.nodes.length === 0 || !graphRef.current) return
    if (dimensions.width < 120 || dimensions.height < 120) return
    if (hasAutoFittedRef.current) return

    hasAutoFittedRef.current = true
    clearAutoFitTimers()

    for (const delay of INITIAL_AUTO_FIT_ATTEMPTS_MS) {
      const timer = window.setTimeout(() => {
        const fg = graphRef.current
        if (!fg) return

        for (const node of graphData.nodes) {
          if (!Number.isFinite(node.x) || !Number.isFinite(node.y)) {
            seedNodePosition(node)
          }
        }

        fg.zoomToFit(delay < 400 ? 0 : VIEW_RESET_DURATION_MS, AUTO_FIT_PADDING_PX)
      }, delay)
      autoFitTimersRef.current.push(timer)
    }

    return clearAutoFitTimers
  }, [clearAutoFitTimers, dimensions.height, dimensions.width, effectiveLayoutMode, graphData.links.length, graphData.nodes, seedNodePosition])

  useEffect(() => {
    if (!graphRef.current) return

    const fg = graphRef.current
    const charge = fg.d3Force('charge') as d3.ForceManyBody<GraphNode> | undefined
    const link = fg.d3Force('link') as d3.ForceLink<GraphNode, GraphLink> | undefined

    // Organic mode pulls everything toward a single origin; layered mode gives each
    // depth its own ring radius, so hierarchy depth becomes the readable axis.
    const radialTarget = layeredModel
      ? ((node: GraphNode) => getLayeredTargetRadius(layeredModel, node.id))
      : (() => 0)
    const radialStrength = layeredModel
      ? (() => LAYERED_RADIAL_STRENGTH)
      : ((node: GraphNode) => {
        const orphanBoost = node.connectionCount === 0 ? 1.16 : 1
        const hubRelief = 1 / Math.sqrt(getNodeMass(node))
        return centerForce * simulationProfile.centerScale * orphanBoost * hubRelief
      })

    fg.d3Force(
      'centerAttract',
      d3.forceRadial<GraphNode>(radialTarget as any, 0, 0).strength(radialStrength as any) as any
    )
    charge
      ?.strength(getLayoutNodeCharge as any)
      .distanceMin(CHARGE_DISTANCE_MIN)
      .distanceMax(Math.max(180, linkDistance * simulationProfile.chargeDistanceScale))
      .theta(simulationProfile.chargeTheta)
    if (link) {
      const configuredLink = link
        .distance(getLayoutLinkDistance as any)
        .strength(getLayoutLinkStrength as any) as unknown as { iterations?: (iterations: number) => unknown }
      configuredLink.iterations?.(simulationProfile.linkIterations)
    }

    fg.d3Force(
      'collision',
      d3.forceCollide<GraphNode>()
        .radius((getLayoutCollisionRadius as any))
        .strength(collisionForce * simulationProfile.collisionScale)
        .iterations(simulationProfile.collisionIterations) as any
    )
    fg.d3Force(
      'motionStabilizer',
      createMotionStabilizerForce(getLayoutCollisionRadius, simulationProfile.motionLimitScale) as any
    )

    if (!isPaused) {
      for (const node of graphData.nodes) {
        dampNodeMotion(node, 0.42)
      }
      fg.d3ReheatSimulation()
    }
  }, [
    centerForce,
    chargeForce,
    linkForceStrength,
    linkDistance,
    collisionForce,
    getLayoutCollisionRadius,
    getLayoutLinkDistance,
    getLayoutLinkStrength,
    getLayoutNodeCharge,
    graphData.nodes,
    isPaused,
    layeredModel,
    simulationProfile.centerScale,
    simulationProfile.chargeDistanceScale,
    simulationProfile.chargeTheta,
    simulationProfile.collisionIterations,
    simulationProfile.collisionScale,
    simulationProfile.linkIterations,
    simulationProfile.motionLimitScale,
  ])

  useEffect(() => {
    const fg = graphRef.current
    if (!fg) return

    const currentCount = graphData.nodes.length
    const previousCount = previousVisibleNodeCountRef.current
    previousVisibleNodeCountRef.current = currentCount

    if (currentCount <= previousCount) return

    const unpositionedNodes = graphData.nodes.filter(
      (node) => !Number.isFinite(node.x) || !Number.isFinite(node.y)
    )
    for (const node of unpositionedNodes) {
      seedNodePosition(node)
    }

    if (isTimelapse) {
      const newlyVisibleNodes = graphData.nodes.filter((node) => node.isNew)
      for (const node of newlyVisibleNodes) {
        if (!Number.isFinite(node.x) || !Number.isFinite(node.y)) {
          seedNodePosition(node)
        }
        node.vx = (node.vx ?? 0) * 0.16
        node.vy = (node.vy ?? 0) * 0.16
      }

      if (!isPaused && newlyVisibleNodes.length > 0) {
        // Reheat timelapse in small bursts to avoid flicker and sudden jumps.
        if (newlyVisibleNodes.length >= 2 || currentCount <= 6) {
          fg.d3ReheatSimulation()
        }
      }
      return
    }

    if (!isPaused) {
      for (const node of graphData.nodes) {
        dampNodeMotion(node, 0.42)
      }
      fg.d3ReheatSimulation()
    }
  }, [graphData.nodes, isPaused, isTimelapse, seedNodePosition])

  /**
   * A pane resize changes how much of the graph fits, so the view is re-fitted.
   * Debounced because `ResizeObserver` fires continuously while a splitter is
   * being dragged, and animating a fit on every tick would stutter.
   */
  useEffect(() => {
    if (!hasSettledFitRef.current) return
    if (dimensions.width < 120 || dimensions.height < 120) return
    if (graphData.nodes.length === 0) return

    const timer = window.setTimeout(() => {
      graphRef.current?.zoomToFit(VIEW_RESET_DURATION_MS, AUTO_FIT_PADDING_PX)
    }, RESIZE_REFIT_DEBOUNCE_MS)

    return () => window.clearTimeout(timer)
  }, [dimensions.height, dimensions.width, graphData.nodes.length])

  /**
   * Timed auto-fit attempts run while the layout is still expanding, so they
   * under- or over-shoot on large graphs. This is the authoritative pass: fit once
   * the simulation has actually come to rest. One shot per graph/layout change, so
   * it never fights a view the operator has since adjusted.
   */
  const handleEngineStop = useCallback(() => {
    if (hasSettledFitRef.current) return
    if (graphData.nodes.length === 0) return
    hasSettledFitRef.current = true
    graphRef.current?.zoomToFit(VIEW_RESET_DURATION_MS, AUTO_FIT_PADDING_PX)
  }, [graphData.nodes.length])

  /* ---------------------------------------------------------------------------
   * Paint. Every callback below reads focus state from refs so its identity stays
   * stable across hovers, and every color comes from a precomputed ramp so the
   * per-frame cost is index lookups rather than color parsing.
   * ------------------------------------------------------------------------- */

  const getNodeColor = useCallback((node: GraphNode): string => {
    return paintKit.palette.projectionTone[node.contextProjection]
  }, [paintKit])

  const paintNode = useCallback((node: GraphNode, ctx: CanvasRenderingContext2D, globalScale: number) => {
    if (!Number.isFinite(node.x) || !Number.isFinite(node.y)) return

    const x = node.x as number
    const y = node.y as number
    const focus = focusRef.current
    const style = paintKit.nodeStyle(node.contextProjection)
    const tier = style.tier

    const interaction = easeOutCubic(interactionIntensityRef.current.get(node.id) || 0)
    const isSelected = node.id === selectedNodeId
    const isActive = interaction > 0.03
    const isNeighbor = Boolean(focus.neighborIds?.has(node.id))
    const isDimmed = Boolean(focus.activeNodeId) && !isActive && !isNeighbor
    const isOutOfIsolation = isolatedProjection !== null && node.contextProjection !== isolatedProjection

    const radius = getNodeRadius(node)
    const effectiveRadius = radius + interaction * 0.9 + (isSelected ? 0.4 : 0)

    let alpha = 1
    if (isOutOfIsolation) alpha *= ISOLATED_OUT_OF_SCOPE_ALPHA
    else if (isDimmed) alpha *= 1 - focus.intensity * 0.72

    if (alpha < 0.015) return

    ctx.save()
    ctx.globalAlpha = alpha

    const shapeKey = resolveNodeShapeKey(node.nodeType)
    const extent = CORPUS_NODE_SHAPE_EXTENTS[shapeKey]

    if (isActive && !isOutOfIsolation) {
      strokeNodeOutline(
        ctx, shapeKey, x, y, effectiveRadius + 2.6 + interaction * 1.5,
        rampAt(paintKit.accentRamp, 0.5 * interaction),
        Math.max(1 / Math.sqrt(globalScale), 0.48)
      )
    }

    const lowDetailPaint = shouldUseLowDetailCorpusGraphNodePaint({
      nodeCount: nodeCountRef.current,
      globalScale,
      isActive,
      isNew: node.isNew,
    })

    // Zoom may drop internal type glyphs, but never the projection outline.
    paintNodeBody(ctx, shapeKey, x, y, effectiveRadius, {
      fill: style.fill,
      stroke: rampAt(style.strokeRamp, 1),
      lineWidth: Math.max((tier.treatment === 'solid' ? 0.68 : 1.28) / globalScale, 0.52),
      dashed: tier.treatment === 'dashed',
      glyph: !lowDetailPaint && (tier.treatment !== 'dashed' || isActive)
        ? {
          style: rampAt(style.inkRamp, 0.95),
          lineWidth: Math.max(0.78 / Math.sqrt(globalScale), 0.38),
        }
        : null,
    })

    if (node.isNew) {
      strokeNodeOutline(
        ctx,
        shapeKey,
        x,
        y,
        effectiveRadius + 2.8,
        rampAt(paintKit.highlightRamp, 0.52),
        Math.max(1 / Math.sqrt(globalScale), 0.5)
      )
    }

    // Active identity is already owned by the DOM tooltip/selected strip.
    const shouldLabel = !isOutOfIsolation && !isActive && !isSelected
      && node.id !== focus.activeNodeId && shouldPaintCorpusGraphLabel({
      policy: labelPolicy,
      degreeRank: degreeRankRef.current.get(node.id) ?? Number.MAX_SAFE_INTEGER,
      globalScale,
      interaction: 0,
      alwaysShowLabels: showLabels,
      isNeighbor,
    })

    if (shouldLabel) {
      const fontSize = 10.5 / globalScale
      const horizontalPadding = 7 / globalScale
      ctx.font = `650 ${fontSize}px ui-sans-serif, system-ui, sans-serif`
      const maxTextWidth = (CORPUS_GRAPH_LABEL_WIDTH_PX - 14) / globalScale
      let safeName = node.name.length > 24 ? `${node.name.slice(0, 23)}…` : node.name
      let textWidth = ctx.measureText(safeName).width
      // Bounded truncation, including wide Unicode names.
      if (textWidth > maxTextWidth) {
        safeName = `${safeName.slice(0, Math.max(1, Math.floor(safeName.length * maxTextWidth / textWidth) - 1))}…`
        textWidth = Math.min(maxTextWidth, ctx.measureText(safeName).width)
      }
      const boxHeight = CORPUS_GRAPH_LABEL_HEIGHT_PX / globalScale
      const boxWidth = Math.min(CORPUS_GRAPH_LABEL_WIDTH_PX / globalScale, textWidth + horizontalPadding * 2)
      const boxX = x - boxWidth / 2
      const boxY = y + extent.y * effectiveRadius + 4 / globalScale
      const screen = graphRef.current?.graph2ScreenCoords(boxX, boxY)
      if (!screen || !reserveCorpusGraphLabelBox(labelBoxesRef.current, {
        x: screen.x, y: screen.y,
        width: Math.min(CORPUS_GRAPH_LABEL_WIDTH_PX, boxWidth * globalScale),
        height: CORPUS_GRAPH_LABEL_HEIGHT_PX,
      }, dimensions)) {
        ctx.restore()
        return
      }

      ctx.globalAlpha = Math.min(1, alpha + 0.24)
      ctx.beginPath()
      traceRoundedRectPath(ctx, boxX, boxY, boxWidth, boxHeight, boxHeight * 0.42)
      ctx.fillStyle = rampAt(paintKit.labelBgRamp, isActive ? 0.9 : 0.78)
      ctx.fill()
      ctx.strokeStyle = isActive
        ? rampAt(style.strokeRamp, 0.38)
        : rampAt(paintKit.borderRamp, 0.2)
      ctx.lineWidth = Math.max(0.7 / globalScale, 0.24)
      ctx.stroke()

      ctx.fillStyle = rampAt(paintKit.highlightRamp, isActive ? 0.94 : 0.76)
      ctx.textAlign = 'center'
      ctx.textBaseline = 'middle'
      ctx.fillText(safeName, x, boxY + boxHeight / 2, maxTextWidth)
    }

    ctx.restore()
  }, [dimensions, getNodeRadius, isolatedProjection, labelPolicy, paintKit, selectedNodeId, showLabels])

  const paintNodePointerArea = useCallback(
    (node: GraphNode, color: string, ctx: CanvasRenderingContext2D) => {
      if (!Number.isFinite(node.x) || !Number.isFinite(node.y)) return
      ctx.fillStyle = color
      // Keep small and hollow nodes as easy to hit as their filled peers.
      fillNodeHitArea(
        ctx,
        resolveNodeShapeKey(node.nodeType),
        node.x as number,
        node.y as number,
        getNodeRadius(node) + 6
      )
    },
    [getNodeRadius]
  )

  const restingEdgeScale = Math.min(1, Math.sqrt(72 / Math.max(1, graphData.links.length)))
  const getLinkColor = useCallback((link: GraphLink): string => {
    const source = endpointId(link.source)
    const target = endpointId(link.target)
    const focus = focusRef.current
    const restAlpha = (link.overviewAnchor ? 0.30 : 0.09) * restingEdgeScale

    if (isolatedProjection !== null
      && nodeMap.get(source)?.contextProjection !== isolatedProjection
      && nodeMap.get(target)?.contextProjection !== isolatedProjection) {
      return rampAt(paintKit.quietEdgeRamp, 0.025)
    }

    if (!focus.activeNodeId || focus.intensity <= 0.01) return rampAt(paintKit.quietEdgeRamp, restAlpha)
    if (source === focus.activeNodeId || target === focus.activeNodeId) {
      const focusedAlpha = Math.max(restAlpha, 0.95 * focusEdgeScaleRef.current)
      return rampAt(paintKit.edgeRamp(link.type), restAlpha + focus.intensity * (focusedAlpha - restAlpha))
    }
    return rampAt(paintKit.quietEdgeRamp, restAlpha * (1 - focus.intensity * 0.8))
  }, [isolatedProjection, nodeMap, paintKit, restingEdgeScale])

  const getLinkWidth = useCallback((link: GraphLink): number => {
    const focus = focusRef.current
    if (!focus.activeNodeId || focus.intensity <= 0.01) return linkWidth

    const source = endpointId(link.source)
    const target = endpointId(link.target)
    if (source === focus.activeNodeId || target === focus.activeNodeId) {
      return linkWidth * (1 + focus.intensity * 0.55 * focusEdgeScaleRef.current)
    }
    return Math.max(0.22, linkWidth * (1 - focus.intensity * 0.34))
  }, [linkWidth])

  const getLinkLineDash = useCallback((link: GraphLink): number[] | null => {
    const active = focusRef.current.activeNodeId
    if (link.type === 'references' && active
      && (endpointId(link.source) === active || endpointId(link.target) === active)) return REFERENCE_EDGE_DASH
    return null
  }, [])

  const getLinkCurvature = useCallback((): number => 0, [])

  /** Signal pulses only travel the focused node's own synapses — see the budget policy. */
  // force-graph caches __photons on accessor change, not on every frame.
  const getLinkParticleCount = useCallback((link: GraphLink): number => {
    if (!showSignals || isPaused || !activeNodeId) return 0
    const count = resolveCorpusGraphSignalParticleCount(activeNeighborIds?.size ?? 0)
    const source = endpointId(link.source)
    const target = endpointId(link.target)
    return source === activeNodeId || target === activeNodeId ? count : 0
  }, [activeNeighborIds, activeNodeId, isPaused, showSignals])

  const getLinkParticleColor = useCallback(() => rampAt(paintKit.signalRamp, 0.92), [paintKit])

  const chromeSize = resolveChromeSize(dimensions.width)
  // All widths start compact; no always-on separate legend card.
  const legendExpanded = legendOverride

  const legendSections = (
    <>
    <div className={PANEL_SECTION_LABEL_CLASS}>Node type</div>
    <div className="mt-1.5 space-y-1">
      {NODE_LEGEND_ITEMS.filter((item) => nodeTypeCounts.has(item.type)).map((item) => (
        <div key={item.type} className="flex items-center gap-2">
          <NodeTypeGlyph type={item.type} color={palette.legendGlyph} />
          <span className="min-w-0 flex-1 truncate text-ide-text">{item.label}</span>
          <span className="tabular-nums text-ide-muted">{nodeTypeCounts.get(item.type)}</span>
        </div>
      ))}
    </div>

    <div className="my-2 h-px" />
    <div className={PANEL_SECTION_LABEL_CLASS}>Relations on focus</div>
    <div className="mt-1.5 space-y-1">
      {Array.from(linkTypeCounts.entries())
        .sort((a, b) => b[1] - a[1])
        .slice(0, 4)
        .map(([type, count]) => {
          const relation = RELATION_TYPES[type as keyof typeof RELATION_TYPES]
          return (
            <div key={type} className="flex items-center gap-2">
              <span
                className="h-[2px] w-4 shrink-0 rounded-full"
                style={{ backgroundColor: palette.edge[type] || palette.edge.default }}
              />
              <span className="min-w-0 flex-1 truncate text-ide-text">{relation?.label || type}</span>
              <span className="tabular-nums text-ide-muted">{count}</span>
            </div>
          )
        })}
      {linkTypeCounts.size === 0 && <div className="text-ide-muted">No relations</div>}
    </div>

    {layeredModel && layeredModel.maxDepth > 0 ? (
      <>
        <div className="my-2 h-px" />
        <div className="flex items-center justify-between gap-2">
          <span className={PANEL_SECTION_LABEL_CLASS}>Depth rings</span>
          <span className="tabular-nums text-[10px]">
            {layeredModel.maxDepth + 1} layers
          </span>
        </div>
        <div className="mt-1.5 flex items-end gap-[3px]" title="Nodes per hierarchy depth">
          {layeredModel.populationByDepth.map((population, depth) => (
            <span
              key={depth}
              className="min-w-[3px] flex-1 rounded-sm"
              style={{
                height: `${Math.max(
                  3,
                  (population / Math.max(...layeredModel.populationByDepth)) * 22
                )}px`,
              }}
            />
          ))}
        </div>
      </>
    ) : null}
    </>
  )

  const clearSelection = useCallback(() => {
    setSelectedNodeId(null)
    setSelectionExpanded(false)
    setHoveredNodeId(null)
  }, [])

  const positionHoverLabel = useCallback((clientX: number, clientY: number) => {
    const rect = containerRef.current?.getBoundingClientRect()
    if (!rect) return
    clientPointerRef.current = { x: clientX, y: clientY }
    const maxWidth = Math.min(220, Math.max(0, dimensions.width - 16))
    const width = Math.min(maxWidth, hoverLabelRef.current?.getBoundingClientRect().width || maxWidth)
    const x = Math.max(8, Math.min(clientX - rect.left + 12, dimensions.width - width - 8))
    const y = Math.max(8, Math.min(clientY - rect.top + 16, dimensions.height - 34))
    pointerRef.current = { x, y }
    // Pointer movement does not rebuild graph data or commit React state.
    if (hoverLabelRef.current) {
      hoverLabelRef.current.style.left = `${x}px`
      hoverLabelRef.current.style.top = `${y}px`
    }
  }, [dimensions])

  // Measure the actual short/long label before paint, including node changes and
  // pane resize; pointer moves reuse this placement without a React commit.
  useLayoutEffect(() => {
    if (hoveredNode) positionHoverLabel(clientPointerRef.current.x, clientPointerRef.current.y)
  }, [hoveredNode, positionHoverLabel, legendExpanded, showSettingsPanel])

  const beginPaintFrame = useCallback(() => { labelBoxesRef.current.length = 0 }, [])
  // Fit against the drawable area, not the area covered by the status key.
  const canvasTop = Math.min(GRAPH_CHROME_TOP_PX, Math.floor(dimensions.height / 3))

  if (isLoading && graphData.nodes.length === 0) {
    return (
      <div className="flex h-full items-center justify-center">
        <Loader2 size={24} className="animate-spin text-ide-accent" />
      </div>
    )
  }

  return (
    <div
      ref={containerRef}
      className={clsx('relative h-full w-full overflow-hidden', className)}
      style={graphSurfaceStyle}
      tabIndex={0}
      aria-label="Corpus graph"
      onPointerMove={(event) => positionHoverLabel(event.clientX, event.clientY)}
      onPointerLeave={() => setHoveredNodeId(null)}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.stopPropagation()
          clearSelection()
          setLegendOverride(false)
          setShowSettingsPanel(false)
        }
      }}
    >
      <div className="absolute inset-x-0 bottom-0" style={{ top: canvasTop }}>
        <ForceGraph2D
          ref={graphRef as MutableRefObject<ForceGraphMethods<GraphNode, GraphLink> | undefined>}
          graphData={graphData}
          width={dimensions.width}
          height={Math.max(1, dimensions.height - canvasTop)}
          backgroundColor="rgba(0, 0, 0, 0)"
          minZoom={0.12}
          maxZoom={4.2}
          nodeLabel=""
          linkLabel=""
          autoPauseRedraw={!focusAnimating}
          onRenderFramePre={beginPaintFrame}
          onBackgroundClick={clearSelection}
          nodeColor={getNodeColor}
          nodeVal={getNodeGraphValue}
          nodeRelSize={nodeSize}
          nodeCanvasObjectMode={replaceNodeCanvasObjectMode}
          nodePointerAreaPaint={paintNodePointerArea}
          nodeCanvasObject={paintNode}
          linkColor={getLinkColor}
          linkWidth={getLinkWidth}
          linkLineDash={getLinkLineDash}
          linkCurvature={getLinkCurvature}
          linkDirectionalArrowColor={getLinkColor}
          linkDirectionalArrowLength={showArrows ? (selectedNodeId ? 4.5 : 3) : 0}
          linkDirectionalArrowRelPos={1}
          linkDirectionalParticles={getLinkParticleCount}
          linkDirectionalParticleColor={getLinkParticleColor}
          linkDirectionalParticleWidth={1.8}
          linkDirectionalParticleSpeed={0.008}
          onNodeClick={handleNodeClick}
          onNodeHover={handleNodeHover}
          onNodeDrag={handleNodeDrag}
          onNodeDragEnd={handleNodeDragEnd}
          onEngineStop={handleEngineStop}
          cooldownTicks={isPaused ? 0 : simulationProfile.cooldownTicks}
          warmupTicks={simulationProfile.warmupTicks}
          d3VelocityDecay={simulationProfile.velocityDecay}
          d3AlphaDecay={simulationProfile.alphaDecay}
        />
      </div>

      {graphData.nodes.length === 0 && (
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
          <div className={clsx(GRAPH_CHROME_PANEL_CLASS, 'px-5 py-4 text-center')}>
            <p className="text-sm font-semibold text-ide-text">No graph data to display</p>
            <p className="mt-1 text-xs text-ide-muted">Adjust filters or add corpus links.</p>
          </div>
        </div>
      )}

      {/* One compact bar at every pane width. Advanced controls are opt-in. */}
      <div
        role="toolbar"
        aria-label="Graph controls"
        data-chrome-size={chromeSize}
        className={clsx('absolute inset-x-2 top-2 flex min-w-0 items-center gap-1 p-1', GRAPH_CHROME_PANEL_CLASS)}
      >
        <span className="min-w-0 flex-1 truncate px-1 text-[11px] tabular-nums text-ide-text"
          aria-label={`${graphData.nodes.length} nodes, ${graphData.links.length} relations`}>
          <strong>{graphData.nodes.length}</strong> nodes &middot; {graphData.links.length} links
        </span>
        <button onClick={handleZoomOut} className={clsx(GRAPH_BUTTON_BASE_CLASS, GRAPH_BUTTON_IDLE_CLASS)} title="Zoom out"><Minus size={14} /></button>
        <button onClick={handleZoomIn} className={clsx(GRAPH_BUTTON_BASE_CLASS, GRAPH_BUTTON_IDLE_CLASS)} title="Zoom in"><Plus size={14} /></button>
        <button onClick={handleResetView} className={clsx(GRAPH_BUTTON_BASE_CLASS, GRAPH_BUTTON_IDLE_CLASS)} title="Fit to screen"><RotateCcw size={14} /></button>
        <button onClick={() => { setLegendOverride(!legendExpanded); setShowSettingsPanel(false) }}
          aria-expanded={legendExpanded} aria-label="Graph legend"
          className={clsx(GRAPH_BUTTON_BASE_CLASS, legendExpanded ? GRAPH_BUTTON_ACTIVE_CLASS : GRAPH_BUTTON_IDLE_CLASS)}>
          <ChevronDown size={14} />
        </button>
        <button onClick={() => { setShowSettingsPanel((prev) => !prev); setLegendOverride(false) }}
          aria-expanded={showSettingsPanel} title="Graph settings"
          className={clsx(GRAPH_BUTTON_BASE_CLASS, showSettingsPanel ? GRAPH_BUTTON_ACTIVE_CLASS : GRAPH_BUTTON_IDLE_CLASS)}>
          <Settings size={14} />
        </button>
      </div>

      {graphData.nodes.length > 0 && (
        <div
          role="group"
          aria-label="Context projection"
          className="absolute left-2 top-12 z-10 flex max-w-[calc(100%-1rem)] items-center gap-0.5 rounded-xl bg-ide-panel/95 p-0.5 shadow-sm"
        >
          {PROJECTION_LEGEND_ITEMS.map(({ projection, label, hint }) => (
            <button
              key={projection}
              type="button"
              aria-label={`${label} ${projectionCounts[projection]}`}
              aria-pressed={isolatedProjection === projection}
              title={`${hint}. Click to highlight; click again to reset.`}
              disabled={projectionCounts[projection] === 0 && isolatedProjection !== projection}
              onClick={() => toggleProjectionIsolation(projection)}
              className={clsx(
                'inline-flex min-h-7 items-center gap-1.5 whitespace-nowrap rounded-[8px] px-2 text-[11px] text-ide-text focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ide-accent disabled:opacity-45',
                isolatedProjection === projection ? 'bg-ide-accent/15 font-semibold' : 'enabled:hover:bg-ide-accent/10',
              )}
            >
              <ProjectionGlyph projection={projection} palette={palette} />
              <span>{label}</span>
              <span className="tabular-nums text-ide-muted">{projectionCounts[projection]}</span>
            </button>
          ))}
        </div>
      )}

      {legendExpanded && (
        <div aria-label="Graph legend panel" className={clsx('absolute left-2 top-[var(--corpus-graph-chrome-top)] z-10 w-64 max-w-[calc(100%-1rem)] max-h-[calc(100%-8rem)] overflow-y-auto p-3 text-[11px]', GRAPH_CHROME_PANEL_CLASS)}>
          <div className="mb-2 flex items-center justify-between">
            <span className={PANEL_SECTION_LABEL_CLASS}>Graph key</span>
            <button title="Close legend" onClick={() => setLegendOverride(false)}><X size={14} /></button>
          </div>
          {legendSections}
        </div>
      )}

      {hoveredNode && !showSettingsPanel && !legendExpanded && (
        <div ref={hoverLabelRef} role="tooltip" data-testid="corpus-hover-label"
          className="pointer-events-none absolute z-20 truncate rounded-md border border-ide-border bg-ide-panel px-2 py-1 text-[11px] text-ide-text shadow-sm"
          style={{ left: pointerRef.current.x, top: pointerRef.current.y, width: 'max-content', maxWidth: Math.min(220, Math.max(0, dimensions.width - 16)), height: 26 }}>
          <span className="font-medium">{hoveredNode.name}</span>
          <span className="ml-2 text-ide-muted">{getProjectionLabel(hoveredNode.contextProjection)}</span>
        </div>
      )}

      {isTimelapse && (
        <div className={clsx('absolute left-1/2 top-[var(--corpus-graph-chrome-top)] max-w-[calc(100%-1rem)] -translate-x-1/2 px-3 py-1', GRAPH_CHROME_PANEL_CLASS)}>
          <div className="flex items-center gap-3">
            <div className="h-1 w-32 overflow-hidden rounded-full">
              <div
                className="h-full transition-all duration-100 linear"
                style={{ width: `${timelapseProgress}%` }}
              />
            </div>
            <span className="text-[11px] text-ide-muted">{Math.round(timelapseProgress)}%</span>
            <button
              onClick={() => setTimelapseSpeed((speed) => (speed >= 4 ? 1 : speed * 2))}
              className="rounded-lg border border-ide-border/40 px-1.5 py-0.5 text-[11px] text-ide-text transition-colors"
            >
              {timelapseSpeed}x
            </button>
          </div>
        </div>
      )}

      {inspectorNode && (
        <section aria-label="Selected node" className={clsx('absolute inset-x-2 bottom-2 max-h-[42%] overflow-y-auto p-2', GRAPH_CHROME_PANEL_CLASS)}>
          <div className="flex min-w-0 items-center gap-2">
            <NodeTypeGlyph type={inspectorNode.nodeType} color={palette.legendGlyph} />
            <span className="min-w-0 flex-1 truncate text-xs font-semibold text-ide-text">{inspectorNode.name}</span>
            <span className="flex shrink-0 items-center gap-1 text-[11px] text-ide-text">
              <ProjectionGlyph projection={inspectorNode.contextProjection} palette={palette} />
              {getProjectionLabel(inspectorNode.contextProjection)}
            </span>
            <button title="Focus selected node" onClick={() => focusNode(inspectorNode)} className={GRAPH_BUTTON_BASE_CLASS}><Orbit size={14} /></button>
            <button aria-label="Node details" aria-expanded={selectionExpanded} onClick={() => setSelectionExpanded((prev) => !prev)} className={GRAPH_BUTTON_BASE_CLASS}>
              <ChevronDown size={14} />
            </button>
            <button title="Dismiss selection" onClick={clearSelection} className={GRAPH_BUTTON_BASE_CLASS}><X size={14} /></button>
          </div>
          {selectionExpanded && (
            <div className="mt-2 space-y-2 text-[11px] text-ide-muted">
              <p>{getNodeTypeLabel(inspectorNode.nodeType)} &middot; {getProjectionLabel(inspectorNode.contextProjection)} &middot; {inspectorNode.connectionCount} connections</p>
              <p>Node ID: {inspectorNode.id}</p>
              {inspectorNode.createdAt && <p>Created: {formatCreatedAt(inspectorNode.createdAt)}</p>}
              <div className="border-t border-ide-border/40 pt-2">
                <div className="mb-1">Related nodes</div>
                {inspectorRelatedNodes.length ? inspectorRelatedNodes.map((node) => (
                  <button key={node.id} onClick={() => handleNodeClick(node)} className="block w-full truncate rounded px-2 py-1 text-left text-ide-text">{node.name}</button>
                )) : <p>No related nodes</p>}
              </div>
            </div>
          )}
        </section>
      )}

      {showSettingsPanel && (
        <div className={clsx('absolute right-2 top-[var(--corpus-graph-chrome-top)] z-10 w-72 max-w-[calc(100%-1rem)] max-h-[calc(100%-8rem)] overflow-y-auto', GRAPH_CHROME_PANEL_CLASS)}>
          <div className="flex items-center gap-1 border-b border-ide-border/40 p-2">
        <button
          onClick={toggleLayoutMode}
          className={clsx(
            GRAPH_BUTTON_BASE_CLASS,
            effectiveLayoutMode === 'layered' ? GRAPH_BUTTON_ACTIVE_CLASS : GRAPH_BUTTON_IDLE_CLASS
          )}
          title={
            effectiveLayoutMode === 'layered'
              ? 'Layered depth rings (on) — switch to organic layout'
              : 'Organic layout — switch to layered depth rings'
          }
        >
          <Orbit size={14} />
        </button>
        <button
          onClick={toggleSimulation}
          className={clsx(
            GRAPH_BUTTON_BASE_CLASS,
            isPaused ? GRAPH_BUTTON_ACTIVE_CLASS : GRAPH_BUTTON_IDLE_CLASS
          )}
          title={isPaused ? 'Resume simulation' : 'Pause simulation'}
        >
          {isPaused ? <Play size={14} /> : <Pause size={14} />}
        </button>
        <button
          onClick={isTimelapse ? stopTimelapse : startTimelapse}
          className={clsx(
            GRAPH_BUTTON_BASE_CLASS,
            isTimelapse ? GRAPH_BUTTON_ACTIVE_CLASS : GRAPH_BUTTON_IDLE_CLASS
          )}
          title={isTimelapse ? 'Stop timelapse' : 'Play timelapse'}
        >
          {isTimelapse ? <Pause size={14} /> : <Play size={14} />}
        </button>
            <button title="Close settings" onClick={() => setShowSettingsPanel(false)} className={GRAPH_BUTTON_BASE_CLASS}><X size={14} /></button>
          </div>
          <SectionHeader
            title="Filters"
            open={showFilters}
            onToggle={() => setShowFilters((prev) => !prev)}
          />
          {showFilters && (
            <div className="space-y-2.5 px-3 pb-3">
              <div className="relative">
                <Search size={12} className="absolute left-2 top-1/2 -translate-y-1/2 text-ide-muted" />
                <input
                  type="text"
                  value={searchQuery}
                  onChange={(event) => setSearchQuery(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter') {
                      event.preventDefault()
                      focusFirstSearchMatch()
                    }
                  }}
                  placeholder="Search node"
                  className={clsx(GRAPH_FIELD_CLASS, 'w-full py-1.5 pl-7 pr-2 text-xs')}
                />
              </div>

              <button
                onClick={focusFirstSearchMatch}
                disabled={!searchMatches.length}
                className={clsx(
                  'w-full rounded-xl border px-2 py-1.5 text-xs transition-colors',
                  searchMatches.length
                    ? 'border-ide-border/40 text-ide-text'
                    : 'cursor-not-allowed'
                )}
              >
                Focus first match ({searchMatches.length})
              </button>

              <label className="flex items-center justify-between rounded-xl px-2 py-1.5">
                <span className="text-xs text-ide-text">Show tags</span>
                <ToggleSwitch checked={showTags} onChange={setShowTags} />
              </label>
              <label className="flex items-center justify-between rounded-xl px-2 py-1.5">
                <span className="text-xs text-ide-text">Show orphan nodes</span>
                <ToggleSwitch checked={showOrphans} onChange={setShowOrphans} />
              </label>
              <label className="flex items-center justify-between rounded-xl px-2 py-1.5">
                <span className="text-xs text-ide-text">Show index / none nodes</span>
                <ToggleSwitch checked={showInactive} onChange={setShowInactive} />
              </label>
            </div>
          )}

          <SectionHeader
            title="Display"
            open={showDisplay}
            onToggle={() => setShowDisplay((prev) => !prev)}
          />
          {showDisplay && (
            <div className="space-y-2 px-3 pb-3">
              <label className="flex items-center justify-between rounded-xl px-2 py-1.5">
                <span className="text-xs text-ide-text">Direction arrows</span>
                <ToggleSwitch checked={showArrows} onChange={setShowArrows} />
              </label>
              <label className="flex items-center justify-between rounded-xl px-2 py-1.5">
                <span className="text-xs text-ide-text">Always show labels</span>
                <ToggleSwitch checked={showLabels} onChange={setShowLabels} />
              </label>
              <label className="flex items-center justify-between rounded-xl px-2 py-1.5">
                <span className="text-xs text-ide-text">Signal pulses on focus</span>
                <ToggleSwitch checked={showSignals} onChange={setShowSignals} />
              </label>

              <RangeControl label="Node size" value={nodeSize} min={3} max={10} step={0.5} onChange={setNodeSize} />
              <RangeControl label="Link width" value={linkWidth} min={0.5} max={3} step={0.1} onChange={setLinkWidth} />
            </div>
          )}

          <SectionHeader
            title="Physics"
            open={showPhysics}
            onToggle={() => setShowPhysics((prev) => !prev)}
          />
          {showPhysics && (
            <div className="space-y-2 px-3 pb-3">
              <div className="rounded-xl px-2 py-1.5 text-[11px] leading-relaxed text-ide-muted">
                {effectiveLayoutMode === 'layered'
                  ? 'Layered mode places nodes on depth rings. Center force is managed by the layout.'
                  : 'Organic mode uses a free force layout.'}
              </div>
              <RangeControl
                label="Center force"
                value={centerForce}
                min={0}
                max={0.35}
                step={0.01}
                onChange={setCenterForce}
                disabled={effectiveLayoutMode === 'layered'}
              />
              <RangeControl label="Charge force" value={chargeForce} min={-260} max={0} step={10} onChange={setChargeForce} />
              <RangeControl label="Link strength" value={linkForceStrength} min={0} max={1} step={0.05} onChange={setLinkForceStrength} />
              <RangeControl label="Link distance" value={linkDistance} min={20} max={140} step={5} onChange={setLinkDistance} />
              <RangeControl label="Collision" value={collisionForce} min={0} max={1} step={0.05} onChange={setCollisionForce} />

              <button
                onClick={reheatSimulation}
                className="w-full rounded-xl border border-ide-border/40 px-2 py-1.5 text-xs text-ide-text transition-colors"
              >
                Reheat simulation
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function ProjectionGlyph({ projection, palette }: {
  projection: CorpusContextProjection
  palette: CorpusGraphPalette
}) {
  return (
    <svg width="13" height="13" viewBox="0 0 13 13" className="shrink-0" aria-hidden="true">
      <rect
        x="2" y="2" width="9" height="9" rx="2.5"
        fill={palette.projectionFill[projection]}
        stroke={palette.projectionTone[projection]}
        strokeWidth="1.35"
        strokeDasharray={projection === 'none' ? '2 1.5' : undefined}
      />
    </svg>
  )
}

interface NodeTypeGlyphProps {
  type: string
  color: string
  size?: number
}

/**
 * DOM twin of the canvas silhouettes, so the legend and inspector reference the
 * same shapes an operator sees in the graph.
 */
function NodeTypeGlyph({ type, color, size = 13 }: NodeTypeGlyphProps) {
  const shapeKey = resolveNodeShapeKey(type)
  const extent = CORPUS_NODE_SHAPE_EXTENTS[shapeKey]
  // Normalize so every silhouette occupies the same optical box, whatever its
  // aspect ratio, and none of them clip.
  const unit = size / (2 * Math.max(extent.x, extent.y) * 1.06)

  return (
    <svg
      width={size}
      height={size}
      viewBox={`0 0 ${size} ${size}`}
      className="shrink-0"
      aria-hidden="true"
    >
      <g transform={`translate(${size / 2} ${size / 2}) scale(${unit})`}>
        <path
          d={CORPUS_NODE_SHAPE_PATHS[shapeKey]}
          fill={color}
          stroke={color}
          strokeWidth={0.08}
          strokeLinejoin="round"
        />
        {CORPUS_NODE_GLYPH_PATHS[shapeKey] ? (
          <path
            d={CORPUS_NODE_GLYPH_PATHS[shapeKey] as string}
            fill={CORPUS_NODE_GLYPH_FILLED[shapeKey] ? 'rgba(255,255,255,0.72)' : 'none'}
            stroke={CORPUS_NODE_GLYPH_FILLED[shapeKey] ? 'none' : 'rgba(255,255,255,0.66)'}
            strokeWidth={0.11}
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        ) : null}
      </g>
    </svg>
  )
}

interface SectionHeaderProps {
  title: string
  open: boolean
  onToggle: () => void
}

function SectionHeader({ title, open, onToggle }: SectionHeaderProps) {
  return (
    <button
      type="button"
      onClick={onToggle}
      className="flex w-full items-center justify-between border-b border-ide-border/40 px-3 py-2.5 text-xs font-semibold transition-colors"
    >
      <span>{title}</span>
      {open ? <ChevronDown size={14} className="text-ide-muted" /> : <ChevronRight size={14} className="text-ide-muted" />}
    </button>
  )
}

interface RangeControlProps {
  label: string
  value: number
  min: number
  max: number
  step: number
  onChange: (value: number) => void
  disabled?: boolean
}

function RangeControl({ label, value, min, max, step, onChange, disabled = false }: RangeControlProps) {
  return (
    <div className={clsx('rounded-xl px-2 py-1.5', disabled && 'opacity-45')}>
      <div className="mb-1.5 flex items-center justify-between">
        <span className="text-xs text-ide-text">{label}</span>
        <span className="text-[11px]">{Number(value).toFixed(step < 1 ? 2 : 0)}</span>
      </div>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(Number(event.target.value))}
        className="w-full accent-ide-accent"
      />
    </div>
  )
}

function ToggleSwitch({ checked, onChange }: ToggleSwitchProps) {
  return (
    <button
      type="button"
      onClick={() => onChange(!checked)}
      className={clsx(
        'relative h-[18px] w-[34px] rounded-full border transition-colors',
        checked ? 'border-ide-accent bg-ide-accent' : 'border-ide-border/40 bg-ide-border'
      )}
    >
      <div
        className={clsx(
          'absolute top-0.5 h-3 w-3 rounded-full bg-white/90 transition-transform',
          checked ? 'translate-x-[18px]' : 'translate-x-0.5'
        )}
      />
    </button>
  )
}

export default CorpusGraphView

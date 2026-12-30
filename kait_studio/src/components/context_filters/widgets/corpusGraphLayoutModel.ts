/**
 * Layered layout model for the corpus graph.
 *
 * Real corpora are hierarchy-dominant: `part_of` (folder structure) is usually the
 * only relation present, which means the graph is a forest of high-fan-out hubs.
 * A plain force layout collapses that into a hairball — every leaf is
 * indistinguishable and the topology carries no information.
 *
 * This module derives a depth for every node and a target ring radius per depth,
 * sized so a band's circumference can actually hold its population. Feeding that
 * into `d3.forceRadial` alongside the existing charge/link/collision forces keeps
 * angular placement link-driven (children stay in their parent's wedge) while
 * making depth read as concentric layers.
 *
 * Pure and dependency-free so the geometry can be tested without a canvas.
 */

export const HIERARCHY_RELATION_TYPES: ReadonlySet<string> = new Set(['part_of'])

export interface LayoutLinkInput {
  source: string
  target: string
  type: string
}

/**
 * Pick the overview's structural strokes without removing any graph edges.
 * A hierarchy-first spanning forest keeps each connected component readable;
 * cycle/parallel links remain available to the simulation and focused view.
 */
export const buildCorpusGraphBackbone = (links: readonly LayoutLinkInput[]): ReadonlySet<number> => {
  const parent = new Map<string, string>()
  const rank = new Map<string, number>()
  const find = (node: string): string => {
    let root = node
    let next = parent.get(root)
    while (next !== undefined) {
      root = next
      next = parent.get(root)
    }
    while (node !== root) {
      const step = parent.get(node)!
      parent.set(node, root)
      node = step
    }
    return root
  }
  const ordered = links.map((link, index) => ({ link, index }))
  ordered.sort((a, b) => {
    const priority = Number(HIERARCHY_RELATION_TYPES.has(b.link.type))
      - Number(HIERARCHY_RELATION_TYPES.has(a.link.type))
    if (priority) return priority
    for (const field of ['source', 'target', 'type'] as const) {
      if (a.link[field] !== b.link[field]) return a.link[field] < b.link[field] ? -1 : 1
    }
    return a.index - b.index
  })
  const backbone = new Set<number>()
  for (const { link, index } of ordered) {
    let source = find(link.source)
    let target = find(link.target)
    if (source === target) continue
    if ((rank.get(source) ?? 0) < (rank.get(target) ?? 0)) [source, target] = [target, source]
    if ((rank.get(source) ?? 0) === (rank.get(target) ?? 0)) rank.set(source, (rank.get(source) ?? 0) + 1)
    parent.set(target, source)
    backbone.add(index)
  }
  return backbone
}

export interface HierarchySignal {
  linkCount: number
  hierarchyLinkCount: number
  /** Share of links that describe containment rather than semantics. */
  hierarchyRatio: number
  /** True when a layered read is more informative than a free force layout. */
  isHierarchyDominant: boolean
}

export const HIERARCHY_DOMINANT_RATIO = 0.6
export const HIERARCHY_DOMINANT_MIN_LINKS = 24

export const analyzeCorpusGraphHierarchy = (links: readonly LayoutLinkInput[]): HierarchySignal => {
  let hierarchyLinkCount = 0
  for (const link of links) {
    if (HIERARCHY_RELATION_TYPES.has(link.type)) hierarchyLinkCount += 1
  }

  const linkCount = links.length
  const hierarchyRatio = linkCount > 0 ? hierarchyLinkCount / linkCount : 0

  return {
    linkCount,
    hierarchyLinkCount,
    hierarchyRatio,
    isHierarchyDominant:
      linkCount >= HIERARCHY_DOMINANT_MIN_LINKS && hierarchyRatio >= HIERARCHY_DOMINANT_RATIO,
  }
}

export interface LayeredLayoutModel {
  depthByNode: ReadonlyMap<string, number>
  /** Inner radius of each depth band, index == depth. */
  radiusByDepth: readonly number[]
  /**
   * Radial thickness of each band. A populous depth is spread over several
   * concentric sub-rings instead of one enormous circle — a single ring holding
   * hundreds of nodes renders as a dandelion, not as a layer.
   */
  thicknessByDepth: readonly number[]
  populationByDepth: readonly number[]
  maxDepth: number
}

/** Deterministic 0..1 from an id, so a node keeps its sub-ring across rebuilds. */
export const stableUnitFromId = (id: string): number => {
  let hash = 2166136261
  for (let index = 0; index < id.length; index += 1) {
    hash ^= id.charCodeAt(index)
    hash = Math.imul(hash, 16777619)
  }
  return (hash >>> 0) / 4294967295
}

export interface LayeredLayoutInput {
  nodeIds: readonly string[]
  links: readonly LayoutLinkInput[]
  /** Approximate on-screen diameter a node needs inside its band. */
  nodeSpacing?: number
  /** Minimum gap between consecutive bands. */
  bandGap?: number
}

const DEFAULT_NODE_SPACING = 15
const DEFAULT_BAND_GAP = 78
const CORE_RADIUS = 26

/**
 * `part_of` is emitted child -> parent (`relation_manager.py` writes
 * `source_id=child_id`, and the backend contract tests pin it), so a node that is
 * never the source of one is a containment root. Preferring a true root over the
 * biggest hub puts the top of the tree at the center, which is what makes depth
 * rings read as a hierarchy rather than as arbitrary distance bands.
 *
 * Degree is the fallback for components with no directed hierarchy at all.
 */
const pickComponentRoot = (
  component: readonly string[],
  degreeByNode: ReadonlyMap<string, number>,
  hierarchyChildren: ReadonlySet<string>
): string => {
  let root = component[0]
  let bestDegree = -1
  let bestIsHierarchyRoot = false

  for (const nodeId of component) {
    const degree = degreeByNode.get(nodeId) ?? 0
    const isHierarchyRoot = !hierarchyChildren.has(nodeId)

    if (bestIsHierarchyRoot && !isHierarchyRoot) continue

    const outranksOnRootness = isHierarchyRoot && !bestIsHierarchyRoot
    // Stable tiebreak so the layout does not reshuffle between renders.
    const outranksOnDegree = degree > bestDegree || (degree === bestDegree && nodeId < root)

    if (outranksOnRootness || outranksOnDegree) {
      root = nodeId
      bestDegree = degree
      bestIsHierarchyRoot = isHierarchyRoot
    }
  }

  return root
}

export const buildLayeredLayoutModel = ({
  nodeIds,
  links,
  nodeSpacing = DEFAULT_NODE_SPACING,
  bandGap = DEFAULT_BAND_GAP,
}: LayeredLayoutInput): LayeredLayoutModel => {
  const adjacency = new Map<string, string[]>()
  const degreeByNode = new Map<string, number>()
  const hierarchyChildren = new Set<string>()
  const known = new Set(nodeIds)

  for (const nodeId of nodeIds) {
    adjacency.set(nodeId, [])
    degreeByNode.set(nodeId, 0)
  }

  for (const link of links) {
    if (!known.has(link.source) || !known.has(link.target)) continue
    adjacency.get(link.source)?.push(link.target)
    adjacency.get(link.target)?.push(link.source)
    degreeByNode.set(link.source, (degreeByNode.get(link.source) ?? 0) + 1)
    degreeByNode.set(link.target, (degreeByNode.get(link.target) ?? 0) + 1)
    if (HIERARCHY_RELATION_TYPES.has(link.type)) hierarchyChildren.add(link.source)
  }

  const depthByNode = new Map<string, number>()
  const populationByDepth: number[] = []

  const recordDepth = (nodeId: string, depth: number) => {
    depthByNode.set(nodeId, depth)
    while (populationByDepth.length <= depth) populationByDepth.push(0)
    populationByDepth[depth] += 1
  }

  const visited = new Set<string>()

  for (const seedId of nodeIds) {
    if (visited.has(seedId)) continue

    // Collect the component first so the root can be the whole component's hub,
    // not just whichever member iteration happened to reach first.
    const component: string[] = []
    const stack = [seedId]
    visited.add(seedId)

    while (stack.length > 0) {
      const current = stack.pop() as string
      component.push(current)
      for (const neighbor of adjacency.get(current) ?? []) {
        if (visited.has(neighbor)) continue
        visited.add(neighbor)
        stack.push(neighbor)
      }
    }

    const root = pickComponentRoot(component, degreeByNode, hierarchyChildren)
    recordDepth(root, 0)

    let frontier: string[] = [root]
    let depth = 0

    while (frontier.length > 0) {
      const nextFrontier: string[] = []
      depth += 1

      for (const nodeId of frontier) {
        for (const neighbor of adjacency.get(nodeId) ?? []) {
          if (depthByNode.has(neighbor)) continue
          recordDepth(neighbor, depth)
          nextFrontier.push(neighbor)
        }
      }

      frontier = nextFrontier
    }
  }

  // Each band gets an inner radius (previous band's outer edge plus a gap) and a
  // thickness sized to hold its population across however many concentric sub-rings
  // that takes. Growing thickness rather than radius keeps the whole graph compact:
  // 600 leaves become a readable annulus instead of a 2800px-wide wire circle.
  const radiusByDepth: number[] = []
  const thicknessByDepth: number[] = []
  let previousOuter = 0

  for (let depth = 0; depth < populationByDepth.length; depth += 1) {
    const population = populationByDepth[depth]
    const innerRadius = depth === 0 ? 0 : Math.max(CORE_RADIUS, previousOuter + bandGap)

    let thickness = 0
    if (depth === 0) {
      // The core band is a disc, not a ring: size it to the (usually tiny) root set.
      thickness = population <= 1 ? 0 : (population * nodeSpacing) / (2 * Math.PI)
    } else {
      const perRingCapacity = Math.max(8, Math.floor((2 * Math.PI * innerRadius) / nodeSpacing))
      const ringCount = Math.max(1, Math.ceil(population / perRingCapacity))
      thickness = (ringCount - 1) * nodeSpacing
    }

    radiusByDepth.push(innerRadius)
    thicknessByDepth.push(thickness)
    previousOuter = innerRadius + thickness
  }

  return {
    depthByNode,
    radiusByDepth,
    thicknessByDepth,
    populationByDepth,
    maxDepth: Math.max(0, populationByDepth.length - 1),
  }
}

/**
 * Target radius for one node: its band's inner radius plus a stable offset inside
 * the band's thickness, which spreads a crowded depth over sub-rings.
 */
export const getLayeredTargetRadius = (
  model: LayeredLayoutModel,
  nodeId: string
): number => {
  const depth = model.depthByNode.get(nodeId)
  const resolvedDepth = depth === undefined ? model.radiusByDepth.length - 1 : depth
  if (resolvedDepth < 0) return 0

  const inner = model.radiusByDepth[resolvedDepth] ?? 0
  const thickness = model.thicknessByDepth[resolvedDepth] ?? 0
  if (thickness <= 0) return inner

  return inner + thickness * stableUnitFromId(nodeId)
}

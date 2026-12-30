/**
 * Cascade layout — 실행 그래프의 알고리즘적 정수를 계산하는 순수 모듈.
 *
 * 세 가지 양을 뽑는다:
 * 1. 위상 계층(topological strata): 각 노드가 몇 번째 실행 파도(wave)에 속하는가
 *    (back edge를 제거한 DAG 위에서 longest-path layering)
 * 2. 병렬 폭: 한 파도에서 동시에 실행 가능한 노드 수
 * 3. 임계 경로(critical path): 가장 긴 실행 사슬 — 파이프라인 지연의 하한
 *
 * 사이클(cyclic 엣지 포함 임의의 되돌아가는 엣지)은 DFS back edge로 분류해
 * 계층 계산에서 제외하고 별도로 표기한다. No React, no DOM.
 */

export interface CascadeNodeInput {
  id: string
  label: string
  kind: string
}

export interface CascadeEdgeInput {
  id: string
  source: string
  target: string
  kind: string
}

export interface CascadeLayoutNode {
  id: string
  label: string
  kind: string
  layer: number
  indexInLayer: number
  layerSize: number
  onCriticalPath: boolean
}

export interface CascadeLayoutEdge {
  id: string
  source: string
  target: string
  kind: string
  /** DFS back edge (사이클을 만드는 되돌아가는 간선) */
  isBack: boolean
  onCriticalPath: boolean
}

export interface CascadeStats {
  nodeCount: number
  layerCount: number
  maxParallelWidth: number
  criticalPathLength: number
  backEdgeCount: number
}

export interface CascadeLayout {
  nodes: CascadeLayoutNode[]
  edges: CascadeLayoutEdge[]
  /** layer 순서대로, 각 layer 안에서는 표시 순서대로 정렬된 노드 id */
  layers: string[][]
  stats: CascadeStats
}

export function buildCascadeLayout(
  nodeInputs: CascadeNodeInput[],
  edgeInputs: CascadeEdgeInput[],
): CascadeLayout {
  const nodeIds = nodeInputs.map((node) => node.id)
  const nodeIdSet = new Set(nodeIds)
  const nodeOrder = new Map<string, number>()
  nodeIds.forEach((id, index) => nodeOrder.set(id, index))

  // 양 끝이 존재하는 엣지만 사용한다. self-loop은 항상 back으로 분류.
  const edges = edgeInputs.filter((edge) => nodeIdSet.has(edge.source) && nodeIdSet.has(edge.target))

  const outAdjacency = new Map<string, CascadeEdgeInput[]>()
  for (const id of nodeIds) outAdjacency.set(id, [])
  for (const edge of edges) outAdjacency.get(edge.source)!.push(edge)

  // ---------------------------------------------------------------------------
  // 1) Back edge 분류 — 반복 DFS (white/gray/black)
  // ---------------------------------------------------------------------------
  const WHITE = 0
  const GRAY = 1
  const BLACK = 2
  const color = new Map<string, number>()
  for (const id of nodeIds) color.set(id, WHITE)
  const backEdgeIds = new Set<string>()

  for (const rootId of nodeIds) {
    if (color.get(rootId) !== WHITE) continue
    const stack: Array<{ id: string; edgeIndex: number }> = [{ id: rootId, edgeIndex: 0 }]
    color.set(rootId, GRAY)
    while (stack.length > 0) {
      const frame = stack[stack.length - 1]
      const outs = outAdjacency.get(frame.id)!
      if (frame.edgeIndex >= outs.length) {
        color.set(frame.id, BLACK)
        stack.pop()
        continue
      }
      const edge = outs[frame.edgeIndex]
      frame.edgeIndex += 1
      if (edge.source === edge.target) {
        backEdgeIds.add(edge.id)
        continue
      }
      const targetColor = color.get(edge.target)
      if (targetColor === GRAY) {
        backEdgeIds.add(edge.id)
      } else if (targetColor === WHITE) {
        color.set(edge.target, GRAY)
        stack.push({ id: edge.target, edgeIndex: 0 })
      }
    }
  }

  const forwardEdges = edges.filter((edge) => !backEdgeIds.has(edge.id))

  // ---------------------------------------------------------------------------
  // 2) Longest-path layering (Kahn 위상 순서 위에서)
  // ---------------------------------------------------------------------------
  const inDegree = new Map<string, number>()
  const forwardOut = new Map<string, CascadeEdgeInput[]>()
  const forwardIn = new Map<string, CascadeEdgeInput[]>()
  for (const id of nodeIds) {
    inDegree.set(id, 0)
    forwardOut.set(id, [])
    forwardIn.set(id, [])
  }
  for (const edge of forwardEdges) {
    inDegree.set(edge.target, inDegree.get(edge.target)! + 1)
    forwardOut.get(edge.source)!.push(edge)
    forwardIn.get(edge.target)!.push(edge)
  }

  const layerOf = new Map<string, number>()
  const queue: string[] = nodeIds.filter((id) => inDegree.get(id) === 0)
  for (const id of queue) layerOf.set(id, 0)
  const topoOrder: string[] = []

  let cursor = 0
  while (cursor < queue.length) {
    const id = queue[cursor]
    cursor += 1
    topoOrder.push(id)
    for (const edge of forwardOut.get(id)!) {
      const candidate = layerOf.get(id)! + 1
      const existing = layerOf.get(edge.target)
      if (existing === undefined || candidate > existing) {
        layerOf.set(edge.target, candidate)
      }
      const nextDegree = inDegree.get(edge.target)! - 1
      inDegree.set(edge.target, nextDegree)
      if (nextDegree === 0) queue.push(edge.target)
    }
  }
  // back edge 제거 후 DAG이므로 전부 처리되지만, 방어적으로 잔여 노드는 layer 0.
  for (const id of nodeIds) {
    if (!layerOf.has(id)) layerOf.set(id, 0)
  }

  // ---------------------------------------------------------------------------
  // 3) 임계 경로 — 위상 순서 DP
  // ---------------------------------------------------------------------------
  const chainLength = new Map<string, number>()
  const chainParent = new Map<string, { nodeId: string; edgeId: string } | null>()
  for (const id of nodeIds) {
    chainLength.set(id, 1)
    chainParent.set(id, null)
  }
  for (const id of topoOrder) {
    for (const edge of forwardIn.get(id)!) {
      const candidate = chainLength.get(edge.source)! + 1
      const existing = chainLength.get(id)!
      const better = candidate > existing
        || (candidate === existing && chainParent.get(id) === null)
      if (better && candidate >= existing) {
        chainLength.set(id, candidate)
        chainParent.set(id, { nodeId: edge.source, edgeId: edge.id })
      }
    }
  }

  let criticalTail: string | null = null
  for (const id of nodeIds) {
    if (criticalTail === null || chainLength.get(id)! > chainLength.get(criticalTail)!) {
      criticalTail = id
    }
  }

  const criticalNodeIds = new Set<string>()
  const criticalEdgeIds = new Set<string>()
  let walker = criticalTail
  while (walker) {
    criticalNodeIds.add(walker)
    const parent = chainParent.get(walker) ?? null
    if (!parent) break
    criticalEdgeIds.add(parent.edgeId)
    walker = parent.nodeId
  }

  // ---------------------------------------------------------------------------
  // 4) 계층 묶음 + barycenter 정렬 (교차 최소화 1패스)
  // ---------------------------------------------------------------------------
  const layerCount = nodeIds.length > 0
    ? Math.max(...nodeIds.map((id) => layerOf.get(id)!)) + 1
    : 0
  const layers: string[][] = Array.from({ length: layerCount }, () => [])
  for (const id of nodeIds) layers[layerOf.get(id)!].push(id)

  const normalizedPosition = new Map<string, number>()
  for (let layerIndex = 0; layerIndex < layers.length; layerIndex++) {
    const layer = layers[layerIndex]
    if (layerIndex > 0) {
      const barycenter = (id: string): number => {
        const preds = forwardIn.get(id)!
          .map((edge) => normalizedPosition.get(edge.source))
          .filter((value): value is number => value !== undefined)
        if (preds.length === 0) return 0.5
        return preds.reduce((sum, value) => sum + value, 0) / preds.length
      }
      layer.sort((a, b) => {
        const diff = barycenter(a) - barycenter(b)
        if (Math.abs(diff) > 1e-9) return diff
        return nodeOrder.get(a)! - nodeOrder.get(b)!
      })
    }
    layer.forEach((id, index) => {
      normalizedPosition.set(id, layer.length <= 1 ? 0.5 : index / (layer.length - 1))
    })
  }

  const indexInLayer = new Map<string, number>()
  for (const layer of layers) {
    layer.forEach((id, index) => indexInLayer.set(id, index))
  }

  const layoutNodes: CascadeLayoutNode[] = nodeInputs.map((node) => ({
    id: node.id,
    label: node.label,
    kind: node.kind,
    layer: layerOf.get(node.id)!,
    indexInLayer: indexInLayer.get(node.id)!,
    layerSize: layers[layerOf.get(node.id)!].length,
    onCriticalPath: criticalNodeIds.has(node.id),
  }))

  const layoutEdges: CascadeLayoutEdge[] = edges.map((edge) => ({
    id: edge.id,
    source: edge.source,
    target: edge.target,
    kind: edge.kind,
    isBack: backEdgeIds.has(edge.id),
    onCriticalPath: criticalEdgeIds.has(edge.id),
  }))

  return {
    nodes: layoutNodes,
    edges: layoutEdges,
    layers,
    stats: {
      nodeCount: nodeIds.length,
      layerCount,
      maxParallelWidth: layers.reduce((max, layer) => Math.max(max, layer.length), 0),
      criticalPathLength: criticalTail ? chainLength.get(criticalTail)! : 0,
      backEdgeCount: backEdgeIds.size,
    },
  }
}

/** 선택 노드의 상류(ancestor) 집합 — forward edge 역방향 BFS */
export function collectCascadeUpstream(
  selectedId: string,
  edges: CascadeLayoutEdge[],
): Set<string> {
  const reverseAdjacency = new Map<string, string[]>()
  for (const edge of edges) {
    if (edge.isBack) continue
    const list = reverseAdjacency.get(edge.target)
    if (list) {
      list.push(edge.source)
    } else {
      reverseAdjacency.set(edge.target, [edge.source])
    }
  }
  const visited = new Set<string>([selectedId])
  const queue = [selectedId]
  let cursor = 0
  while (cursor < queue.length) {
    const id = queue[cursor]
    cursor += 1
    for (const parent of reverseAdjacency.get(id) ?? []) {
      if (!visited.has(parent)) {
        visited.add(parent)
        queue.push(parent)
      }
    }
  }
  return visited
}

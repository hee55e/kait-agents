import type { Edge, Node } from '@xyflow/react'
import type { AwaitDependency, EdgeData, NodeData, NodeMeta } from '../../stores/graphStore'

export const DEFAULT_LLM_USER_PROMPT = '${input}'

export type ExpressionCatalogCategory = 'core' | 'await' | 'node'

export interface ExpressionCatalogItem {
  pattern: string
  description: string
  category: ExpressionCatalogCategory
  display?: string
  nodeType?: string
}

export interface BuildLLMExpressionCatalogParams {
  targetNodeId: string
  nodes: Node<NodeData>[]
  edges: Edge<EdgeData>[]
  nodeMetaMap: Record<string, NodeMeta>
  awaitDependencyMap: Record<string, AwaitDependency[]>
}

export interface ExpressionContextMaps {
  nodeLabelMap: Record<string, string>
  nodeTypeMap: Record<string, string | undefined>
  awaitLabelMap: Record<string, string>
}

const BASE_LLM_EXPRESSION_CATALOG: ExpressionCatalogItem[] = [
  { pattern: '${input}', description: 'Default input from previous node', category: 'core', display: '${input}' },
  { pattern: '${input:multimodal}', description: 'Previous node input in multimodal (UCF) format', category: 'core', display: '${input:multimodal}' },
  { pattern: '${user_input}', description: 'Initial user input', category: 'core', display: '${user_input}' },
  { pattern: '${user_input:multimodal}', description: 'Initial user input in multimodal (UCF) format', category: 'core', display: '${user_input:multimodal}' },
  { pattern: '${await}', description: 'All outputs from await dependencies', category: 'core', display: '${await}' },
  { pattern: '${await:multimodal}', description: 'All await outputs in multimodal (UCF) format', category: 'core', display: '${await:multimodal}' },
  { pattern: '${step}', description: 'Current execution step number', category: 'core', display: '${step}' },
]

const dedupeExpressionCatalogItems = (items: ExpressionCatalogItem[]): ExpressionCatalogItem[] => {
  const seen = new Set<string>()
  const unique: ExpressionCatalogItem[] = []
  items.forEach((item) => {
    if (seen.has(item.pattern)) return
    seen.add(item.pattern)
    unique.push(item)
  })
  return unique
}

export const getCatalogChipClassName = (item: ExpressionCatalogItem): string => {
  if (item.category === 'core') return 'expression-token-chip expression-token-chip--input'
  if (item.category === 'await') return 'expression-token-chip expression-token-chip--await'

  const normalizedNodeType = String(item.nodeType || '').toLowerCase()
  if (normalizedNodeType.includes('llm')) return 'expression-token-chip expression-token-chip--input'
  if (normalizedNodeType.includes('tool')) return 'expression-token-chip expression-token-chip--tool'
  if (normalizedNodeType.includes('script')) return 'expression-token-chip expression-token-chip--script'
  if (normalizedNodeType.includes('merge')) return 'expression-token-chip expression-token-chip--merge'
  if (normalizedNodeType.includes('input')) return 'expression-token-chip expression-token-chip--user'
  if (normalizedNodeType.includes('output')) return 'expression-token-chip expression-token-chip--io'
  if (normalizedNodeType.includes('api')) return 'expression-token-chip expression-token-chip--api'
  if (normalizedNodeType.includes('hitl')) return 'expression-token-chip expression-token-chip--await'
  if (normalizedNodeType.includes('subgraph')) return 'expression-token-chip expression-token-chip--input'
  return 'expression-token-chip expression-token-chip--node'
}

export const buildLLMExpressionCatalog = ({
  targetNodeId,
  nodes,
  edges,
  nodeMetaMap,
  awaitDependencyMap,
}: BuildLLMExpressionCatalogParams): ExpressionCatalogItem[] => {
  const items: ExpressionCatalogItem[] = [...BASE_LLM_EXPRESSION_CATALOG]
  const awaitDeps = awaitDependencyMap[targetNodeId] || []

  awaitDeps.forEach((dep) => {
    const label = dep.label || nodeMetaMap[dep.nodeId]?.label || dep.nodeId
    const depNodeType = dep.nodeType || nodeMetaMap[dep.nodeId]?.nodeType
    items.push({
      pattern: '${await.' + dep.nodeId + '}',
      description: `Output from await dependency node "${label}"`,
      category: 'await',
      display: `${label} · await`,
      nodeType: depNodeType,
    })
    items.push({
      pattern: '${await.' + dep.nodeId + ':multimodal}',
      description: `Multimodal output from await dependency node "${label}"`,
      category: 'await',
      display: `${label} · await multimodal`,
      nodeType: depNodeType,
    })
  })

  const incomingEdgeTypeMap = new Map<string, string[]>()
  edges.forEach((edge) => {
    if (edge.target !== targetNodeId || !edge.source) return
    const edgeType = String((edge.data as EdgeData | undefined)?.edgeType || 'linear')
    if (!incomingEdgeTypeMap.has(edge.source)) {
      incomingEdgeTypeMap.set(edge.source, [edgeType])
      return
    }
    incomingEdgeTypeMap.get(edge.source)!.push(edgeType)
  })

  const sortedNodes = [...nodes]
    .filter((node) => node.id !== targetNodeId)
    .sort((a, b) => {
      const labelA = nodeMetaMap[a.id]?.label || String((a.data as NodeData | undefined)?.label || a.id)
      const labelB = nodeMetaMap[b.id]?.label || String((b.data as NodeData | undefined)?.label || b.id)
      return labelA.localeCompare(labelB, 'en')
    })

  sortedNodes.forEach((node) => {
    const referenceNodeId = node.id
    const label = nodeMetaMap[referenceNodeId]?.label || String((node.data as NodeData | undefined)?.label || referenceNodeId)
    const referenceNodeType = nodeMetaMap[referenceNodeId]?.nodeType || String((node.data as NodeData | undefined)?.nodeType || '')
    const incomingTypes = incomingEdgeTypeMap.get(referenceNodeId)
    const relation = incomingTypes && incomingTypes.length > 0
      ? `Directly connected (${Array.from(new Set(incomingTypes)).join(', ')})`
      : 'Graph node reference'

    items.push({
      pattern: '${' + referenceNodeId + '}',
      description: `All output from "${label}" - ${relation}`,
      category: 'node',
      display: `${label} · all`,
      nodeType: referenceNodeType,
    })
    items.push({
      pattern: '${' + referenceNodeId + '.field}',
      description: `Specific field from "${label}" output - ${relation}`,
      category: 'node',
      display: `${label} · field`,
      nodeType: referenceNodeType,
    })
    items.push({
      pattern: '${' + referenceNodeId + ':multimodal}',
      description: `Multimodal output from "${label}" - ${relation}`,
      category: 'node',
      display: `${label} · multimodal`,
      nodeType: referenceNodeType,
    })
  })

  return dedupeExpressionCatalogItems(items)
}

export const buildExpressionContextMaps = ({
  targetNodeId,
  nodes,
  nodeMetaMap,
  awaitDependencyMap,
}: Omit<BuildLLMExpressionCatalogParams, 'edges'>): ExpressionContextMaps => {
  const nodeLabelMap: Record<string, string> = {}
  const nodeTypeMap: Record<string, string | undefined> = {}

  nodes.forEach((node) => {
    const fallbackLabel = String((node.data as NodeData | undefined)?.label || node.id)
    const fallbackNodeType = String((node.data as NodeData | undefined)?.nodeType || '')
    nodeLabelMap[node.id] = nodeMetaMap[node.id]?.label || fallbackLabel
    nodeTypeMap[node.id] = nodeMetaMap[node.id]?.nodeType || fallbackNodeType || undefined
  })

  const awaitLabelMap: Record<string, string> = {}
  const deps = awaitDependencyMap[targetNodeId] || []
  deps.forEach((dep) => {
    const fallback = nodeLabelMap[dep.nodeId] || dep.nodeId
    awaitLabelMap[dep.nodeId] = dep.label || fallback
  })

  return { nodeLabelMap, nodeTypeMap, awaitLabelMap }
}

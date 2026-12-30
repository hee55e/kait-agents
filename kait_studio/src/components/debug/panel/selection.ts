import type { Trace, TraceNode } from '../trace'

interface ResolveEffectiveSelectedTraceIdArgs {
  autoFollow: boolean
  selectedTraceId: string | null
  traces: readonly Pick<Trace, 'id'>[]
}

export function resolveEffectiveSelectedTraceId({
  autoFollow,
  selectedTraceId,
  traces,
}: ResolveEffectiveSelectedTraceIdArgs): string | null {
  if (!autoFollow) return selectedTraceId
  return traces[traces.length - 1]?.id || null
}

export function resolveSelectedNodeById(
  selectedNodeId: string | null,
  selectedTrace: Trace | null
): TraceNode | null {
  if (!selectedNodeId) return null
  if (!selectedTrace) return null

  return selectedTrace.nodes.find((node) => node.id === selectedNodeId) || null
}

export function syncSelectedNode(
  selectedNode: TraceNode | null,
  selectedTrace: Trace | null
): TraceNode | null {
  if (!selectedNode) return null
  if (!selectedTrace) return null

  return selectedTrace.nodes.find((node) => node.id === selectedNode.id) || null
}

import { getTraceNodeActionLabel } from '../../trace/toolAction'
import type { TraceNode } from '../model/types'

interface NodeHeaderProps {
  node: TraceNode
  onClear: () => void
}

export default function NodeHeader({ node, onClear }: NodeHeaderProps) {
  const actionLabel = getTraceNodeActionLabel(node)

  return (
    <div className="debug-inspector-header">
      <div>
        <div className="flex items-center gap-2">
          <h3 className="debug-inspector-title">{node.name}</h3>
          {actionLabel && (
            <span className="debug-badge debug-badge--action" title="Tool action">
              {actionLabel}
            </span>
          )}
          {node.realNodeId && (
            <span className="debug-badge debug-badge--info text-xs font-mono" title="Backend Node ID">
              {node.realNodeId}
            </span>
          )}
          {node.model && (
            <span className="debug-badge debug-badge--purple" title="LLM Model">
              {node.model}
            </span>
          )}
          {node.provider && (
            <span className="debug-badge debug-badge--info">
              {node.provider}
            </span>
          )}
          {node.interrupted && (
            <span className="debug-badge debug-badge--warning">
              interrupted
            </span>
          )}
          {!node.success && !node.interrupted && (
            <span className="debug-badge debug-badge--error">
              failed
            </span>
          )}
        </div>
        <div className="flex items-center gap-2 mt-0.5">
          <p className="debug-inspector-subtitle">{node.type}</p>
          {actionLabel && (
            <span className="debug-inspector-subtitle debug-inspector-action">· {actionLabel}</span>
          )}
          {node.component && (
            <span className="debug-inspector-subtitle debug-inspector-component">· {node.component}</span>
          )}
        </div>
      </div>
      <button
        type="button"
        onClick={onClear}
        className="debug-inspector-clear"
      >
        Clear
      </button>
    </div>
  )
}

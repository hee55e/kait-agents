import { getTraceNodeActionLabel } from '../../trace/toolAction'
import type { TraceNode } from '../model/types'

interface NodeSelectionListProps {
  nodes: TraceNode[]
  onSelectNode: (node: TraceNode) => void
}

export default function NodeSelectionList({ nodes, onSelectNode }: NodeSelectionListProps) {
  return (
    <div className="debug-inspector">
      <p className="debug-node-type mb-3">
        Select a node to inspect its input/output
      </p>
      <div className="debug-node-list">
        {nodes.map((node, idx) => {
          const actionLabel = getTraceNodeActionLabel(node)
          return (
            <button
              key={node.id}
              type="button"
              onClick={() => onSelectNode(node)}
              className="debug-node-list-item"
            >
              <span className="debug-node-list-item-index">#{idx + 1}</span>
              <span className="debug-node-list-item-main">
                <span className="debug-node-list-item-name">{node.name}</span>
                {actionLabel ? <span className="debug-node-list-item-action">{actionLabel}</span> : null}
              </span>
              <span className="debug-node-list-item-type">({node.type})</span>
            </button>
          )
        })}
      </div>
    </div>
  )
}

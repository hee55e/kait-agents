import NodeHeader from './components/NodeHeader'
import NodeInspectorSections from './components/NodeInspectorSections'
import NodeSelectionList from './components/NodeSelectionList'
import { useExpandedSections } from './hooks/useExpandedSections'
import type { NodeInspectorProps } from './model/types'

/**
 * Node Inspector
 *
 * 노드별 입출력 상세 Info 표시
 * blocks 기반 스트리밍 데이터와 연동
 */
function NodeInspector({ trace, selectedNode, onSelectNode }: NodeInspectorProps) {
  const { expandedSections, toggleSection } = useExpandedSections()

  if (!trace?.nodes?.length) {
    return (
      <div className="debug-empty-state">
        No execution data available
      </div>
    )
  }

  if (!selectedNode) {
    return (
      <NodeSelectionList
        nodes={trace.nodes}
        onSelectNode={(node) => onSelectNode(node)}
      />
    )
  }

  return (
    <div className="debug-inspector">
      <NodeHeader node={selectedNode} onClear={() => onSelectNode(null)} />
      <NodeInspectorSections
        node={selectedNode}
        expandedSections={expandedSections}
        onToggleSection={toggleSection}
      />
    </div>
  )
}

export default NodeInspector

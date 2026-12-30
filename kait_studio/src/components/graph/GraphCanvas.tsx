
import React, { memo } from 'react'
import { ReactFlowProvider } from '@xyflow/react'
import GraphEditor from './GraphEditor'
import {
  LLMNode,
  ProcessorNode,
  ToolNode,
  NoteNode,
} from '../nodes'
import {
  APINode,
  HITLNode,
  InputNode,
  MergeNode,
  OutputNode,
  SandboxNode,
  ScriptNode,
  SubGraphNode,
} from '../nodes/LogicNodes'
import GlassEdge from '../edges/GlassEdge'

/**
 * GraphCanvas Wrapper
 * 
 * Responsibilities:
 * 1. Define Static Configuration (Node types, Edge types)
 * 2. Provide ReactFlow Context (ReactFlowProvider)
 * 3. Render the GraphEditor
 * 
 * This separation ensures that configuration objects are absolutely stable
 * and isolated from the editor's render cycle.
 */

interface GraphCanvasProps {
  isActive?: boolean
  aiOverride?: {
    ai_instance_id?: string
    name?: string
    cognitive_pipeline?: unknown
    [key: string]: unknown
  } | null
}

// Define types outside component to guarantee stability

const NODE_TYPES_DEF = {
  llmNode: LLMNode,
  toolNode: ToolNode,
  noteNode: NoteNode,
  processorNode: ProcessorNode,
  scriptNode: ScriptNode,
  sandboxNode: SandboxNode,
  hitlNode: HITLNode,
  mergeNode: MergeNode,
  apiNode: APINode,
  subgraphNode: SubGraphNode,
  inputNode: InputNode,
  outputNode: OutputNode,
  // Fallback: SignalFlow에서 오염된 'chip' 타입 처리
  chip: ProcessorNode,
  // Fallback: Timeline에서 오염된 'timeBar' 타입 처리
  timeBar: ProcessorNode,
}

const EDGE_TYPES_DEF = {
  glass: GlassEdge,
  default: GlassEdge,
  smoothstep: GlassEdge,
  // Fallback: SignalFlow에서 오염된 'wire' 타입 처리
  wire: GlassEdge,
}

const DEFAULT_EDGE_OPTIONS = {
  type: 'glass',
  animated: true,
}

const PRO_OPTIONS = {
  hideAttribution: true,
}

function GraphCanvas(props: GraphCanvasProps) {
  const nodeTypes = React.useMemo(() => NODE_TYPES_DEF, [])
  const edgeTypes = React.useMemo(() => EDGE_TYPES_DEF, [])
  const defaultEdgeOptions = React.useMemo(() => DEFAULT_EDGE_OPTIONS, [])
  const proOptions = React.useMemo(() => PRO_OPTIONS, [])

  return (
    <ReactFlowProvider>
      <GraphEditor
        {...props}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        defaultEdgeOptions={defaultEdgeOptions}
        proOptions={proOptions}
      />
    </ReactFlowProvider>
  )
}

export default memo(GraphCanvas)

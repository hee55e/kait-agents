import type {
  CognitiveState,
  ErrorInfo,
  Trace,
  TraceNode,
  TraceNodeChild,
  TraceNodeMetadata,
} from '../../trace'

export type {
  CognitiveState,
  ErrorInfo,
  Trace,
  TraceNode,
  TraceNodeChild,
  TraceNodeMetadata,
}

export interface NodeInspectorProps {
  trace: Trace | null
  selectedNode: TraceNode | null
  onSelectNode: (node: TraceNode | null) => void
}

export interface ExpandedSections {
  input: boolean
  output: boolean
  thinking: boolean
  cognitive: boolean
  metadata: boolean
  error: boolean
}

export type InspectorSectionKey = keyof ExpandedSections

export const INITIAL_EXPANDED_SECTIONS: ExpandedSections = {
  input: true,
  output: true,
  thinking: true,
  cognitive: true,
  metadata: false,
  error: true,
}

export interface MultimodalItem {
  type?: string
  text?: string
  image_url?: string | { url?: string }
  [key: string]: unknown
}

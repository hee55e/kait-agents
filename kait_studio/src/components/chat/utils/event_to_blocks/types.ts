import type { ChatBlock } from '../messageHelpers'
import type {
  ArtifactData,
  SSEEvent,
  SSEEventData,
  VisualBlockData,
} from '../../contracts/sse'

export type { ArtifactData, SSEEvent, SSEEventData, VisualBlockData }

export type StreamingStatus =
  | 'thinking'
  | 'processing'
  | 'tool_calling'
  | 'generating'
  | 'complete'
  | 'error'
  | null

export interface ProcessEventMeta {
  reset?: boolean
  finished?: boolean
  processorName?: string
  toolName?: string
  streaming?: boolean
  visualBlock?: VisualBlockData
  artifact?: ArtifactData
  isUpdate?: boolean
  error?: string
  groupId?: string
  nodeId?: string
  detectedEdgeType?: string
  [key: string]: unknown
}

export type ToolSlotMode = 'default' | 'template' | 'off'
export type ToolSlotKey = 'tool_call' | 'skeleton' | 'tool_output'

export interface ToolSlotConfig {
  mode?: ToolSlotMode
  template_id?: string
  style_preset_id?: string
}

export interface ToolSlotConfigMap {
  tool_call?: ToolSlotConfig
  skeleton?: ToolSlotConfig
  tool_output?: ToolSlotConfig
}

export interface ProcessEventOptions {
  resolveToolSlotConfig?: (toolName: string) => ToolSlotConfigMap | null
  lastEdgeType?: string
}

export interface ProcessEventResult {
  blocks: ChatBlock[]
  status: StreamingStatus
  meta: ProcessEventMeta | null
}

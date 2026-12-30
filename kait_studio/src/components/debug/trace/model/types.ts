export interface CognitiveState {
  primary_intent?: string
  confidence?: number
  history_stretching_factor?: number
  primed_tools?: string[]
  temporal_keywords?: string[]
  [key: string]: unknown
}

export interface Block {
  type: string
  processorName?: string
  processorType?: string
  sequence?: number
  step?: number
  completed?: boolean
  interrupted?: boolean
  awaitingInput?: boolean
  executionTime?: number
  tokens?: number
  timestamp?: string
  prompt?: string
  input_type?: string
  choices?: string[]
  content?: string
  toolName?: string
  arguments?: Record<string, unknown>
  callId?: string
  result?: unknown
  outputType?: string
  savedImages?: string[]
  savedVideos?: string[]
  savedAudios?: string[]
  provider?: string
  data?: unknown
  statusMessage?: string
  component?: string
  title?: string
  toolCallId?: string
  cognitiveState?: CognitiveState
  errorType?: string
  traceback?: string
  nodeId?: string
  groupId?: string
  model?: string
  source?: string
  target?: string
  status?: string
  expectedNodes?: string[]
  slots?: Array<{ nodeId?: string; title?: string; status?: string; blocks?: Block[] }>
  [key: string]: unknown
}

export interface Message {
  role: 'user' | 'assistant' | 'system'
  content?: string
  blocks?: Block[]
  timestamp?: string
  isStreaming?: boolean
  metadata?: Record<string, unknown>
  processor_pipeline?: Array<Record<string, unknown>>
}

export interface TraceNodeChild {
  id: string
  type: string
  content?: string
  [key: string]: unknown
}

export interface TraceNodeMetadata {
  timestamp?: string
  sequence?: number
  step?: number
  prompt?: string
  input_type?: string
  choices?: string[]
  toolCallId?: string
  nodeId?: string
  groupId?: string
  model?: string
  source?: string
  target?: string
  status?: string
  toolAction?: string
  toolActionLabel?: string
  toolActionSource?: string
  expectedNodes?: string[]
  [key: string]: unknown
}

export interface ErrorInfo {
  message?: string
  errorType?: string
  traceback?: string
  nodeId?: string
}

export interface TraceNode {
  id: string
  name: string
  type: string
  step?: number
  duration: number
  tokens?: number
  success: boolean
  interrupted?: boolean
  awaitingInput?: boolean
  input: unknown
  output: unknown
  metadata: TraceNodeMetadata
  children: TraceNodeChild[]
  callId?: string
  outputType?: string
  savedImages?: string[]
  savedVideos?: string[]
  savedAudios?: string[]
  provider?: string
  statusMessage?: string
  component?: string
  cognitiveState?: CognitiveState
  error?: ErrorInfo
  realNodeId?: string
  model?: string
}

export interface Trace {
  id: string
  messageIdx: number
  timestamp: string
  nodes: TraceNode[]
  success: boolean
  totalDuration: number
  isStreaming?: boolean
}

export type ViewMode = 'graph' | 'sequence'

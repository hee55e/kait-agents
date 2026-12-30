export type BrowserActionKind =
  | 'discover'
  | 'start'
  | 'open'
  | 'status'
  | 'tabs'
  | 'stop'
  | 'snapshot'
  | 'extract'
  | 'navigate'
  | 'get_state'
  | 'screenshot'
  | 'overview'
  | 'download'
  | 'act'
  | 'command'
  | 'network'
  | 'storage'
  | 'record'
  | 'grid_snapshot'
  | 'asset_capture'
  | 'unknown'

export type BrowserInteractionKind =
  | 'click'
  | 'double_click'
  | 'hover'
  | 'check'
  | 'uncheck'
  | 'type'
  | 'fill'
  | 'key'
  | 'press'
  | 'select'
  | 'wait'
  | 'navigate'
  | 'screenshot'
  | 'scroll'
  | 'scrollIntoView'
  | 'tab_new'
  | 'tab_close'
  | 'tab_select'
  | 'dialog_accept'
  | 'dialog_dismiss'
  | 'upload'
  | 'resize'
  | 'go_back'
  | 'go_forward'
  | 'reload'
  | 'execute'
  | 'evaluate'
  | 'mousemove'
  | 'mousedown'
  | 'mouseup'
  | 'mousewheel'
  | 'keydown'
  | 'keyup'
  | 'drag_and_drop'
  | 'route'
  | 'unroute'
  | 'list'
  | 'get'
  | 'set'
  | 'delete'
  | 'clear'
  | 'video'
  | 'trace'
  | 'save_at_point'
  | 'capture_region'
  | 'click_and_collect_download'
  | 'select_copy_to_asset'
  | 'visible_media'
  | 'cards'
  | 'text_excerpt'
  | 'text'
  | 'visible_text'
  | 'markdown'
  | 'content'
  | 'latest_text_result'
  | 'latest_result'
  | 'latest_generated_assets'
  | string

export type BrowserSegmentStatus = 'running' | 'done' | 'warning' | 'error' | 'interrupted'

export interface BrowserToolBlock {
  toolName?: string
  status?: 'generating' | 'running' | 'completed' | 'error' | string
  completed?: boolean
  result?: unknown
  arguments?: Record<string, unknown>
  toolArgs?: Record<string, unknown>
  outputType?: string
  startTime?: number
  timestamp?: string
  [key: string]: unknown
}

export interface BrowserPageState {
  title?: string
  url?: string
  domain?: string
  targetId?: string
  textExcerpt?: string
  textLength?: number
  ready?: boolean
  changed?: boolean
  settled?: boolean
  isLoading?: boolean
}

export interface BrowserEvidence {
  id: string
  kind:
    | 'screenshot'
    | 'image'
    | 'asset'
    | 'download'
    | 'extract'
    | 'snapshot'
    | 'tabs'
    | 'grid'
    | 'recording'
    | 'page_state'
    | 'text'
  label: string
  detail?: string
  url?: string
  path?: string
  mimeType?: string
  width?: number
  height?: number
  sourceUrl?: string
  sourceTitle?: string
  count?: number
  items?: string[]
}

export interface BrowserTimelineAction {
  id: string
  action: BrowserActionKind
  kind?: BrowserInteractionKind
  verb: string
  target?: string
  summary?: string
  meta: string[]
  page?: BrowserPageState
  status: BrowserSegmentStatus
}

export interface BrowserActionViewModel {
  toolLabel: string
  status: BrowserSegmentStatus
  statusLabel: string
  action: BrowserActionKind
  kind?: BrowserInteractionKind
  title: string
  subtitle?: string
  domain?: string
  page?: BrowserPageState
  targetLabel?: string
  requestSummary?: string
  summarySignals: string[]
  evidence: BrowserEvidence[]
  timeline: BrowserTimelineAction[]
  details: Array<{ label: string; value: string }>
  rawDebug: unknown
  debugJson: string | null
  hasDebug: boolean
  pendingMessage?: string
  errorText?: string
}

import type { Dispatch, RefObject, SetStateAction } from 'react'
import type { ConversationResultDescriptor } from '../../../api/conversationCorpus.contract'
import type { VoiceSLOSummary } from '../../../api/client'
import type { GoalLifecycleProjectionOverride } from '../goalLifecycleProjection'
import type { AttachmentInput } from './helpers/userInputSegments'
import type {
  ChatBlock,
  ContentValue,
  MessageMetadata,
} from '../utils/messageHelpers'
import type { SummaryProgress } from '../utils/sessionCompaction'
import type { RuntimeResidue } from '../utils/streaming/persistence'
import type { TokenGridState } from '../utils/tokenGrid'
import type { TokenSessionState } from '../utils/tokenSession'
import type { AskAnswer, AskQuestion } from '../contracts/sse'
export type { SSEEvent, SSEEventData } from '../contracts/sse'

export interface StreamingPhase {
  phase:
  | 'idle'
  | 'connecting'
  | 'thinking'
  | 'tool_call'
  | 'native_tool'
  | 'writing'
  | 'processing'
  toolName: string | null
  processorName: string | null
  step: number | null
  startTime: number | null
  /** Correlates compaction status only; not a durable invocation identifier. */
  compactionKey?: string | null
  summaryProgress?: SummaryProgress
}

export interface Session {
  session_id: string
  name?: string
  summary?: string
  message_count?: number
  display_message_count?: number
  /** Owner-pinned sessions sort to the top of every session list. */
  is_pinned?: boolean
  pinned_at?: string | null
  created_at?: string
  updated_at?: string
  [key: string]: unknown
}

export interface SteeringHistoryAnnotation {
  input_injection_id: string
  text: string
  state: 'not_applied_terminal'
}
export interface ConversationResultCard {
  /** The persisted row that owns this attachment, not the merged display row. */
  messageId: string
  descriptor: ConversationResultDescriptor
}

export interface ChatMessage {
  /** Exact, single persisted history text part; never synthesized from display blocks. */
  persistedCompareSources?: { messageId: string; markdown: string }[]
  message_id?: string
  message_order?: number | null
  role: 'user' | 'assistant' | 'system'
  content: string | ContentValue
  timestamp: string
  metadata?: MessageMetadata
  blocks?: ChatBlock[] | null
  isStreaming?: boolean
  /**
   * `submitting` is the pre-admission state: the owner's row exists on screen but
   * the backend has not admitted the injection yet. It must not look committed.
   */
  pendingInputState?: 'submitting' | 'accepted' | 'queued' | 'not_applied' | 'unsettled'
  steeringAnnotations?: SteeringHistoryAnnotation[]
  result?: ConversationResultCard
  results?: ConversationResultCard[]
}

export interface HistoryMessage {
  message_id: string
  message_order?: number | null
  sender_type?: 'user' | 'assistant' | 'system' | 'ai' | 'tool' | string
  role?: 'user' | 'assistant' | 'system' | 'ai' | 'tool' | string
  content: ContentValue
  message_metadata?: MessageMetadata
  steering_annotations?: SteeringHistoryAnnotation[] | null
  result?: ConversationResultDescriptor | null
  results?: ConversationResultDescriptor[]
  tool_calls?: Array<Record<string, unknown>> | null
  tool_call_id?: string | null
  timestamp: string
}

export interface HITLRequest {
  checkpoint_id?: string
  /** Backend authority that owns decision resolution (for example graph_checkpoint or recursion_checkpoint). */
  issuer?: string
  execution_id?: string
  interrupt_type?: string
  input_type?: string
  message?: string
  choices?: string[]
  /**
   * ASK question set. Present when interrupt_type is 'question'. The review
   * surface cannot render a question without it, so every projection that
   * builds a HITLRequest has to carry it — dropping it leaves the owner an
   * approval card for a question that has no approve/reject answer.
   */
  questions?: AskQuestion[]
  pending_output?: unknown
  tool_name?: string
  skeleton_args?: Record<string, unknown>
  risk_level?: string
  resume_token?: string
  source_node_id?: string
  continue_node_id?: string
  reject_node_id?: string
  timeout_seconds?: number
  session_id?: string
  status?: string
  status_message?: string
  receivedAt?: string
}

export type Attachment = AttachmentInput

export interface ContentPart {
  type: string
  id?: string
  attachment_id?: string
  file_id?: string
  asset_id?: string
  text?: string
  mime?: string
  mime_type?: string
  data?: string
  filename?: string
  file_name?: string
  url?: string
  file_url?: string
  reference?: string
  image_url?: { url?: string } | string | null
  audio_url?: string
  video_url?: string
}

export interface PendingMessagePayload {
  aiId: string
  sessionId: string | null
  sessionKey?: string
  messagePayload: string | ContentPart[]
  nonMediaAttachments: Attachment[]
  metadata?: MessageMetadata
}

export interface ScopedViewportBinding {
  canvasNodeId?: string
  bindMode?: 'global' | 'pinned'
  targetAiId?: string
  targetAiName?: string
  scopeKey?: string
  ensureBoundViewport?: () => ScopedViewportBinding | null
}

export interface UseChatCoreOptions {
  enableVoice?: boolean
  enableGraphSync?: boolean
  enableSidebarRefresh?: boolean
  enableSlashCommands?: boolean
  enableDebugMode?: boolean
  enableSessionSelector?: boolean
  enableAutoCloseSidebar?: boolean
  scope?: {
    id: string
    initialSessionId?: string | null
    initialSessionKey?: string
    currentAI?: { ai_instance_id: string; [key: string]: unknown } | null
    /**
     * Overrides how external execution streams patch the visible transcript for
     * scoped chat surfaces. Use this only when the scope is itself the real
     * transcript owner, for example a worker chat_session viewport.
     */
    externalTranscriptOwner?: 'auto' | 'chat' | 'activity'
    onSessionSelectionChange?: (selection: { sessionId: string | null; sessionKey: string }) => void
    onSessionIdChange?: (sessionId: string | null) => void
    viewport?: ScopedViewportBinding
  }
}

export interface VoiceChatState {
  isVoiceMode: boolean
  isListening: boolean
  isProcessing: boolean
  isSpeaking: boolean
  isSupported: boolean
  error: string | null
  continuousMode: boolean
  transportMode: 'none' | 'http' | 'websocket'
  voiceSLO: VoiceSLOSummary | null
  liveTranscript: string
  toggleVoiceMode: () => void
  exitVoiceMode: () => void
  toggleListening: () => void
  stopAudioPlayback: () => void
  sendText: (text: string) => void
  interrupt: () => void
}

export interface HITLDecisionParams {
  approved: boolean
  userResponse?: string
  /**
   * ASK answer payload. Kept separate from userResponse because the backend
   * treats userResponse as modified tool input and would execute it.
   */
  answer?: { answers: AskAnswer[] }
}

export interface SessionListLoadOptions {
  background?: boolean
}

export interface UseChatCoreReturn {
  input: string
  setInput: (value: string) => void
  sessionId: string | null
  sessions: Session[]
  sessionsOpen: boolean
  setSessionsOpen: (open: boolean) => void
  loadingSessions: boolean
  loadingMoreSessions: boolean
  refreshingSessions: boolean
  loadingOlderSessionHistory: boolean
  hasMoreOlderSessionHistory: boolean
  requestOlderSessionHistory: () => Promise<void>
  hasMoreSessions: boolean
  debugMode: boolean
  setDebugMode: Dispatch<SetStateAction<boolean>>
  attachments: Attachment[]
  setAttachments: Dispatch<SetStateAction<Attachment[]>>
  snapshotComposerDraft: (nextInput?: string, nextAttachments?: Attachment[]) => void
  liveViewportAttachment: Attachment | null
  toggleLiveViewportAttachmentEnabled: () => void
  interruptMode: string
  activeSessionKey: string
  hitlRequest: HITLRequest | null
  hasPendingHitl: boolean
  hitlSubmitting: boolean
  hitlVisible: boolean
  /**
   * Set when an execution stopped while an approval was outstanding. Not
   * actionable — the capability is gone — but the owner still needs to be told
   * the turn is parked rather than finished.
   */
  hitlResidue: RuntimeResidue | null
  voiceSettingsOpen: boolean
  setVoiceSettingsOpen: (open: boolean) => void
  messagesEndRef: RefObject<HTMLDivElement | null>
  scrollContainerRef: RefObject<HTMLDivElement | null>
  handleScroll: () => void
  showScrollToLatest: boolean
  handleScrollToLatest: () => void
  handleOlderHistoryReveal: () => void
  handleScrollSurfaceLayoutShift: () => void
  handleResizeStart: () => void
  handleResizeEnd: () => void

  chatMessages: ChatMessage[]
  chatLoading: boolean
  canStop: boolean
  isDeleteBlocked: boolean
  deletingMessageIds: Record<string, boolean>
  deletingTurnMessageIds: Record<string, boolean>
  streamingPhase: StreamingPhase
  effectiveStreamingPhase: StreamingPhase
  tokenGrid: TokenGridState | null
  tokenSession: TokenSessionState | null
  goalLifecycleOverride: GoalLifecycleProjectionOverride | null
  currentAI: { ai_instance_id: string; [key: string]: unknown } | null
  auth: { isAuthenticated: boolean; userId: string | null | null; [key: string]: unknown }
  editModeEnabled: boolean

  loadSessions: (options?: SessionListLoadOptions) => Promise<void>
  loadMoreSessions: () => Promise<void>
  refreshSessions: () => Promise<void>
  handleSelectSession: (session: Session, options?: { actionLabel?: string | null }) => Promise<void>
  handleNewSession: () => void
  handleDeleteSession: (sessionId: string) => Promise<void>
  handleRenameSession: (sessionId: string, name: string) => Promise<Session | null>
  handleTogglePinSession: (sessionId: string, pinned: boolean) => Promise<Session | null>
  /** Resolve a session id for a draft composer (first selection issues the seed). */
  ensureComposerSessionSeedAsync: () => Promise<string | null>
  currentSession: Session | undefined

  handleSend: (textOverride?: string) => Promise<void>
  handleStop: () => Promise<void>
  handleHitlDecision: (params: HITLDecisionParams) => Promise<void>
  handleInlineHitlDecision: (
    resumeToken: string,
    approved: boolean,
    modifiedArgs?: Record<string, unknown> | null
  ) => Promise<unknown>
  openHitlPrompt: () => void
  closeHitlPrompt: () => void
  toggleInterruptMode: () => void
  handleUpdateMessage: (messageId: string, newContent: string) => Promise<void>
  handleDeleteMessage: (messageId: string) => Promise<void>
  handleDeleteTurn: (messageId: string) => Promise<void>

  voice: VoiceChatState | null
}

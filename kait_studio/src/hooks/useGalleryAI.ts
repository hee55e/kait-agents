/**
 * useGalleryAI - Gallery AI 바인딩 훅
 *
 * Gallery에서 AI Instance를 바인딩하고 Query Mode로 상호작용하는 기능 제공
 *
 * Features:
 * - Ephemeral Session 관리 (자동 Create/재사용)
 * - AI Query 실행 (streamChatEphemeral 사용 - 개인 세션과 동일한 스트리밍 인프라)
 * - Blocks 기반 응답 상태 관리 (Personal 세션과 동일한 구조)
 * - 첨부 파일 지원 (개인 세션과 동일한 base64 형식)
 */
import { useState, useCallback, useRef, useEffect, MutableRefObject } from 'react'
import apiClient from '../api/client'
import { streamChatEphemeral } from '../components/chat/utils/streamChat'
import { useStreamBlocks } from '../components/chat/utils/useStreamBlocks'

// ============================================================
// Types & Interfaces
// ============================================================

/** AI Instance info */
export interface AIInstance {
  ai_instance_id: string
  name?: string
  description?: string
  [key: string]: unknown
}

/** Inline data attachment (base64 encoded) */
export interface InlineDataAttachment {
  type: 'inline_data'
  mime_type: string
  content_base64: string
  filename?: string
}

/** Gallery item attachment (URL-based) */
export interface GalleryItemAttachment {
  url: string
  media_type?: string
  id?: string
  title?: string
  type?: string
  [key: string]: unknown
}

/** Union type for attachments */
export type GalleryAttachment = InlineDataAttachment | GalleryItemAttachment

/** Response block from AI */
export interface ResponseBlock {
  type: string
  content?: string
  timestamp?: string
  [key: string]: unknown
}

/** AI Response status */
export type AIResponseStatus =
  | 'initializing'
  | 'thinking'
  | 'generating'
  | 'tool_calling'
  | 'complete'
  | 'error'
  | 'cancelled'

/** AI Response state */
export interface AIResponse {
  loading: boolean
  blocks: ResponseBlock[]
  status: AIResponseStatus
  cancelled?: boolean
  error?: string
  processorName?: string
  toolName?: string
}

/** Stream event from backend */
export interface StreamEvent {
  event?: string
  type?: string
  data?: unknown
}

/** Stream event result */
export interface StreamEventResult {
  blocks: ResponseBlock[]
  status: AIResponseStatus | null
  meta: {
    reset?: boolean
    processorName?: string
    toolName?: string
    error?: string
  } | null
  skipped?: boolean
}

/** Ephemeral session response from API */
interface EphemeralSessionResponse {
  session_id: string
}

/** Hook return type */
export interface UseGalleryAIReturn {
  // AI 바인딩
  boundAI: AIInstance | null
  queryMode: boolean
  bindAI: (ai: AIInstance) => void
  unbindAI: () => void

  // 쿼리
  queryLoading: boolean
  runQuery: (message: string, attachments?: GalleryAttachment[]) => Promise<void>
  cancelQuery: () => void

  // 응답
  aiResponse: AIResponse | null
  aiResponseExpanded: boolean
  toggleResponseExpanded: () => void
  closeResponse: () => void

  // 세션
  ephemeralSessionId: string | null
}

// ============================================================
// Utility Functions
// ============================================================

/**
 * Check if attachment is already inline data format
 */
function isInlineDataAttachment(
  attachment: GalleryAttachment
): attachment is InlineDataAttachment {
  return (
    attachment.type === 'inline_data' &&
    'content_base64' in attachment &&
    typeof (attachment as InlineDataAttachment).content_base64 === 'string'
  )
}

/**
 * Check if attachment is gallery item format
 */
function isGalleryItemAttachment(
  attachment: GalleryAttachment
): attachment is GalleryItemAttachment {
  return 'url' in attachment && typeof (attachment as GalleryItemAttachment).url === 'string'
}

// ============================================================
// Hook Implementation
// ============================================================

function useGalleryAI(): UseGalleryAIReturn {
  // AI 바인딩 상태
  const [boundAI, setBoundAI] = useState<AIInstance | null>(null)
  const [queryMode, setQueryMode] = useState(false)

  // 세션 상태
  const [ephemeralSessionId, setEphemeralSessionId] = useState<string | null>(null)

  // 응답 상태 (blocks 기반 - Personal 세션과 동일)
  const [aiResponse, setAiResponse] = useState<AIResponse | null>(null)
  const [aiResponseExpanded, setAiResponseExpanded] = useState(false)
  const [queryLoading, setQueryLoading] = useState(false)

  // AbortController ref
  const abortControllerRef = useRef<AbortController | null>(null)

  const queryInFlightRef = useRef(false)
  const {
    blocksRef,
    resetStreamBlocks,
    applyEventToBlocks,
  } = useStreamBlocks() as {
    blocksRef: MutableRefObject<ResponseBlock[]>
    hasStreamingTokensRef: MutableRefObject<boolean>
    resetStreamBlocks: (blocks?: ResponseBlock[]) => void
    applyEventToBlocks: (event: StreamEvent, blocks?: ResponseBlock[]) => StreamEventResult
  }

  // AI 바인딩
  const bindAI = useCallback((ai: AIInstance) => {
    setBoundAI(ai)
    setQueryMode(true)
    // 세션은 첫 쿼리 시 Create
  }, [])

  // AI 바인딩 Clear
  const unbindAI = useCallback(() => {
    // In progress인 쿼리 Cancel
    if (abortControllerRef.current) {
      abortControllerRef.current.abort()
      abortControllerRef.current = null
    }

    setBoundAI(null)
    setQueryMode(false)
    setAiResponse(null)
    setAiResponseExpanded(false)

    // Delete session (백그라운드)
    if (ephemeralSessionId) {
      apiClient.deleteEphemeralSession(ephemeralSessionId).catch(() => { })
      setEphemeralSessionId(null)
    }
  }, [ephemeralSessionId])

  // 쿼리 Cancel
  const cancelQuery = useCallback(() => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort()
      abortControllerRef.current = null
    }
    setQueryLoading(false)
  }, [])

  /**
   * 이벤트 핸들러 - streamChatEphemeral의 onEvent 콜백
   * eventToBlocks 공유 모듈을 사용하여 Personal 세션과 동일한 이벤트 처리
   */
  const handleStreamEvent = useCallback(
    (event: StreamEvent) => {
      const { blocks: newBlocks, status, meta } = applyEventToBlocks(event)

      // status와 meta에 따라 aiResponse 상태 업데이트
      setAiResponse((prev) => {
        const updated: AIResponse = {
          ...(prev || { loading: true, blocks: [], status: 'initializing' }),
          blocks: [...newBlocks],
        }

        // Done/에러 시 loading false
        if (status === 'complete' || status === 'error') {
          updated.loading = false
        } else if (status) {
          updated.loading = true
        }

        // status 업데이트
        if (status) {
          updated.status = status
        }

        // meta Info 반영
        if (meta?.processorName) {
          updated.processorName = meta.processorName
        }
        if (meta?.toolName !== undefined) {
          updated.toolName = meta.toolName
        }
        if (meta?.error) {
          updated.error = meta.error
        }

        return updated
      })
    },
    [applyEventToBlocks, resetStreamBlocks]
  )

  // Query 실행
  const runQuery = useCallback(
    async (message: string, attachments: GalleryAttachment[] = []) => {
      if (!boundAI || !message.trim() || queryInFlightRef.current || queryLoading) return

      queryInFlightRef.current = true
      setQueryLoading(true)
      resetStreamBlocks()
      // status: 'initializing' | 'thinking' | 'generating' | 'tool_calling' | 'complete' | 'error'
      setAiResponse({ loading: true, blocks: [], status: 'initializing' })
      setAiResponseExpanded(false)

      // AbortController Create
      abortControllerRef.current = new AbortController()

      try {
        // 세션이 없으면 Create
        let sessionId = ephemeralSessionId
        if (!sessionId) {
          const session: EphemeralSessionResponse = await apiClient.createGallerySession()
          sessionId = session.session_id
          setEphemeralSessionId(sessionId)
        }

        // Attachment 처리:
        // - 이미 inline_data 형식이면 그대로 사용 (ImageEditModal 등에서 전달)
        // - Gallery 아이템(url 기반)이면 그대로 전달 (백엔드에서 URL 처리)
        let processedAttachments: GalleryAttachment[] = []
        if (attachments.length > 0) {
          processedAttachments = attachments.map((item) => {
            // 이미 inline_data 형식인 경우
            if (isInlineDataAttachment(item)) {
              console.log('[Gallery AI] Using pre-formatted inline_data attachment')
              return item
            }
            // Gallery 아이템인 경우 (URL 기반)
            if (isGalleryItemAttachment(item)) {
              console.log('[Gallery AI] Using URL-based gallery attachment')
              // 백엔드 처리를 위해 필수 필드 보강
              return {
                ...item,
                type: 'image_url', // 백엔드 식별용 명시적 타입
                mime_type: (item as any).mime_type || (item.media_type === 'image' ? 'image/jpeg' : (item.media_type === 'video' ? 'video/mp4' : 'application/octet-stream'))
              } as GalleryItemAttachment
            }
            console.warn('[Gallery AI] Unknown attachment format:', item)
            return null
          }).filter((item): item is GalleryAttachment => item !== null)

          if (processedAttachments.length > 0) {
            console.log(`[Gallery AI] Prepared ${processedAttachments.length} attachments`)
          }
        }

        // 개인 세션과 동일한 스트리밍 인프라 사용
        await streamChatEphemeral(
          boundAI.ai_instance_id,
          message,
          sessionId,
          processedAttachments as any,
          handleStreamEvent,
          abortControllerRef.current.signal
        )
      } catch (err) {
        const error = err as Error
        if (error.name === 'AbortError') {
          setAiResponse({
            loading: false,
            blocks: blocksRef.current,
            status: 'cancelled',
            cancelled: true,
          })
        } else {
          console.error('[Gallery AI] Query error:', error)
          blocksRef.current = [
            ...blocksRef.current,
            { type: 'error', content: error.message, timestamp: new Date().toISOString() },
          ]
          setAiResponse({
            loading: false,
            blocks: blocksRef.current,
            status: 'error',
            error: error.message,
          })
        }
      } finally {
        setQueryLoading(false)
        abortControllerRef.current = null
        queryInFlightRef.current = false
      }
    },
    [boundAI, ephemeralSessionId, queryLoading, handleStreamEvent, resetStreamBlocks, blocksRef]
  )

  // 응답 토글
  const toggleResponseExpanded = useCallback(() => {
    setAiResponseExpanded((prev) => !prev)
  }, [])

  // 응답 Close
  const closeResponse = useCallback(() => {
    setAiResponse(null)
    setAiResponseExpanded(false)
  }, [])

  // 컴포넌트 언마운트 시 정리
  useEffect(() => {
    return () => {
      if (abortControllerRef.current) {
        abortControllerRef.current.abort()
      }
    }
  }, [])

  return {
    // AI 바인딩
    boundAI,
    queryMode,
    bindAI,
    unbindAI,

    // 쿼리
    queryLoading,
    runQuery,
    cancelQuery,

    // 응답
    aiResponse,
    aiResponseExpanded,
    toggleResponseExpanded,
    closeResponse,

    // 세션
    ephemeralSessionId,
  }
}

export default useGalleryAI

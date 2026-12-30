/**
 * useBinding - Binding AI 훅
 *
 * Viewport에서 AI를 "바인딩"하여 빈 칸을 채우는 기능 제공
 *
 * Features:
 * - Viewport Context 자동 수집
 * - boundAI 기반 Fill 요청
 * - 결과 상태 관리
 *
 * Reference: docs/BINDING_AI_ARCHITECTURE.md
 */
import { useState, useCallback, useRef, MutableRefObject } from 'react'
import apiClient, {
    BindingFillRequest,
    BindingFillResponse,
    BindingFocusElement,
    ViewportContextEnvelope,
} from '../api/client'
import { useStreamBlocks } from '../components/chat/utils/useStreamBlocks'
import { extractTextFromBlocks } from '../components/chat/utils/eventToBlocks'
import { ChatBlock } from '../components/chat/utils/messageHelpers'
import { buildViewportContextEnvelope } from '../components/viewport/viewportContext'
import { GalleryAttachment, StreamEvent } from './useGalleryAI'

// ============================================================
// Types & Interfaces
// ============================================================

/** AI Instance for binding (minimal interface) */
export interface BoundAI {
    ai_instance_id: string
    name?: string
    [key: string]: unknown
}

/** Binding request options */
export interface BindingOptions {
    maxTokens?: number
    timeout?: number
}

/** Binding response state */
export interface BindingState {
    loading: boolean
    result: BindingFillResponse | null
    error: string | null
    blocks: ChatBlock[]
}

/** Hook return type */
export interface UseBindingReturn {
    // Binding state
    bindingState: BindingState

    // Core methods
    fill: (
        intent: string,
        viewportId: string,
        viewportType: string,
        state?: Record<string, unknown>,
        focusElement?: BindingFocusElement | null,
        options?: BindingOptions,
        attachments?: GalleryAttachment[],
        viewportContext?: ViewportContextEnvelope | null
    ) => Promise<BindingFillResponse | null>

    // With bound AI
    fillWithAI: (
        intent: string,
        viewportId: string,
        viewportType: string,
        boundAI: BoundAI,
        state?: Record<string, unknown>,
        focusElement?: BindingFocusElement | null,
        options?: BindingOptions,
        attachments?: GalleryAttachment[],
        viewportContext?: ViewportContextEnvelope | null
    ) => Promise<BindingFillResponse | null>

    // Stop
    stop: () => void

    // Reset
    reset: () => void

    // Convenience getters
    isLoading: boolean
    lastPayload: string | null
    lastError: string | null
}

function readGalleryAttachmentText(attachment: GalleryAttachment, key: string): string {
    const value = (attachment as unknown as Record<string, unknown>)[key]
    return typeof value === 'string' ? value.trim() : ''
}

function buildFallbackViewportContextEnvelope(params: {
    viewportId: string
    viewportType: string
    state?: Record<string, unknown>
    focusElement?: BindingFocusElement | null
    attachments?: GalleryAttachment[]
}): ViewportContextEnvelope {
    const attachmentRows = (params.attachments || []).map((attachment, index) => {
        const frozenAttachment = { ...attachment } as Record<string, unknown>
        const sourceId = [
            'attachment_id',
            'id',
            'file_id',
            'asset_id',
            'url',
            'filename',
        ].map((key) => readGalleryAttachmentText(attachment, key)).find(Boolean)
        const label = readGalleryAttachmentText(attachment, 'filename')
            || readGalleryAttachmentText(attachment, 'title')
            || readGalleryAttachmentText(attachment, 'url')
            || `Attachment ${index + 1}`

        return {
            attachment_id: sourceId
                ? `binding-user-attachment:${index + 1}:${sourceId}`
                : `binding-user-attachment:${index + 1}`,
            source_kind: 'user_attachment',
            label,
            enabled: true,
            live: false,
            removable: true,
            attachment: frozenAttachment,
        }
    })

    return buildViewportContextEnvelope({
        profile: 'fill',
        viewport: {
            session_id: params.viewportId,
            slot_type: params.viewportType,
            viewport_id: params.viewportId,
        },
        focusElement: params.focusElement,
        state: params.state,
        attachmentRows,
    }).viewportContext
}

// ============================================================
// Hook Implementation
// ============================================================

export function useBinding(): UseBindingReturn {
    const [bindingState, setBindingState] = useState<BindingState>({
        loading: false,
        result: null,
        error: null,
        blocks: [],
    })

    const abortControllerRef = useRef<AbortController | null>(null)

    // Rich Stream Parser
    const {
        blocksRef,
        resetStreamBlocks,
        applyEventToBlocks,
    } = useStreamBlocks() as {
        blocksRef: MutableRefObject<ChatBlock[]>
        resetStreamBlocks: (blocks?: ChatBlock[]) => void
        applyEventToBlocks: (event: StreamEvent) => { blocks: ChatBlock[] }
    }

    /**
     * Fill 요청 (바인딩된 AI 사용)
     */
    const fillWithAI = useCallback(async (
        intent: string,
        viewportId: string,
        viewportType: string,
        boundAI: BoundAI,
        state: Record<string, unknown> = {},
        focusElement?: BindingFocusElement | null,
        options: BindingOptions = {},
        attachments: GalleryAttachment[] = [],
        viewportContext: ViewportContextEnvelope | null = null
    ): Promise<BindingFillResponse | null> => {
        // Cancel previous request
        if (abortControllerRef.current) {
            abortControllerRef.current.abort()
        }
        abortControllerRef.current = new AbortController()

        resetStreamBlocks()
        setBindingState({ loading: true, result: null, error: null, blocks: [] })

        // Accumulator for streaming content (for final insertion)
        let accumulatedPayload = ""

        try {
            const canonicalViewportContext = viewportContext ?? buildFallbackViewportContextEnvelope({
                viewportId,
                viewportType,
                state,
                focusElement,
                attachments,
            })
            const request: BindingFillRequest = {
                intent,
                viewport_context: canonicalViewportContext,
                binding_ai_id: boundAI.ai_instance_id || undefined,
                max_tokens: options.maxTokens,
                timeout_seconds: options.timeout,
            }

            // Use Streaming API
            return new Promise<BindingFillResponse | null>((resolve) => {
                apiClient.bindingFillStream(request, {
                    // 1. Rich Events (Thinking, Tools) -> Update Blocks
                    onEvent: (event) => {
                        const { blocks: newBlocks } = applyEventToBlocks(event)
                        setBindingState(prev => ({
                            ...prev,
                            blocks: [...newBlocks]
                        }))
                    },

                    // 2. Token Accumulation -> Update Payload (Text)
                    onToken: (token) => {
                        accumulatedPayload += token
                        setBindingState(prev => ({
                            ...prev,
                            result: {
                                success: true,
                                payload: accumulatedPayload,
                                payload_type: 'text',
                                is_conversational: false
                            }
                        }))
                    },

                    // 3. Completion
                    onComplete: (data) => {
                        const completeData = data && typeof data === 'object' ? data : null
                        const dataPayload = completeData && typeof completeData.payload === 'string' ? completeData.payload : ''
                        const blockPayload = extractTextFromBlocks(blocksRef.current)
                        const finalPayload = dataPayload || accumulatedPayload || blockPayload
                        const finalResponse: BindingFillResponse = {
                            success: true,
                            payload: finalPayload,
                            payload_type: completeData && typeof completeData.payload_type === 'string'
                                ? completeData.payload_type
                                : 'text',
                            is_conversational: false
                        }

                        setBindingState(prev => ({
                            ...prev,
                            loading: false,
                            result: finalResponse,
                            error: null,
                        }))

                        resolve(finalResponse)
                    },

                    // 4. Error
                    onError: (errorMsg) => {
                        console.error('[useBinding] Stream error:', errorMsg)
                        setBindingState(prev => ({ ...prev, loading: false, result: null, error: errorMsg }))
                        resolve(null)
                    }
                }).catch(err => {
                    console.error('[useBinding] Fill failed:', err)
                    setBindingState(prev => ({ ...prev, loading: false, result: null, error: err.message }))
                    resolve(null)
                })
            })

        } catch (err) {
            const error = err as Error

            if (error.name === 'AbortError') {
                setBindingState(prev => ({ ...prev, loading: false, result: null, error: 'Cancelled' }))
                return null
            }

            console.error('[useBinding] Fill failed:', error)
            setBindingState(prev => ({ ...prev, loading: false, result: null, error: error.message }))
            return null

        } finally {
            abortControllerRef.current = null
        }
    }, [resetStreamBlocks, applyEventToBlocks, blocksRef])

    /**
     * Fill 요청 (기본 AI 사용)
     */
    const fill = useCallback(async (
        intent: string,
        viewportId: string,
        viewportType: string,
        state: Record<string, unknown> = {},
        focusElement?: BindingFocusElement | null,
        options: BindingOptions = {},
        attachments: GalleryAttachment[] = [],
        viewportContext: ViewportContextEnvelope | null = null
    ): Promise<BindingFillResponse | null> => {
        return fillWithAI(
            intent,
            viewportId,
            viewportType,
            { ai_instance_id: '' },
            state,
            focusElement,
            options,
            attachments,
            viewportContext,
        )
    }, [fillWithAI])

    /**
     * Stop streaming
     */
    const stop = useCallback(() => {
        if (abortControllerRef.current) {
            abortControllerRef.current.abort()
            abortControllerRef.current = null
        }
        setBindingState(prev => ({ ...prev, loading: false }))
    }, [])

    /**
     * Reset state
     */
    const reset = useCallback(() => {
        if (abortControllerRef.current) {
            abortControllerRef.current.abort()
            abortControllerRef.current = null
        }
        resetStreamBlocks()
        setBindingState({ loading: false, result: null, error: null, blocks: [] })
    }, [resetStreamBlocks])

    return {
        bindingState,
        fill,
        fillWithAI,
        stop,
        reset,

        // Convenience getters
        isLoading: bindingState.loading,
        lastPayload: bindingState.result?.payload || null,
        lastError: bindingState.error,
    }
}


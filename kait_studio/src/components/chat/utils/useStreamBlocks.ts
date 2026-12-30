/**
 * React hook for managing streaming blocks state
 * Updated: 2026-01-29 (Trigger HMR for deduplication fix)
 *
 * Provides a stateful wrapper around processEventToBlocks for
 * managing chat message blocks during SSE streaming.
 */

import { useCallback, useRef } from 'react'
import { processEventToBlocks, type ProcessEventOptions } from './eventToBlocks'
import type { ChatBlock } from './messageHelpers'
import type { SSEEvent, ProcessEventResult } from './eventToBlocks'

// ============================================================================
// Hook Return Type
// ============================================================================

export interface UseStreamBlocksReturn {
  /** Ref to current blocks array */
  blocksRef: React.MutableRefObject<ChatBlock[]>
  /** Ref tracking if streaming tokens have been received */
  hasStreamingTokensRef: React.MutableRefObject<boolean>
  /** Reset blocks to initial state */
  resetStreamBlocks: (blocks?: ChatBlock[]) => void
  /** Apply SSE event to blocks and return updated result */
  applyEventToBlocks: (
    event: SSEEvent,
    blocks?: ChatBlock[]
  ) => ProcessEventResult & { skipped?: boolean }
}

// ============================================================================
// Hook Implementation
// ============================================================================

/**
 * Hook for managing streaming blocks state
 *
 * Handles the lifecycle of chat message blocks during SSE streaming,
 * including token deduplication and final chunk handling.
 */
export function useStreamBlocks(options?: ProcessEventOptions): UseStreamBlocksReturn {
  const blocksRef = useRef<ChatBlock[]>([])
  const hasStreamingTokensRef = useRef<boolean>(false)

  const resetStreamBlocks = useCallback((blocks: ChatBlock[] = []): void => {
    blocksRef.current = Array.isArray(blocks) ? blocks : []
    hasStreamingTokensRef.current = false
  }, [])

  const applyEventToBlocks = useCallback(
    (
      event: SSEEvent,
      blocks?: ChatBlock[]
    ): ProcessEventResult & { skipped?: boolean } => {
      const eventType = event?.event || event?.type

      // Track if we've received streaming tokens
      if (
        eventType === 'llm_token' ||
        eventType === 'content_chunk' ||
        eventType === 'intermediate_token'
      ) {
        hasStreamingTokensRef.current = true
      }

      const baseBlocks = blocks ?? blocksRef.current
      const result = processEventToBlocks(event, baseBlocks, options)
      blocksRef.current = result.blocks
      return result
    },
    []
  )

  return {
    blocksRef,
    hasStreamingTokensRef,
    resetStreamBlocks,
    applyEventToBlocks,
  }
}

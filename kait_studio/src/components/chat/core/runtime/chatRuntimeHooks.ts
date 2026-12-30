import { useCallback, useSyncExternalStore } from 'react'

import {
  chatRuntimeStore,
  type ChatRuntimeState,
  type ChatRuntimeStateUpdater,
  type ChatRuntimeStore,
} from './chatRuntimeStore'

/**
 * Read a stable slice of the frontend live chat runtime projection.
 *
 * Selector rule: return an existing reference or primitive. Do not allocate a new
 * object/array from the selector; useSyncExternalStore compares snapshots with
 * Object.is and allocation-heavy selectors re-render on every runtime mutation.
 */
export function useChatRuntimeState<T>(selector: (state: ChatRuntimeState) => T): T {
  return useSyncExternalStore(
    chatRuntimeStore.subscribe,
    () => selector(chatRuntimeStore.getState()),
    () => selector(chatRuntimeStore.getState()),
  )
}

export function useSetChatRuntimeState(): ChatRuntimeStore['setState'] {
  return useCallback((updater: ChatRuntimeStateUpdater, mutation = null) => {
    chatRuntimeStore.setState(updater, mutation)
  }, [])
}

export function useChatRuntimeStore(): ChatRuntimeStore {
  return chatRuntimeStore
}

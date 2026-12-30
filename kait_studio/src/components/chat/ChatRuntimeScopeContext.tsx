import { createContext, useCallback, useContext, useMemo, type ReactNode } from 'react'
import type { UseChatCoreOptions } from './core/types'
import { resolveViewportScope, type NormalizedViewportScope } from './core/viewportScope'

export interface ChatRuntimeScopeValue {
  viewportScope: NormalizedViewportScope | null
  resolveViewportScopeForOpen: () => NormalizedViewportScope | null
}

const DEFAULT_SCOPE: ChatRuntimeScopeValue = {
  viewportScope: null,
  resolveViewportScopeForOpen: () => null,
}

const ChatRuntimeScopeContext = createContext<ChatRuntimeScopeValue>(DEFAULT_SCOPE)

interface ChatRuntimeScopeProviderProps {
  scope?: UseChatCoreOptions['scope']
  children: ReactNode
}

export function ChatRuntimeScopeProvider({ scope, children }: ChatRuntimeScopeProviderProps) {
  const viewportScope = useMemo(
    () => resolveViewportScope(scope?.viewport),
    [
      scope?.viewport?.bindMode,
      scope?.viewport?.canvasNodeId,
      scope?.viewport?.scopeKey,
      scope?.viewport?.targetAiId,
      scope?.viewport?.targetAiName,
    ]
  )
  const resolveViewportScopeForOpen = useCallback((): NormalizedViewportScope | null => {
    if (viewportScope) return viewportScope
    const ensureBoundViewport = scope?.viewport?.ensureBoundViewport
    if (typeof ensureBoundViewport !== 'function') return null
    const ensuredBinding = ensureBoundViewport()
    return resolveViewportScope(ensuredBinding)
  }, [scope?.viewport?.ensureBoundViewport, viewportScope])

  const value = useMemo<ChatRuntimeScopeValue>(() => ({
    viewportScope,
    resolveViewportScopeForOpen,
  }), [resolveViewportScopeForOpen, viewportScope])
  return (
    <ChatRuntimeScopeContext.Provider value={value}>
      {children}
    </ChatRuntimeScopeContext.Provider>
  )
}

export function useChatRuntimeScope(): ChatRuntimeScopeValue {
  return useContext(ChatRuntimeScopeContext)
}

export function useChatViewportScope(): NormalizedViewportScope | null {
  return useChatRuntimeScope().viewportScope
}

export function useResolveChatViewportScopeForOpen(): () => NormalizedViewportScope | null {
  return useChatRuntimeScope().resolveViewportScopeForOpen
}

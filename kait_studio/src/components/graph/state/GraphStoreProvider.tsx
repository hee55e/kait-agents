import { createContext, useEffect, useMemo, useRef, type ReactNode } from 'react'
import type { StoreApi } from 'zustand/vanilla'
import useStore, { type StoreState } from '@/stores/useStore'
import {
  createGraphStore,
  type GraphEdgeStyle,
  type GraphScopedStore,
  type GraphScopedStoreApi,
  type GraphVisualizationMode,
} from '@/stores/graphStore'

export type GraphCombinedState = StoreState & GraphScopedStore

type GraphReadonlyStoreApi<T> = Pick<StoreApi<T>, 'getState' | 'getInitialState' | 'subscribe'>

export interface GraphStoreContextValue {
  localStore: GraphScopedStoreApi
  combinedStore: GraphReadonlyStoreApi<GraphCombinedState>
}

const ROOT_STORE_API = useStore as unknown as GraphReadonlyStoreApi<StoreState>

const composeSnapshot = (
  rootState: StoreState,
  localState: GraphScopedStore
): GraphCombinedState => Object.assign(
  Object.create(rootState) as GraphCombinedState,
  localState
)

const buildCombinedStoreApi = (
  localStore: GraphScopedStoreApi
): GraphReadonlyStoreApi<GraphCombinedState> => {
  let lastRootState = ROOT_STORE_API.getState()
  let lastLocalState = localStore.getState()
  let lastSnapshot: GraphCombinedState = composeSnapshot(lastRootState, lastLocalState)
  const initialSnapshot: GraphCombinedState = composeSnapshot(
    ROOT_STORE_API.getInitialState(),
    localStore.getInitialState()
  )

  const rebuildSnapshot = (): GraphCombinedState => {
    lastSnapshot = composeSnapshot(lastRootState, lastLocalState)
    return lastSnapshot
  }

  const getState = (): GraphCombinedState => lastSnapshot

  const getInitialState = (): GraphCombinedState => initialSnapshot

  const subscribe: GraphReadonlyStoreApi<GraphCombinedState>['subscribe'] = (listener) => {
    const notify = () => {
      const prevSnapshot = lastSnapshot
      const nextSnapshot = rebuildSnapshot()
      if (nextSnapshot !== prevSnapshot) {
        listener(nextSnapshot, prevSnapshot)
      }
    }
    const unsubscribeLocal = localStore.subscribe((state) => {
      if (state === lastLocalState) return
      lastLocalState = state
      notify()
    })
    const unsubscribeRoot = ROOT_STORE_API.subscribe((state) => {
      if (state === lastRootState) return
      lastRootState = state
      notify()
    })
    return () => {
      unsubscribeLocal()
      unsubscribeRoot()
    }
  }

  return {
    getState,
    getInitialState,
    subscribe,
  }
}

const resolveGraphStoreKey = (value: string | undefined): string => {
  if (!value) return 'graph:default'
  const normalized = value.trim()
  return normalized || 'graph:default'
}

export const GraphStoreContext = createContext<GraphStoreContextValue | null>(null)

export interface GraphStoreProviderProps {
  children: ReactNode
  storeKey?: string
  edgeStyle?: GraphEdgeStyle
  graphVisualizationMode?: GraphVisualizationMode
}

export function GraphStoreProvider({
  children,
  storeKey,
  edgeStyle,
  graphVisualizationMode,
}: GraphStoreProviderProps) {
  const normalizedStoreKey = resolveGraphStoreKey(storeKey)
  const contextRef = useRef<GraphStoreContextValue | null>(null)
  const keyRef = useRef<string | null>(null)

  if (!contextRef.current || keyRef.current !== normalizedStoreKey) {
    if (contextRef.current) {
      contextRef.current.localStore.getState().resetExecutionState()
      ;(contextRef.current.localStore as any).destroy?.()
    }

    const rootState = ROOT_STORE_API.getState()
    const localStore = createGraphStore({
      edgeStyle: edgeStyle ?? rootState.edgeStyle,
      graphVisualizationMode: graphVisualizationMode ?? rootState.graphVisualizationMode,
    })

    contextRef.current = {
      localStore,
      combinedStore: buildCombinedStoreApi(localStore),
    }
    keyRef.current = normalizedStoreKey
  }

  useEffect(() => {
    return () => {
      if (!contextRef.current) return
      contextRef.current.localStore.getState().resetExecutionState()
      ;(contextRef.current.localStore as any).destroy?.()
      contextRef.current = null
      keyRef.current = null
    }
  }, [])

  const value = useMemo(() => contextRef.current as GraphStoreContextValue, [normalizedStoreKey])

  return (
    <GraphStoreContext.Provider value={value}>
      {children}
    </GraphStoreContext.Provider>
  )
}

export default GraphStoreProvider

import { useContext } from 'react'
import { useStoreWithEqualityFn } from 'zustand/traditional'
import useStore from '@/stores/useStore'
import type { GraphCombinedState } from './GraphStoreProvider'
import { GraphStoreContext } from './GraphStoreProvider'

const ROOT_STORE_API_RAW = useStore as unknown as {
  getState: () => GraphCombinedState
  getInitialState: () => GraphCombinedState
  subscribe: (listener: (state: GraphCombinedState, previousState: GraphCombinedState) => void) => () => void
}

const ROOT_STORE_API = ROOT_STORE_API_RAW

type EqualityFn<T> = (a: T, b: T) => boolean

export function useGraphStoreApi() {
  const context = useContext(GraphStoreContext)
  return context?.combinedStore ?? ROOT_STORE_API
}

export function useGraphLocalStoreApi() {
  const context = useContext(GraphStoreContext)
  return context?.localStore ?? null
}

export default function useGraphStoreContext<T>(
  selector: (state: GraphCombinedState) => T,
  equalityFn?: EqualityFn<T>
): T {
  const storeApi = useGraphStoreApi()
  return useStoreWithEqualityFn(
    storeApi as any,
    selector as any,
    (equalityFn as any) || Object.is
  ) as T
}

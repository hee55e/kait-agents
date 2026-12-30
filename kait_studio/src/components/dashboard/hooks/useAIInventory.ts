import { useCallback, useEffect, useState } from 'react'
import type { DashboardAIInstance, DashboardProcessorUnit } from '../services/dashboardApi'
import { loadDashboardAIInventoryCached } from '../resources/dashboardAIInventoryResource'

interface UseAIInventoryState {
  aiInstances: DashboardAIInstance[]
  processors: DashboardProcessorUnit[]
  loading: boolean
  error: string | null
}

const INITIAL_STATE: UseAIInventoryState = {
  aiInstances: [],
  processors: [],
  loading: false,
  error: null,
}

export function useAIInventory() {
  const [state, setState] = useState<UseAIInventoryState>(INITIAL_STATE)

  // `force` distinguishes a user-initiated refresh from the mount prefetch. Without it
  // the 30s TTL served the memoized value, so the Refresh button spun and resolved
  // while every tile kept its previous numbers — an instance created elsewhere neither
  // appeared nor disappeared until a full page reload.
  const load = useCallback(async (options?: { force?: boolean }) => {
    try {
      setState((prev) => ({ ...prev, loading: true, error: null }))
      const { aiInstances, processors } = await loadDashboardAIInventoryCached(options)
      setState({
        aiInstances,
        processors,
        loading: false,
        error: null,
      })
    } catch (err: unknown) {
      const message = err instanceof Error && err.message ? err.message : 'Failed to load AI inventory.'
      setState((prev) => ({ ...prev, loading: false, error: message }))
    }
  }, [])

  const refresh = useCallback(() => load({ force: true }), [load])

  useEffect(() => {
    void load()
  }, [load])

  return {
    aiInstances: state.aiInstances,
    processors: state.processors,
    loading: state.loading,
    error: state.error,
    refresh,
  }
}

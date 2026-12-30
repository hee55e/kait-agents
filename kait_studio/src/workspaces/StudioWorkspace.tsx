import { shallow } from 'zustand/shallow'
import { usePerformanceMonitor } from '../hooks/usePerformanceMonitor'
import type { AuthStore } from '../stores/authStore'
import useStore from '../stores/useStore'
import StudioModeRouter from './studio/StudioModeRouter'
import { useStudioRuntime } from './studio/useStudioRuntime'
import '../styles/workspace-components.css'
import { markStartupTiming } from '../utils/startupTiming'

markStartupTiming('renderer:studio-workspace:module-loaded')

type WorkspaceAuthSlice = Pick<AuthStore, 'auth' | 'setAuth' | 'logout' | 'authError' | 'setAuthError'>

function StudioWorkspace() {
  markStartupTiming('renderer:studio-workspace:render:start')
  const { auth, setAuth, logout, authError, setAuthError } = useStore((state) => ({
    auth: state.auth,
    setAuth: state.setAuth,
    logout: state.logout,
    authError: state.authError,
    setAuthError: state.setAuthError,
  }), shallow) as WorkspaceAuthSlice

  const { mode, initializing, isMaximized, stateEventsReady } = useStudioRuntime({
    auth,
    setAuth,
    logout,
  })

  usePerformanceMonitor({ enableFrameMetrics: mode !== 'mini' })

  markStartupTiming('renderer:studio-workspace:runtime-ready', { mode, initializing, stateEventsReady })
  return (
    <StudioModeRouter
      mode={mode}
      auth={auth}
      setAuth={setAuth}
      authError={authError}
      onAuthErrorConsumed={() => setAuthError(null)}
      initializing={initializing}
      isMaximized={isMaximized}
      stateEventsReady={stateEventsReady}
    />
  )
}

export default StudioWorkspace

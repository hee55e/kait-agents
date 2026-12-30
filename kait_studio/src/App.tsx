import { Suspense, lazy, useCallback, useEffect, useLayoutEffect, useMemo, useState } from 'react'
import { parseWorkspaceMode } from './utils/workspaceMode'
import StudioLoadingScreen from './components/common/StudioLoadingScreen'
import StudioDesktopWindowFrame from './components/common/StudioDesktopWindowFrame'
import StudioShellLoadingFrame from './components/common/StudioShellLoadingFrame'
import StartupRecoveryScreen from './components/common/StartupRecoveryScreen'
import { isStartupSafeModeEnabled } from './utils/startupFlags'
import { persistEditorMode, readEditorMode, subscribeEditorMode, type EditorMode } from './services/editorMode'
import { readStartupAuthToken } from './services/startupAuth'
import { markMiniNativeSurfaceReady } from './services/miniNativeActivityBridge'
import './styles/startup-loading.css'
import { markStartupTiming } from './utils/startupTiming'
import apiClient from './api/client'
import type { ViewportAppCaptureSnapshot, ViewportAppDetail } from './api/uiRuntime.contract'
import type { ViewportInstance } from './components/viewport/slots/ArtifactRenderer'
import type { ArtifactCaptureResult } from './components/viewport/slots/artifactCapture.contract'

markStartupTiming('renderer:app:module-loaded')

const LoginPage = lazy(() => import('./components/auth/LoginPage'))
const StudioWorkspace = lazy(() => import('./workspaces/StudioWorkspace'))
const DashboardWorkspace = lazy(() => import('./workspaces/DashboardWorkspace'))
const WorkHubWorkspace = lazy(() => import('./workspaces/WorkHubWorkspace'))
const ProjectsWorkspace = lazy(() => import('./workspaces/ProjectsWorkspace'))
const ArtifactRenderer = lazy(() => import('./components/viewport/slots/ArtifactRenderer'))

function isMiniModeRequest(): boolean {
  if (typeof window === 'undefined') return false
  try {
    return new URLSearchParams(window.location.search).get('mode') === 'mini'
  } catch {
    return false
  }
}

function MiniNativeReadyAfterPaint() {
  useLayoutEffect(() => {
    const firstFrame = window.requestAnimationFrame(() => {
      window.requestAnimationFrame(() => {
        markMiniNativeSurfaceReady()
      })
    })

    return () => window.cancelAnimationFrame(firstFrame)
  }, [])

  return null
}

function readCaptureToken(): string | null {
  if (typeof window === 'undefined') return null
  const params = new URLSearchParams(window.location.search)
  return params.get('kait_capture_surface') === '1' ? params.get('kait_capture') : null
}

function readInstalledAppId(): string | null {
  if (typeof window === 'undefined') return null
  try {
    const value = new URLSearchParams(window.location.search).get('installed_app')
    const trimmed = value?.trim()
    return trimmed ? trimmed : null
  } catch {
    return null
  }
}

// How often an installed app checks whether its source artifact was edited.
// The engine registry owns the version; this window only mirrors it, so an edit
// reaches the installed app without reinstalling anything.
const INSTALLED_APP_REFRESH_MS = 15_000

function InstalledAppSurface({ appId }: { appId: string }) {
  const [detail, setDetail] = useState<ViewportAppDetail | null>(null)
  const [state, setState] = useState<'loading' | 'ready' | 'error'>('loading')
  const [error, setError] = useState('')

  useEffect(() => {
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | undefined

    const load = async (isFirstLoad: boolean) => {
      try {
        const value = await apiClient.getViewportApp(appId)
        if (cancelled) return
        setDetail((previous) => (
          previous && previous.version === value.version && previous.code === value.code
            ? previous
            : value
        ))
        setState('ready')
        setError('')
      } catch (reason: unknown) {
        if (cancelled) return
        // A failed refresh must not blank an app that is already running.
        if (isFirstLoad) {
          setState('error')
          setError(reason instanceof Error ? reason.message : String(reason))
        }
      } finally {
        if (!cancelled) timer = setTimeout(() => void load(false), INSTALLED_APP_REFRESH_MS)
      }
    }

    void load(true)
    const onFocus = () => {
      if (timer) clearTimeout(timer)
      void load(false)
    }
    window.addEventListener('focus', onFocus)

    return () => {
      cancelled = true
      if (timer) clearTimeout(timer)
      window.removeEventListener('focus', onFocus)
    }
  }, [appId])

  const instance = useMemo<ViewportInstance | undefined>(() => {
    if (!detail) return undefined
    return {
      id: `installed:${detail.app_id}:${detail.version}`,
      type: 'app',
      title: detail.title,
      state: {
        content: detail.code,
        artifactType: detail.type as NonNullable<ViewportInstance['state']>['artifactType'],
        title: detail.title,
        styles: detail.styles,
        language: detail.language,
        isStreaming: false,
      },
    }
  }, [detail])

  useEffect(() => {
    if (detail?.title) document.title = detail.title
  }, [detail?.title])

  return (
    <div
      className="h-screen w-screen overflow-hidden"
      style={{ width: '100vw', height: '100vh' }}
      data-kait-installed-app-root="true"
      data-kait-installed-app-id={appId}
      data-kait-installed-app-version={detail?.version ?? ''}
      data-kait-installed-app-state={state}
    >
      {instance ? (
        <Suspense fallback={null}>
          <ArtifactRenderer instance={instance} isActive readOnly chromeLess />
        </Suspense>
      ) : (
        <div className="flex h-full w-full items-center justify-center bg-ide-bg px-6 text-center">
          <div className="max-w-sm">
            <div className="text-sm font-medium text-ide-text">
              {state === 'error' ? 'This app could not be loaded.' : 'Opening app...'}
            </div>
            <div className="mt-1.5 break-words text-xs text-ide-muted">
              {state === 'error' ? (error || appId) : appId}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

function CaptureAppSurface({ token }: { token: string }) {
  const [snapshot, setSnapshot] = useState<ViewportAppCaptureSnapshot | null>(null)
  const [state, setState] = useState<'loading' | 'ready' | 'error'>('loading')
  const [error, setError] = useState('')

  useEffect(() => {
    let cancelled = false
    setState('loading')
    setError('')
    apiClient.getViewportAppCaptureSnapshot(token)
      .then((value) => {
        if (cancelled) return
        setSnapshot(value)
      })
      .catch((reason: unknown) => {
        if (cancelled) return
        setState('error')
        setError(reason instanceof Error ? reason.message : String(reason))
      })
    return () => {
      cancelled = true
    }
  }, [token])

  const instance = useMemo<ViewportInstance | undefined>(() => {
    if (!snapshot) return undefined
    return {
      id: `capture:${snapshot.app_id}:${snapshot.version}`,
      type: 'app',
      title: snapshot.title,
      state: {
        content: snapshot.code,
        artifactType: snapshot.type as NonNullable<ViewportInstance['state']>['artifactType'],
        title: snapshot.title,
        styles: snapshot.styles,
        language: snapshot.language,
        isStreaming: false,
      },
    }
  }, [snapshot])

  const handleCaptureState = useCallback((result: ArtifactCaptureResult) => {
    if (result.state === 'ready') {
      setState('ready')
      setError('')
      return
    }
    setState('error')
    setError(result.error || 'UI App capture preview failed to render.')
  }, [])

  return (
    <div
      className="h-screen w-screen overflow-hidden bg-transparent"
      style={{ width: '100vw', height: '100vh' }}
      data-kait-app-capture-root="true"
      data-kait-capture-state={state}
      data-kait-capture-error={error || undefined}
      data-kait-app-id={snapshot?.app_id || ''}
      data-kait-app-version={snapshot?.version ?? ''}
    >
      {snapshot && instance ? (
        <div
          className="h-full w-full"
          style={{ width: '100%', height: '100%' }}
          data-kait-app-capture-preview="true"
        >
          <Suspense fallback={null}>
            <ArtifactRenderer
              instance={instance}
              isActive
              captureMode
              captureTimeoutMs={15_000}
              onCaptureStateChange={handleCaptureState}
            />
          </Suspense>
        </div>
      ) : null}
    </div>
  )
}

function StudioApp() {
  const workspaceMode = (() => {
    try {
      const search = typeof window !== 'undefined' ? window.location.search : ''
      return parseWorkspaceMode(search)
    } catch {
      return 'workhub' as const
    }
  })()
  const [hasStartupToken] = useState(() => Boolean(readStartupAuthToken()))
  const isMiniView = isMiniModeRequest()
  const [editorMode, setEditorMode] = useState<EditorMode>(() => readEditorMode())
  const [editorBootstrapState, setEditorBootstrapState] = useState<'idle' | 'loading' | 'ready' | 'error'>(
    workspaceMode === 'studio' && editorMode === 'vscode' && hasStartupToken ? 'loading' : 'ready'
  )

  useEffect(() => {
    return subscribeEditorMode(setEditorMode)
  }, [])

  useEffect(() => {
    if (workspaceMode !== 'studio' || !hasStartupToken || editorMode !== 'vscode') {
      setEditorBootstrapState('ready')
      return
    }

    let cancelled = false
    setEditorBootstrapState('loading')

    markStartupTiming('renderer:app:vscode-bootstrap:start')
    import('./bootstrap/monacoVscode')
      .then((module) => module.initializeMonacoVscode())
      .then(() => {
        if (!cancelled) {
          markStartupTiming('renderer:app:vscode-bootstrap:ready')
          setEditorBootstrapState('ready')
        }
      })
      .catch((error) => {
        markStartupTiming('renderer:app:vscode-bootstrap:error', { error: error instanceof Error ? error.message : String(error) })
        console.error('[App] Failed to initialize VSCode editor mode:', error)
        if (!cancelled) {
          setEditorBootstrapState('error')
        }
      })

    return () => {
      cancelled = true
    }
  }, [editorMode, hasStartupToken, workspaceMode])

  if (isStartupSafeModeEnabled()) {
    markStartupTiming('renderer:app:route:safe-mode')
    return <StartupRecoveryScreen />
  }

  if (editorMode === 'vscode' && editorBootstrapState === 'loading') {
    markStartupTiming('renderer:app:route:vscode-loading')
    return workspaceMode === 'studio'
      ? <StudioShellLoadingFrame label="KAIT" message="Preparing VSCode editor services..." />
      : <StudioLoadingScreen label="KAIT" message="Preparing VSCode editor services..." />
  }

  if (editorMode === 'vscode' && editorBootstrapState === 'error') {
    markStartupTiming('renderer:app:route:vscode-error')
    return (
      <div className="h-screen w-screen flex flex-col items-center justify-center gap-4 bg-ide-bg text-ide-text">
        <div className="text-lg font-semibold">VSCode editor mode failed to start</div>
        <div className="text-sm text-ide-muted">Switch back to stable mode to recover the workspace.</div>
        <button
          type="button"
          className="px-4 py-2 rounded bg-ide-accent text-white hover:opacity-90"
          onClick={() => {
            persistEditorMode('stable')
            window.location.reload()
          }}
        >
          Use Stable Mode
        </button>
      </div>
    )
  }

  if ((workspaceMode === 'studio' || workspaceMode === 'projects') && !hasStartupToken) {
    markStartupTiming('renderer:app:route:login', { workspaceMode })
    return (
      <Suspense fallback={<StudioShellLoadingFrame label="KAIT" />}>
        <StudioDesktopWindowFrame>
          <LoginPage onLoginSuccess={() => window.location.reload()} fillParent />
          {isMiniView ? <MiniNativeReadyAfterPaint /> : null}
        </StudioDesktopWindowFrame>
      </Suspense>
    )
  }

  if (workspaceMode === 'projects') {
    return <Suspense fallback={<StudioLoadingScreen label="KAIT Studio" />}><ProjectsWorkspace api={apiClient} /></Suspense>
  }
  if (workspaceMode === 'dashboard') {
    markStartupTiming('renderer:app:route:dashboard')
    return (
      <Suspense fallback={<div className="h-screen w-screen flex items-center justify-center text-ide-muted">Loading Dashboard...</div>}>
        <DashboardWorkspace />
      </Suspense>
    )
  }

  if (workspaceMode === 'workhub') {
    markStartupTiming('renderer:app:route:workhub')
    return (
      <Suspense fallback={<StudioLoadingScreen label="KAIT WorkHub" message="Loading collaboration workspace..." />}>
        <WorkHubWorkspace />
      </Suspense>
    )
  }

  markStartupTiming('renderer:app:route:studio-workspace', { workspaceMode })
  return (
    <Suspense fallback={workspaceMode === 'studio' ? <StudioShellLoadingFrame label="KAIT" /> : <StudioLoadingScreen label="KAIT" />}>
      <StudioWorkspace />
    </Suspense>
  )
}

function App() {
  markStartupTiming('renderer:app:render:start')
  const installedAppId = readInstalledAppId()
  if (installedAppId) {
    markStartupTiming('renderer:app:route:installed-app-surface')
    return <InstalledAppSurface appId={installedAppId} />
  }
  const captureToken = readCaptureToken()
  if (captureToken) {
    markStartupTiming('renderer:app:route:capture-surface')
    return <CaptureAppSurface token={captureToken} />
  }
  return <StudioApp />
}

export default App

import './bootstrap/publicMobileAccess'
import './bootstrap/reactScan'
import './bootstrap/safeBlockingDialogs'
import './bootstrap/globalDropGuard'
import { installStudioTitleMarker } from './bootstrap/studioDocumentTitle'
import { ensureDevAutoLogin, shouldAttemptDevAutoLogin } from './bootstrap/devAutoLogin'
import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import { applyRootAppearance } from './bootstrap/applyRootAppearance'
import { installMobilePublicLaunchQueue } from './utils/mobilePublicLaunchQueue'
import { preloadMiniModeSurfaces } from './workspaces/studio/miniModeSurfaceLoader'
import { parseStudioMode } from './workspaces/studio/studioMode'
import { parseWorkspaceMode } from './utils/workspaceMode'
import './index.css'
import { markStartupTiming } from './utils/startupTiming'

markStartupTiming('renderer:main:module-loaded')
// Computer Use refuses any window whose title carries this marker, so a
// browser showing Studio can never press its own approval buttons.
installStudioTitleMarker()
markStartupTiming('renderer:theme:init:start')
const initialAppearance = applyRootAppearance(document.documentElement)
markStartupTiming('renderer:theme:init:end')
markStartupTiming('renderer:locale:init:end', { locale: initialAppearance.locale })

const warmMiniModeStartup = () => {
  if (typeof window === 'undefined') return

  try {
    const search = window.location.search
    const workspaceMode = parseWorkspaceMode(search)
    const studioMode = parseStudioMode(search)

    if (workspaceMode !== 'studio' || studioMode !== 'mini') {
      return
    }

    void import('./workspaces/StudioWorkspace').catch((error) => {
      console.warn('[Bootstrap] Failed to preload StudioWorkspace for mini mode:', error)
    })
    void preloadMiniModeSurfaces().catch((error) => {
      console.warn('[Bootstrap] Failed to preload mini mode surfaces:', error)
    })
  } catch (error) {
    console.warn('[Bootstrap] Failed to warm mini mode startup:', error)
  }
}

markStartupTiming('renderer:pre-render-bootstrap:start')
warmMiniModeStartup()
installMobilePublicLaunchQueue()
markStartupTiming('renderer:pre-render-bootstrap:end')
const renderApp = () => {
  markStartupTiming('renderer:react-render:start')
  ReactDOM.createRoot(document.getElementById('root')!).render(
    <React.StrictMode>
      <App />
    </React.StrictMode>,
  )
}

if (shouldAttemptDevAutoLogin()) {
  markStartupTiming('renderer:dev-auto-login:start')
  void ensureDevAutoLogin().then((result) => {
    markStartupTiming('renderer:dev-auto-login:end', { status: result.status })
    renderApp()
  })
} else {
  renderApp()
}

import React, { memo, useState, useEffect, useRef, useCallback, lazy, Suspense, type HTMLAttributes } from 'react'
import { shallow } from 'zustand/shallow'
import useStore from '../../stores/useStore'
import type { NormalizedViewportScope } from '../chat/core/viewportScope'
import { SIDEBAR_VIEW_LOADERS, type SidebarViewId } from './sidebarViewLoaders'
export type { SidebarViewId } from './sidebarViewLoaders'

// Lazy load views for bundle splitting. The shared loaders also let startup
// preload only the persisted active view without mounting it early.
const Sidebar = lazy(SIDEBAR_VIEW_LOADERS.ai)  // AI Explorer
const AISessionHistoryView = lazy(SIDEBAR_VIEW_LOADERS.aiSessions)
const FileExplorerView = lazy(SIDEBAR_VIEW_LOADERS.files)
const SearchView = lazy(SIDEBAR_VIEW_LOADERS.search)
const PluginsView = lazy(SIDEBAR_VIEW_LOADERS.plugins)
const SkillBoardView = lazy(SIDEBAR_VIEW_LOADERS.skillsBoard)

// =============================================================================
// Types
// =============================================================================

export interface ViewComponentProps {
  isActive?: boolean
  forceVisible?: boolean
  onAIActivate?: (ai: { ai_instance_id: string; name: string }) => void
  viewportOpenScope?: NormalizedViewportScope | null
  onViewportOpen?: () => void
}

export interface SideBarViewContainerProps extends HTMLAttributes<HTMLDivElement> {
  forceVisible?: boolean
  forcedView?: SidebarViewId
  onAIActivate?: (ai: { ai_instance_id: string; name: string }) => void
  viewportOpenScope?: NormalizedViewportScope | null
  onViewportOpen?: () => void
}

// =============================================================================
// Constants
// =============================================================================

/**
 * View registry - maps view IDs to components
 */
const VIEW_COMPONENTS: Record<SidebarViewId, any> = {
  files: FileExplorerView,
  ai: Sidebar,
  aiSessions: AISessionHistoryView,
  search: SearchView,
  plugins: PluginsView,
  skillsBoard: SkillBoardView,
}

// =============================================================================
// SideBarViewContainer Component
// =============================================================================

/**
 * SideBarViewContainer Component
 *
 * Renders all views but only shows the active one.
 * Uses "Mount on Demand + Keep Alive" pattern:
 * - Only mounts a view when it is first accessed (Lazy)
 * - Keeps it mounted but hidden afterwards to preserve state (Keep-Alive)
 */
export const SideBarViewContainer = memo(function SideBarViewContainer({
  forceVisible = false,
  forcedView,
  onAIActivate,
  viewportOpenScope = null,
  onViewportOpen,
}: SideBarViewContainerProps) {
  const { activeSidebarView, sidebarOpen } = useStore(
    (state) => ({
      activeSidebarView: state.activeSidebarView,
      sidebarOpen: state.sidebarOpen,
    }),
    shallow
  )
  const effectiveSidebarOpen = forceVisible || sidebarOpen
  const effectiveActiveView = forcedView || activeSidebarView
  const [visitedViews, setVisitedViews] = useState<Set<string>>(() => {
    const seed = forcedView || activeSidebarView
    return seed ? new Set([seed]) : new Set()
  })
  const onAIActivateRef = useRef(onAIActivate)
  const onViewportOpenRef = useRef(onViewportOpen)

  useEffect(() => {
    onAIActivateRef.current = onAIActivate
  }, [onAIActivate])

  useEffect(() => {
    onViewportOpenRef.current = onViewportOpen
  }, [onViewportOpen])

  // Keep callbacks identity stable even when parent passes inline lambdas.
  const handleAIActivate = useCallback((ai: { ai_instance_id: string; name: string }) => {
    onAIActivateRef.current?.(ai)
  }, [])

  const handleViewportOpen = useCallback(() => {
    onViewportOpenRef.current?.()
  }, [])

  // Track visited views to mount them on demand
  useEffect(() => {
    if (effectiveSidebarOpen && effectiveActiveView) {
      setVisitedViews(prev => {
        if (prev.has(effectiveActiveView)) return prev
        const next = new Set(prev)
        next.add(effectiveActiveView)
        return next
      })
    }
  }, [effectiveActiveView, effectiveSidebarOpen])

  return (
    <div
      className="h-full min-h-0 w-full overflow-visible"
      hidden={!effectiveSidebarOpen}
      aria-hidden={!effectiveSidebarOpen}
    >
      {Object.entries(VIEW_COMPONENTS).map(([viewId, ViewComponent]) => {
        // If never visited, don't mount at all
        if (!visitedViews.has(viewId)) return null

        const isActive = effectiveSidebarOpen && effectiveActiveView === viewId
        return (
          <div
            key={viewId}
            hidden={!isActive}
            aria-hidden={!isActive}
            className="h-full min-h-0 overflow-visible"
          >
            <Suspense fallback={<div className="flex items-center justify-center h-full text-ide-muted">Loading...</div>}>
              <ViewComponent
                isActive={isActive}
                forceVisible={forceVisible}
                onAIActivate={viewId === 'ai' && onAIActivate ? handleAIActivate : undefined}
                viewportOpenScope={viewId === 'files' ? viewportOpenScope : undefined}
                onViewportOpen={viewId === 'files' && onViewportOpen ? handleViewportOpen : undefined}
              />
            </Suspense>
          </div>
        )
      })}
    </div>
  )
})

export default SideBarViewContainer

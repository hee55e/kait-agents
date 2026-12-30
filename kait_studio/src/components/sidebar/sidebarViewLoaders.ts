import type { ComponentType } from 'react'
import type { SidebarView } from '../../stores/uiStore'

export type SidebarViewId = SidebarView

type SidebarViewModule = { default: ComponentType<any> }
type SidebarViewLoader = () => Promise<SidebarViewModule>

export const SIDEBAR_VIEW_LOADERS: Record<SidebarViewId, SidebarViewLoader> = {
  files: () => import('./FileExplorerView'),
  ai: () => import('./Sidebar'),
  aiSessions: () => import('./AISessionHistoryView'),
  search: () => import('./SearchView'),
  plugins: () => import('./PluginsView'),
  skillsBoard: () => import('./SkillBoardView'),
}

export function preloadSidebarView(viewId: SidebarViewId): Promise<SidebarViewModule> {
  return SIDEBAR_VIEW_LOADERS[viewId]()
}

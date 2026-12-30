import type { SidebarViewId } from './sidebarViewLoaders'

// Collection-view drag, intentionally distinct from AI/entity and file payloads.
export const SIDEBAR_VIEW_DRAG_MIME = 'application/x-kait-sidebar-view'
export const SIDEBAR_DRAG_VIEWS: readonly SidebarViewId[] = ['ai', 'files', 'aiSessions', 'search', 'plugins']

export function hasSidebarViewDrag(data: DataTransfer | null | undefined): boolean {
  return Boolean(data && Array.from(data.types).includes(SIDEBAR_VIEW_DRAG_MIME))
}

export function readSidebarViewDrag(data: DataTransfer | null | undefined): SidebarViewId | null {
  if (!hasSidebarViewDrag(data)) return null
  const view = data!.getData(SIDEBAR_VIEW_DRAG_MIME)
  return SIDEBAR_DRAG_VIEWS.includes(view as SidebarViewId) ? view as SidebarViewId : null
}

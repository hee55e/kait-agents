import type { DragEvent as ReactDragEvent, MouseEvent as ReactMouseEvent, ReactNode, RefObject } from 'react'
import type { AICategoryTreeNode } from '../aiCategoryTree'

export type AIExplorerViewMode = 'list' | 'grid'

export interface AIExplorerAI {
  ai_instance_id: string
  name: string
  description?: string
  category?: string | null
  intelligence_category?: string | null
  profile?: {
    category?: string | null
  } | null
  profile_image_url?: string
  is_active?: boolean
  is_favorite?: boolean
  [key: string]: unknown
}

export interface AIListViewProps {
  noAIText: string
  uncategorizedLabel: string
  scrollContainerRef: RefObject<HTMLDivElement | null>
  /** Invalidates cached list geometry when content before the AI list changes. */
  layoutRevision?: string | number
  uncategorizedDropActive?: boolean
  onUncategorizedDragOver?: (event: ReactDragEvent<HTMLDivElement>) => void
  onUncategorizedDragLeave?: (event: ReactDragEvent<HTMLDivElement>) => void
  onUncategorizedDrop?: (event: ReactDragEvent<HTMLDivElement>) => void
  aiCategoryTree: {
    roots: AICategoryTreeNode<AIExplorerAI>[]
    uncategorized: AIExplorerAI[]
  }
  filteredAIs: AIExplorerAI[]
  renderAIItem: (ai: AIExplorerAI) => ReactNode
  renderAICategoryRow: (node: AICategoryTreeNode<AIExplorerAI>) => ReactNode
  isAICategoryExpanded: (node: AICategoryTreeNode<AIExplorerAI>) => boolean
  getAICategoryRowHeight: (node: AICategoryTreeNode<AIExplorerAI>) => number
}

export interface AIGridActionHandlers {
  onSelectAIById: (id: string) => void
  onEditAIById: (id: string) => void
  onExportAIById: (id: string) => void
  onDeleteAIById: (id: string) => void
  onContextMenuAIById: (event: ReactMouseEvent<HTMLElement>, id: string) => void
  onToggleSelectionById: (id: string) => void
  onToggleFavoriteId: (id: string) => void
}

export interface AIGridViewProps extends AIGridActionHandlers {
  filteredAIs: AIExplorerAI[]
  selectionMode: boolean
  selectedIds: Set<string>
  favorites: Set<string>
  currentAIId?: string
}

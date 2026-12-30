import { memo, useCallback, useEffect, useState } from 'react'
import { Grid2x2, List, type LucideIcon } from 'lucide-react'
import clsx from 'clsx'
import type { AIGridViewProps, AIListViewProps, AIExplorerViewMode } from './types'
import AIListView from './AIListView'
import AIGridView from './AIGridView'
import { useTranslation } from '../../../locales'
import { startWorkspaceInteractionFastPath } from '../../../utils/workspaceInteractionFastPath'

const AI_EXPLORER_VIEW_MODE_KEY = 'kait_sidebar_ai_explorer_view_mode'

function isSupportedAIExplorerMode(mode: string | null): mode is AIExplorerViewMode {
  return mode === 'list' || mode === 'grid'
}

interface AIExplorerContainerProps extends AIListViewProps, Pick<
  AIGridViewProps,
  | 'selectionMode'
  | 'selectedIds'
  | 'favorites'
  | 'currentAIId'
  | 'onSelectAIById'
  | 'onEditAIById'
  | 'onExportAIById'
  | 'onDeleteAIById'
  | 'onContextMenuAIById'
  | 'onToggleSelectionById'
  | 'onToggleFavoriteId'
> {
  icons: {
    treeCategory: LucideIcon
  }
}

function resolveInitialAIViewMode(): AIExplorerViewMode {
  try {
    const raw = localStorage.getItem(AI_EXPLORER_VIEW_MODE_KEY)
    if (isSupportedAIExplorerMode(raw)) return raw
  } catch {
    // ignore
  }
  return 'list'
}

function AIExplorerContainer({
  aiCategoryTree,
  filteredAIs,
  selectionMode,
  selectedIds,
  favorites,
  currentAIId,
  onDeleteAIById,
  onContextMenuAIById,
  onEditAIById,
  onExportAIById,
  onSelectAIById,
  onToggleSelectionById,
  onToggleFavoriteId,
  renderAIItem,
  noAIText,
  uncategorizedLabel,
  scrollContainerRef,
  layoutRevision,
  uncategorizedDropActive,
  onUncategorizedDragOver,
  onUncategorizedDragLeave,
  onUncategorizedDrop,
  renderAICategoryRow,
  isAICategoryExpanded,
  getAICategoryRowHeight,
  icons,
}: AIExplorerContainerProps) {
  const { t } = useTranslation()
  const [viewMode, setViewMode] = useState<AIExplorerViewMode>(resolveInitialAIViewMode)

  useEffect(() => {
    try {
      localStorage.setItem(AI_EXPLORER_VIEW_MODE_KEY, viewMode)
    } catch {
      // ignore
    }
  }, [viewMode])

  const handleViewMode = useCallback((mode: AIExplorerViewMode) => {
    if (mode === viewMode) return
    startWorkspaceInteractionFastPath()
    setViewMode(mode)
  }, [viewMode])

  return (
    <div className="ai-explorer-container space-y-2">
      <div className="ai-explorer-view-row">
        <div className="ai-explorer-view-toggle">
          <button
            type="button"
            onClick={() => handleViewMode('list')}
            aria-label={t('aiExplorer.viewMode.switchList')}
            aria-pressed={viewMode === 'list'}
            className={clsx(
              'ai-explorer-view-toggle__button',
              viewMode === 'list' && 'ai-explorer-view-toggle__button--active'
            )}
            title={t('aiExplorer.viewMode.listTitle')}
          >
            <List size={14} />
          </button>
          <button
            type="button"
            onClick={() => handleViewMode('grid')}
            aria-label={t('aiExplorer.viewMode.switchGrid')}
            aria-pressed={viewMode === 'grid'}
            className={clsx(
              'ai-explorer-view-toggle__button',
              viewMode === 'grid' && 'ai-explorer-view-toggle__button--active'
            )}
            title={t('aiExplorer.viewMode.gridTitle')}
          >
            <Grid2x2 size={14} />
          </button>
        </div>
      </div>

      {viewMode === 'list' ? (
        <AIListView
          aiCategoryTree={aiCategoryTree}
          filteredAIs={filteredAIs}
          noAIText={noAIText}
          uncategorizedLabel={uncategorizedLabel}
          scrollContainerRef={scrollContainerRef}
          layoutRevision={layoutRevision}
          uncategorizedDropActive={uncategorizedDropActive}
          onUncategorizedDragOver={onUncategorizedDragOver}
          onUncategorizedDragLeave={onUncategorizedDragLeave}
          onUncategorizedDrop={onUncategorizedDrop}
          renderAICategoryRow={renderAICategoryRow}
          isAICategoryExpanded={isAICategoryExpanded}
          getAICategoryRowHeight={getAICategoryRowHeight}
          renderAIItem={renderAIItem}
          TreeCategoryIcon={icons.treeCategory}
        />
      ) : (
        <AIGridView
          filteredAIs={filteredAIs}
          selectionMode={selectionMode}
          selectedIds={selectedIds}
          favorites={favorites}
          currentAIId={currentAIId}
          onSelectAIById={onSelectAIById}
          onEditAIById={onEditAIById}
          onExportAIById={onExportAIById}
          onDeleteAIById={onDeleteAIById}
          onContextMenuAIById={onContextMenuAIById}
          onToggleSelectionById={onToggleSelectionById}
          onToggleFavoriteId={onToggleFavoriteId}
        />
      )}
    </div>
  )
}

const MemoizedAIExplorerContainer = memo(AIExplorerContainer)
MemoizedAIExplorerContainer.displayName = 'AIExplorerContainer'

export default MemoizedAIExplorerContainer

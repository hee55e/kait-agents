import { memo, useMemo, type CSSProperties, type KeyboardEvent } from 'react'
import {
  CircleCheck,
  CircleDashed,
  Eye,
  Edit3,
  Download,
  Star,
  Trash2,
} from 'lucide-react'
import clsx from 'clsx'
import { useTranslation } from '../../../locales'
import { INTELLIGENCE_CATEGORY, formatIntelligenceCategoryLabel } from '../../../api/intelligenceTaxonomy.contract'
import { AIIdentityAvatar } from '../../ui/AIIdentityAvatar'
import { Tooltip } from '../../ui'
import SidebarAIProfileHoverCard from '../SidebarAIProfileHoverCard'
import type { AIExplorerAI, AIGridViewProps } from './types'

interface AIGridCardStyle extends CSSProperties {
  '--ai-grid-glow'?: string
  '--ai-grid-orbit'?: string
  '--ai-grid-edge'?: string
}

const GRID_VIEW_STYLE = 'grid-cols-[repeat(auto-fill,minmax(94px,1fr))]'
const ACTIVE_AURA_TINT = 'var(--accent-primary)'
const ACTIVE_ORBIT_TINT = 'var(--surface-selected)'
const ACTIVE_EDGE_TINT = 'color-mix(in oklab, var(--edge-selected) 72%, transparent)'
const OFFLINE_TINT = 'color-mix(in oklab, var(--text-muted) 42%, transparent)'
const OFFLINE_EDGE_TINT = 'color-mix(in oklab, var(--edge-subtle) 62%, transparent)'

function normalizeCategory(value?: string | null): string {
  if (!value) return INTELLIGENCE_CATEGORY.UNCATEGORIZED
  return value.trim() || INTELLIGENCE_CATEGORY.UNCATEGORIZED
}

function resolveAICategorySeed(ai: AIExplorerAI): string {
  const profileCategory = ai.profile && typeof ai.profile === 'object' ? ai.profile.category : null
  return normalizeCategory(
    ai.category || ai.intelligence_category || (typeof profileCategory === 'string' ? profileCategory : null)
  )
}

function resolveAICategoryRootSeed(seed: string): string {
  return normalizeCategory(seed.split('.').filter(Boolean)[0] || seed)
}

function normalizeAIActiveState(ai: AIExplorerAI): boolean {
  if (typeof ai.is_active === 'boolean') return ai.is_active
  return true
}

const AIGridView = memo(function AIGridView({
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
  onToggleFavoriteId,
  onToggleSelectionById,
}: AIGridViewProps) {
  const { t } = useTranslation()

  const orderedAIs = useMemo(() => {
    if (filteredAIs.length === 0) return []

    const groupedByRootCategory = new Map<string, AIExplorerAI[]>()

    for (const ai of filteredAIs) {
      const seed = resolveAICategoryRootSeed(resolveAICategorySeed(ai))
      const items = groupedByRootCategory.get(seed)
      if (items) {
        items.push(ai)
      } else {
        groupedByRootCategory.set(seed, [ai])
      }
    }

    const orderedGroups = Array.from(groupedByRootCategory.entries()).sort(([left], [right]) => {
      if (left === INTELLIGENCE_CATEGORY.UNCATEGORIZED) return 1
      if (right === INTELLIGENCE_CATEGORY.UNCATEGORIZED) return -1
      return left.localeCompare(right, undefined, { sensitivity: 'base' })
    })

    return orderedGroups.flatMap(([, group]) =>
      group.slice().sort((left, right) => {
        const leftFavorite = favorites.has(left.ai_instance_id)
        const rightFavorite = favorites.has(right.ai_instance_id)
        if (leftFavorite !== rightFavorite) return leftFavorite ? -1 : 1
        return left.name.localeCompare(right.name, undefined, { sensitivity: 'base' })
      })
    )
  }, [favorites, filteredAIs])

  if (orderedAIs.length === 0) {
    return (
      <div className="text-2xs text-ide-muted px-3 py-2">
        {t('aiExplorer.empty.noInstances')}
      </div>
    )
  }

  const renderAIGridCard = (ai: AIExplorerAI) => {
    const id = ai.ai_instance_id
    const active = normalizeAIActiveState(ai)
    const seed = resolveAICategorySeed(ai)
    const rootSeed = resolveAICategoryRootSeed(seed)
    const isSelected = selectedIds.has(id)
    const isCurrent = currentAIId ? id === currentAIId : false
    const isFavorite = favorites.has(id)
    const categoryLabel = rootSeed === INTELLIGENCE_CATEGORY.UNCATEGORIZED ? '' : formatIntelligenceCategoryLabel(rootSeed)
    const stateAria = active ? t('aiExplorer.grid.state.active') : t('aiExplorer.grid.state.inactive')
    const orbitTint = active ? ACTIVE_ORBIT_TINT : OFFLINE_TINT
    const auraTint = active ? ACTIVE_AURA_TINT : OFFLINE_TINT
    const edgeTint = active ? ACTIVE_EDGE_TINT : OFFLINE_EDGE_TINT

    const card = (
      <div
        role="button"
        tabIndex={0}
        onContextMenu={(event) => onContextMenuAIById(event, id)}
        onClick={() => {
          if (selectionMode) {
            onToggleSelectionById(id)
            return
          }
          onSelectAIById(id)
        }}
        onKeyDown={(event: KeyboardEvent<HTMLDivElement>) => {
          if (event.defaultPrevented) return
          if (event.key !== 'Enter' && event.key !== ' ') return

          event.preventDefault()
          if (selectionMode) {
            onToggleSelectionById(id)
            return
          }

          onSelectAIById(id)
        }}
        className={clsx(
          'ai-explorer-grid-card group relative flex flex-col items-center gap-2 min-w-0 transition-[transform,filter] duration-200',
          isCurrent && 'ai-explorer-grid-card--active',
          active ? 'ai-explorer-grid-card--running' : 'ai-explorer-grid-card--offline',
          selectionMode ? 'cursor-pointer' : 'hover:-translate-y-0.5'
        )}
        style={{
          '--ai-grid-glow': auraTint,
          '--ai-grid-orbit': orbitTint,
          '--ai-grid-edge': edgeTint,
        } as AIGridCardStyle}
        aria-label={t('aiExplorer.grid.cardAria', { name: ai.name, state: stateAria })}
      >
        {selectionMode && (
          <button
            type="button"
            onClick={(event) => {
              event.stopPropagation()
              onToggleSelectionById(id)
            }}
            className="ai-explorer-grid-select"
            title={t('aiExplorer.grid.actions.toggleSelect')}
            aria-label={t('aiExplorer.grid.actions.toggleSelectWithName', { name: ai.name })}
          >
            {isSelected ? <CircleCheck size={12} /> : <CircleDashed size={12} />}
          </button>
        )}

        <div className="ai-explorer-grid-orbit-wrap">
          <span
            className="ai-explorer-grid-orbit pointer-events-none"
            aria-hidden="true"
          />
          <span className="ai-explorer-grid-avatar-ring">
            <AIIdentityAvatar
              ai={ai}
              alt={ai.name}
              size={40}
              inactive={!active}
              className="ai-explorer-grid-avatar-image"
            />
          </span>
          {isCurrent && (
            <span
              className="ai-explorer-grid-current-badge"
              title={t('aiExplorer.grid.actions.currentAi')}
              aria-label={t('aiExplorer.grid.actions.currentAiWithName', { name: ai.name })}
            >
              <Eye size={10} strokeWidth={2.4} />
            </span>
          )}
          <span
            className={clsx(
              'ai-explorer-grid-status',
              active ? 'ai-explorer-grid-status--on' : 'ai-explorer-grid-status--off'
            )}
            aria-hidden="true"
          />
        </div>

        {/* 이름/카테고리 hover 공개는 카드 전체를 감싸는 profile hover card 툴팁 단일 오너 — native title 중복 금지 */}
        <div className="ai-explorer-grid-meta">
          <div className={clsx('ai-explorer-grid-name', isCurrent && 'ai-explorer-grid-name--active')}>
            {ai.name}
          </div>
          {categoryLabel ? (
            <span
              className={clsx('ai-explorer-grid-category-label', isCurrent && 'ai-explorer-grid-category-label--active')}
            >
              {categoryLabel}
            </span>
          ) : (
            <span className="ai-explorer-grid-category-label ai-explorer-grid-category-label--empty" aria-hidden="true">
              &nbsp;
            </span>
          )}
        </div>

        {!selectionMode && (
          <div className="ai-explorer-grid-actions">
            <div className="ai-explorer-grid-actions-panel">
              <button
                type="button"
                onClick={(event) => {
                  event.stopPropagation()
                  onToggleFavoriteId(id)
                }}
                className={clsx(
                  'ai-explorer-grid-action-btn',
                  isFavorite ? 'ai-explorer-grid-action-btn--favorite' : 'text-ide-muted'
                )}
                title={isFavorite ? t('aiExplorer.grid.actions.favoriteRemove') : t('aiExplorer.grid.actions.favoriteAdd')}
                aria-label={
                  isFavorite
                    ? t('aiExplorer.grid.actions.favoriteRemoveWithName', { name: ai.name })
                    : t('aiExplorer.grid.actions.favoriteAddWithName', { name: ai.name })
                }
              >
                <Star size={12} fill={isFavorite ? 'currentColor' : 'none'} />
              </button>
              <button
                type="button"
                onClick={(event) => {
                  event.stopPropagation()
                  onEditAIById(id)
                }}
                className="ai-explorer-grid-action-btn"
                title={t('aiExplorer.grid.actions.edit')}
                aria-label={t('aiExplorer.grid.actions.editWithName', { name: ai.name })}
              >
                <Edit3 size={12} />
              </button>
              <button
                type="button"
                onClick={(event) => {
                  event.stopPropagation()
                  onExportAIById(id)
                }}
                className="ai-explorer-grid-action-btn"
                title={t('aiExplorer.grid.actions.export')}
                aria-label={t('aiExplorer.grid.actions.exportWithName', { name: ai.name })}
              >
                <Download size={12} />
              </button>
              <button
                type="button"
                onClick={(event) => {
                  event.stopPropagation()
                  onDeleteAIById(id)
                }}
                className="ai-explorer-grid-action-btn ai-explorer-grid-action-btn--danger"
                title={t('aiExplorer.grid.actions.delete')}
                aria-label={t('aiExplorer.grid.actions.deleteWithName', { name: ai.name })}
              >
                <Trash2 size={12} />
              </button>
            </div>
          </div>
        )}
      </div>
    )

    return (
      <Tooltip
        key={`ai-grid-${id}`}
        content={(
          <SidebarAIProfileHoverCard
            name={ai.name}
            aiInstanceId={id}
            description={ai.description}
            profileImage={ai.profile_image_url}
            categoryLabel={categoryLabel || undefined}
            selected={isCurrent}
            favorite={isFavorite}
            selectedLabel={t('aiExplorer.grid.actions.currentAi')}
            favoriteLabel={t('aiExplorer.grid.actions.favoriteAdd')}
            fallbackDescription={t('aiExplorer.card.noDescription')}
          />
        )}
        placement="right"
        delay={220}
        offset={12}
        variant="profile-card"
      >
        {card}
      </Tooltip>
    )
  }

  return (
    <div className="p-2">
      <div className={clsx('grid', GRID_VIEW_STYLE, 'gap-2', 'ai-grid-color-grid')}>
        {orderedAIs.map(renderAIGridCard)}
      </div>
    </div>
  )
})

export default AIGridView

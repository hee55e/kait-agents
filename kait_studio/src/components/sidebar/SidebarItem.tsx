import { memo, useCallback, useMemo, useState } from 'react'
import type {
  DragEvent,
  ElementType,
  FocusEvent as ReactFocusEvent,
  HTMLAttributes,
  MouseEvent as ReactMouseEvent,
  ReactNode,
} from 'react'
import clsx from 'clsx'
import { CheckSquare, Download, Edit3, GripVertical, Square, Trash2, Star } from 'lucide-react'
import { AIIdentityAvatar } from '../ui/AIIdentityAvatar'
import { Tooltip, type TooltipVariant } from '../ui'
import { useTranslation } from '../../locales'
import SidebarAIProfileHoverCard, { type SidebarAIProfileHoverCardProps } from './SidebarAIProfileHoverCard'

// =============================================================================
// Types
// =============================================================================

export type SidebarItemVariant = 'default' | 'profile-card'

export interface SidebarItemProps extends Omit<HTMLAttributes<HTMLDivElement>, 'onClick'> {
  /** 아이템 ID */
  itemId?: string
  /** 라벨 */
  label: string
  /** 서브타이틀 */
  subtitle?: string
  /** 아이콘 컴포넌트 */
  icon: ElementType
  /** 프로필 이미지 URL */
  profileImage?: string
  /** Select 상태 */
  selected?: boolean
  /** 클릭 핸들러 */
  onClick?: () => void
  /** ID 기반 클릭 핸들러 */
  onClickId?: (id: string) => void
  /** 드래그 가능 여부 */
  draggable?: boolean
  /** 드래그 데이터 (application/json) */
  dragData?: string
  /** ID 기반 드래그 시작 핸들러 */
  onDragStartId?: (event: DragEvent<HTMLDivElement>, id: string) => void
  /** ID 기반 드래그 종료 핸들러 */
  onDragEndId?: (event: DragEvent<HTMLDivElement>, id: string) => void
  /** Edit 핸들러 */
  onEdit?: () => void
  /** ID 기반 Edit 핸들러 */
  onEditId?: (id: string) => void
  /** Export 핸들러 */
  onExport?: () => void
  /** ID 기반 Export 핸들러 */
  onExportId?: (id: string) => void
  /** Delete 핸들러 */
  onDelete?: () => void
  /** ID 기반 Delete 핸들러 */
  onDeleteId?: (id: string) => void
  /** ID 기반 우클릭 핸들러 */
  onContextMenuId?: (event: ReactMouseEvent<HTMLDivElement>, id: string) => void
  /** 즐겨찾기 여부 */
  isFavorite?: boolean
  /** 즐겨찾기 토글 핸들러 */
  onToggleFavorite?: () => void
  /** ID 기반 즐겨찾기 토글 핸들러 */
  onToggleFavoriteId?: (id: string) => void
  /** 아이콘 색상 클래스 */
  iconColor?: string
  /** Select 모드 */
  selectionMode?: boolean
  /** Select 여부 (Select 모드용) */
  isSelected?: boolean
  /** Select 토글 핸들러 */
  onToggleSelect?: () => void
  /** ID 기반 Select 토글 핸들러 */
  onToggleSelectId?: (id: string) => void
  /** 변형 스타일 */
  variant?: SidebarItemVariant
  /** 비활성(archived) 데이터 상태 — 그리드 뷰의 offline grayscale idiom을 리스트에서도 공유 */
  inactive?: boolean
  /** Primary 강조 (Smart Unit용) */
  isPrimary?: boolean
  /** Disable 여부 */
  disabled?: boolean
  /** Disable 사유 (hover title) */
  disabledReason?: string
  /** Optional rich tooltip content. Domain-specific markup should be composed by the caller. */
  tooltipContent?: ReactNode
  /** Profile tooltip data for AI rows. Keeps Sidebar from rebuilding tooltip JSX on every render. */
  profileTooltip?: SidebarAIProfileHoverCardProps
  /** Tooltip visual treatment. */
  tooltipVariant?: TooltipVariant
}

// =============================================================================
// SidebarItem Component
// =============================================================================

/**
 * SidebarItem - 사이드바 아이템 컴포넌트
 *
 * variant:
 * - 'default': 기본 리스트 아이템 (아이콘 + 텍스트)
 * - 'profile-card': AI Instance용 프로필 카드 (아바타 + 이름)
 */
function SidebarItem({
  itemId,
  label,
  subtitle,
  icon: Icon,
  profileImage,
  selected,
  onClick,
  onClickId,
  draggable,
  dragData,
  onDragStartId,
  onDragEndId,
  onEdit,
  onEditId,
  onExport,
  onExportId,
  onDelete,
  onDeleteId,
  onContextMenuId,
  isFavorite,
  onToggleFavorite,
  onToggleFavoriteId,
  iconColor = 'text-ide-muted',
  selectionMode,
  isSelected,
  onToggleSelect,
  onToggleSelectId,
  variant = 'default',
  inactive = false,
  isPrimary = false,
  disabled = false,
  disabledReason,
  tooltipContent,
  profileTooltip,
  tooltipVariant = 'default',
  title,
  className,
  ...props
}: SidebarItemProps) {
  const { t } = useTranslation()
  const {
    onDragStart: externalOnDragStart,
    onDragEnd: externalOnDragEnd,
    onMouseEnter: externalOnMouseEnter,
    onFocusCapture: externalOnFocusCapture,
    ...restProps
  } = props
  const [actionShelfMounted, setActionShelfMounted] = useState(false)

  const onClickResolved = useCallback(() => {
    if (disabled) return
    if (onClickId && itemId) {
      onClickId(itemId)
      return
    }
    onClick?.()
  }, [disabled, onClick, onClickId, itemId])

  const onEditResolved = useCallback(() => {
    if (disabled) return
    if (onEditId && itemId) {
      onEditId(itemId)
      return
    }
    onEdit?.()
  }, [disabled, onEdit, onEditId, itemId])

  const onExportResolved = useCallback(() => {
    if (disabled) return
    if (onExportId && itemId) {
      onExportId(itemId)
      return
    }
    onExport?.()
  }, [disabled, onExport, onExportId, itemId])

  const onDeleteResolved = useCallback(() => {
    if (disabled) return
    if (onDeleteId && itemId) {
      onDeleteId(itemId)
      return
    }
    onDelete?.()
  }, [disabled, onDelete, onDeleteId, itemId])

  const onToggleFavoriteResolved = useCallback(() => {
    if (disabled) return
    if (onToggleFavoriteId && itemId) {
      onToggleFavoriteId(itemId)
      return
    }
    onToggleFavorite?.()
  }, [disabled, onToggleFavorite, onToggleFavoriteId, itemId])

  const onToggleSelectResolved = useCallback(() => {
    if (disabled) return
    if (onToggleSelectId && itemId) {
      onToggleSelectId(itemId)
      return
    }
    onToggleSelect?.()
  }, [disabled, onToggleSelect, onToggleSelectId, itemId])

  const handleDragStart = useCallback((e: DragEvent<HTMLDivElement>): void => {
    if (disabled || !draggable || !dragData) {
      e.preventDefault()
      return
    }
    e.dataTransfer.setData('application/json', dragData)
    e.dataTransfer.effectAllowed = 'move'
    if (onDragStartId && itemId) {
      onDragStartId(e, itemId)
      return
    }
    externalOnDragStart?.(e)
  }, [disabled, dragData, draggable, externalOnDragStart, itemId, onDragStartId])

  const handleDragEnd = useCallback((e: DragEvent<HTMLDivElement>): void => {
    if (onDragEndId && itemId) {
      onDragEndId(e, itemId)
      return
    }
    externalOnDragEnd?.(e)
  }, [externalOnDragEnd, itemId, onDragEndId])

  const handleClick = useCallback((): void => {
    if (disabled) return
    if (selectionMode && (onToggleSelectId || onToggleSelect)) {
      onToggleSelectResolved()
      return
    }
    onClickResolved()
  }, [disabled, selectionMode, onToggleSelectId, onToggleSelect, onToggleSelectResolved, onClickResolved])

  const handleContextMenu = useCallback((event: ReactMouseEvent<HTMLDivElement>): void => {
    if (disabled || !onContextMenuId || !itemId) return
    event.preventDefault()
    event.stopPropagation()
    onContextMenuId(event, itemId)
  }, [disabled, itemId, onContextMenuId])

  const resolvedTitle = disabled ? (disabledReason || title) : (title ?? [label, subtitle].filter(Boolean).join('\n'))
  const resolvedTooltipContent = useMemo(() => {
    if (!profileTooltip) return tooltipContent
    return <SidebarAIProfileHoverCard {...profileTooltip} />
  }, [profileTooltip, tooltipContent])
  // Styled hover card와 native title이 동시에 뜨면 이중 표기 — 카드가 있으면 native title을 양보한다.
  const hasStyledTooltip = Boolean(resolvedTooltipContent) && !disabled
  const nativeTitle = hasStyledTooltip ? undefined : (resolvedTitle || undefined)
  const hasSecondaryActions = Boolean(onEdit || onEditId || onExport || onExportId || onDelete || onDeleteId)
  const hasDefaultActionShelf = Boolean(onEdit || onEditId || onDelete || onDeleteId || draggable)
  const hasFavoriteAction = Boolean(onToggleFavoriteId || onToggleFavorite)
  const shouldLazyMountActionShelf = !disabled && !selectionMode && (
    variant === 'profile-card' ? hasSecondaryActions : hasDefaultActionShelf
  )
  const shouldWarmInteractiveControls = !disabled && !selectionMode && (
    shouldLazyMountActionShelf || (hasFavoriteAction && !isFavorite)
  )
  const shouldRenderFavoriteButton = hasFavoriteAction && (
    isFavorite || actionShelfMounted || !shouldWarmInteractiveControls
  )

  const warmActionShelf = useCallback(() => {
    if (!shouldWarmInteractiveControls) return
    setActionShelfMounted(true)
  }, [shouldWarmInteractiveControls])

  const handleMouseEnter = useCallback((event: ReactMouseEvent<HTMLDivElement>): void => {
    externalOnMouseEnter?.(event)
    warmActionShelf()
  }, [externalOnMouseEnter, warmActionShelf])

  const handleFocusCapture = useCallback((event: ReactFocusEvent<HTMLDivElement>): void => {
    externalOnFocusCapture?.(event)
    warmActionShelf()
  }, [externalOnFocusCapture, warmActionShelf])

  // 즐겨찾기 버튼 렌더링 헬퍼
  const renderFavoriteBtn = (className?: string) => {
    if (disabled || selectionMode || (!onToggleFavoriteId && !onToggleFavorite)) return null
    const favoriteActionTitle = isFavorite
      ? t('aiInstanceEditor.actions.favoriteRemove')
      : t('aiInstanceEditor.actions.favoriteAdd')
    return (
      <button
        type="button"
        onClick={(e) => { e.stopPropagation(); onToggleFavoriteResolved() }}
        className={clsx(
          'btn-icon !p-1 inline-flex sidebar-favorite-action',
          isFavorite ? 'sidebar-favorite-action--active' : 'sidebar-favorite-action--idle',
          className
        )}
        title={favoriteActionTitle}
        aria-label={favoriteActionTitle}
      >
        <Star size={12} fill={isFavorite ? 'currentColor' : 'none'} />
      </button>
    )
  }

  const renderProfileCardItem = () => (
      <div
        className={clsx(
          'sidebar-item sidebar-ai-item group/sidebar-item overlay-anchor overlay-anchor--interactive',
          selected && !selectionMode && !disabled && 'sidebar-ai-item--selected',
          inactive && !disabled && 'sidebar-ai-item--inactive',
          selectionMode && !disabled && 'cursor-pointer',
          draggable && !selectionMode && !disabled && 'cursor-grab active:cursor-grabbing',
          disabled && 'opacity-55 cursor-not-allowed',
          className
        )}
        onClick={handleClick}
        onContextMenu={handleContextMenu}
        draggable={draggable === true && !disabled}
        onDragStart={handleDragStart}
        onDragEnd={handleDragEnd}
        onMouseEnter={handleMouseEnter}
        onFocusCapture={handleFocusCapture}
        aria-disabled={disabled}
        title={nativeTitle}
        {...restProps}
      >
        {/* Select 모드 체크박스 */}
        {selectionMode && (
          <button
            type="button"
            onClick={(e) => { e.stopPropagation(); onToggleSelectResolved() }}
            className="flex-shrink-0"
          >
            {isSelected ? (
              <CheckSquare size={16} className="text-ide-accent" />
            ) : (
              <Square size={16} className="text-ide-muted hover:text-ide-text" />
            )}
          </button>
        )}

        {/* AI 아바타 (미니멀) */}
        <div className="sidebar-ai-avatar">
          <AIIdentityAvatar
            aiInstanceId={itemId}
            profileImageUrl={profileImage}
            alt={label}
            size={24}
            inactive={inactive}
            imageShape="rounded"
          />
        </div>

        {/* 이름 + 설명 — hover 공개는 컨테이너 툴팁 단일 오너. 내부 native title은 styled tooltip과 이중 표기된다. */}
        <div className="sidebar-ai-copy">
          <div className="sidebar-ai-name">{label}</div>
          {subtitle && <div className="sidebar-ai-subtitle">{subtitle}</div>}
        </div>

        {/* 상시 정보는 별 1칸만 소유하고, 보조 액션은 hover/focus 때만 꼬리 위에 떠오른다. */}
        {!selectionMode && !disabled && (
          <>
            {shouldRenderFavoriteButton && (
              <div className="sidebar-ai-trailing">
                {renderFavoriteBtn(isFavorite ? 'overlay-reveal--visible' : 'overlay-reveal')}
              </div>
            )}
            {hasSecondaryActions && actionShelfMounted && (
              <div className="sidebar-ai-action-shelf overlay-reveal">
                {renderFavoriteBtn('overlay-reveal--visible')}
                {(onEdit || onEditId) && (
                  <button
                    type="button"
                    onClick={(e) => { e.stopPropagation(); onEditResolved() }}
                    className="btn-icon !p-1"
                    title="Edit"
                  >
                    <Edit3 size={12} />
                  </button>
                )}
                {(onExport || onExportId) && (
                  <button
                    type="button"
                    onClick={(e) => { e.stopPropagation(); onExportResolved() }}
                    className="btn-icon !p-1"
                    title="Export"
                  >
                    <Download size={12} />
                  </button>
                )}
                {(onDelete || onDeleteId) && (
                  <button
                    type="button"
                    onClick={(e) => { e.stopPropagation(); onDeleteResolved() }}
                    className="btn-icon !p-1 hover:!text-ide-error"
                    title="Delete"
                  >
                    <Trash2 size={12} />
                  </button>
                )}
              </div>
            )}
          </>
        )}
      </div>
  )

  // AI Instance용 프로필 스타일 (미니멀)
  if (variant === 'profile-card') {
    if (resolvedTooltipContent && !disabled) {
      return (
        <Tooltip content={resolvedTooltipContent} placement="right" delay={220} offset={12} variant={tooltipVariant}>
          {renderProfileCardItem()}
        </Tooltip>
      )
    }

    return renderProfileCardItem()
  }

  // 기본 리스트 아이템 스타일
  return (
    <div
      className={clsx(
        'sidebar-item sidebar-list-item group/sidebar-item overlay-anchor overlay-anchor--interactive flex items-center gap-2 px-2.5 py-1.5 mx-2 transition-[background-color,border-color,box-shadow,color] duration-150 border border-transparent',
        disabled
          ? 'opacity-55 cursor-not-allowed text-ide-muted'
          : selected && !selectionMode
            ? 'sidebar-item-selected text-ide-text'
            : 'hover:bg-ide-hover text-ide-text cursor-pointer',
        draggable && !disabled && 'cursor-grab active:cursor-grabbing',
        selectionMode && !disabled && 'cursor-pointer',
        isPrimary && 'list-item-primary',
        className
      )}
      onClick={handleClick}
      onContextMenu={handleContextMenu}
      draggable={draggable === true && !disabled}
      onDragStart={handleDragStart}
      onDragEnd={handleDragEnd}
      onMouseEnter={handleMouseEnter}
      onFocusCapture={handleFocusCapture}
      aria-disabled={disabled}
      title={resolvedTitle || undefined}
      {...restProps}
    >
      {/* Select 모드일 때 체크박스 */}
      {selectionMode && (
        <button
          onClick={(e) => { e.stopPropagation(); onToggleSelectResolved() }}
          className="flex-shrink-0"
        >
          {isSelected ? (
            <CheckSquare size={14} className="text-ide-accent" />
          ) : (
            <Square size={14} className="text-ide-muted hover:text-ide-text" />
          )}
        </button>
      )}

      {/* 아이콘 컨테이너 */}
      <div className={clsx(
        "sidebar-item-icon w-7 h-7 rounded-md flex items-center justify-center flex-shrink-0 transition-colors",
        selected && !selectionMode 
          ? "sidebar-item-icon-active" 
          : ""
      )}>
        <Icon size={14} className={clsx(iconColor)} />
      </div>

      {/* hover 공개는 컨테이너 title(resolvedTitle) 단일 오너 — 내부 native title 중복 금지 */}
      <div className="sidebar-list-copy">
        <div className="sidebar-list-name">{label}</div>
        {subtitle && (
          <div className="sidebar-list-subtitle">{subtitle}</div>
        )}
      </div>

      {/* 일반 모드일 때만 Edit/Delete 버튼 표시 */}
      {!selectionMode && !disabled && (
        <>
          {shouldRenderFavoriteButton && (
            <div className="sidebar-list-trailing">
              {renderFavoriteBtn(isFavorite ? 'overlay-reveal--visible' : 'overlay-reveal')}
            </div>
          )}
          {hasDefaultActionShelf && actionShelfMounted && (
            <div className="sidebar-list-action-shelf overlay-reveal">
              {renderFavoriteBtn('overlay-reveal--visible')}
              {(onEdit || onEditId) && (
                <button
                  type="button"
                  onClick={(e) => { e.stopPropagation(); onEditResolved() }}
                  className="btn-icon !p-1"
                  title="Edit"
                >
                  <Edit3 size={12} />
                </button>
              )}
              {(onDelete || onDeleteId) && (
                <button
                  type="button"
                  onClick={(e) => { e.stopPropagation(); onDeleteResolved() }}
                  className="btn-icon !p-1 hover:!text-ide-error"
                  title="Delete"
                >
                  <Trash2 size={12} />
                </button>
              )}
              {draggable && !onEdit && !onDelete && (
                <GripVertical size={12} className="overlay-reveal--visible" />
              )}
            </div>
          )}
        </>
      )}
    </div>
  )
}

function areProfileTooltipsEqual(
  previous?: SidebarAIProfileHoverCardProps,
  next?: SidebarAIProfileHoverCardProps
): boolean {
  if (previous === next) return true
  if (!previous || !next) return false
  return (
    previous.name === next.name &&
    previous.aiInstanceId === next.aiInstanceId &&
    previous.description === next.description &&
    previous.profileImage === next.profileImage &&
    previous.categoryLabel === next.categoryLabel &&
    previous.eyebrowLabel === next.eyebrowLabel &&
    previous.selected === next.selected &&
    previous.favorite === next.favorite &&
    previous.inactive === next.inactive &&
    previous.selectedLabel === next.selectedLabel &&
    previous.favoriteLabel === next.favoriteLabel &&
    previous.inactiveLabel === next.inactiveLabel &&
    previous.fallbackDescription === next.fallbackDescription
  )
}

function areSidebarItemPropsEqual(
  previous: Readonly<SidebarItemProps>,
  next: Readonly<SidebarItemProps>
): boolean {
  if (previous === next) return true

  const previousKeys = Object.keys(previous) as Array<keyof SidebarItemProps>
  const nextKeys = Object.keys(next) as Array<keyof SidebarItemProps>
  if (previousKeys.length !== nextKeys.length) return false

  for (const key of previousKeys) {
    if (!(key in next)) return false
    if (key === 'profileTooltip') {
      if (!areProfileTooltipsEqual(previous.profileTooltip, next.profileTooltip)) return false
      continue
    }
    if (previous[key] !== next[key]) return false
  }

  return true
}

const MemoizedSidebarItem = memo(SidebarItem, areSidebarItemPropsEqual)
export default MemoizedSidebarItem

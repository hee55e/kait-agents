import { memo, type ReactNode, type HTMLAttributes, type ElementType } from 'react'
import clsx from 'clsx'
import { CheckSquare, ChevronRight, Plus, X } from 'lucide-react'
import { useTranslation } from '../../locales'

// =============================================================================
// Types
// =============================================================================

export interface SectionProps extends Omit<HTMLAttributes<HTMLDivElement>, 'title'> {
  /** 섹션 제목 */
  title: string
  /** 아이콘 컴포넌트 */
  icon: ElementType
  /** 확장 상태 */
  expanded: boolean
  /** 토글 핸들러 */
  onToggle: () => void
  /** 아이템 개수 */
  count?: number
  /** Add 버튼 핸들러 */
  onAdd?: () => void
  /** 아이콘 색상 클래스 */
  iconColor?: string
  /** 헤더 우측에 항상 노출할 도메인 액션 */
  headerActions?: ReactNode

  /** 좁은 패널에서 헤더 본문 간격을 압축 */
  compactHeaderSpacing?: boolean
  /** Select 모드 */
  selectionMode?: boolean
  /** Select 모드 토글 핸들러 */
  onToggleSelectionMode?: () => void
  /** Select된 아이템 개수 */
  selectedCount?: number
  /** Select All/Clear 핸들러 */
  onSelectAll?: () => void
  /** 일괄 Delete 핸들러 */
  onBulkDelete?: () => void
  /** 자식 요소 */
  children?: ReactNode
}

// =============================================================================
// Section Component
// =============================================================================

/**
 * Section - 사이드바 섹션 컴포넌트
 */
function Section({
  title,
  icon: Icon,
  expanded,
  onToggle,
  count,
  onAdd,
  iconColor = 'text-ide-muted',
  headerActions,

  compactHeaderSpacing,
  selectionMode,
  onToggleSelectionMode,
  selectedCount,
  onSelectAll,
  onBulkDelete,
  children,
  className,
  ...props
}: SectionProps) {
  const { t } = useTranslation()

  return (
    <div className={clsx('section', className)} data-expanded={expanded ? 'true' : 'false'} {...props}>
      <div className="section-header group overlay-anchor overlay-anchor--interactive overlay-anchor--pad-end-md" onClick={onToggle} role="button" tabIndex={0}>
        <div className={clsx('flex min-w-0 flex-1 items-center', compactHeaderSpacing ? 'gap-1.5' : 'gap-2')}>
          <ChevronRight
            size={12}
            className={clsx(
              'text-ide-muted transition-transform duration-150',
              expanded && 'rotate-90'
            )}
          />
          <Icon size={12} className={iconColor} />
          <span className="truncate">{title}</span>
          {count !== undefined && (
            <span className="section-count shrink-0 text-[0.625rem] text-ide-muted px-1 py-0 rounded-sm">
              {count}
            </span>
          )}
          {selectionMode && selectedCount !== undefined && selectedCount > 0 && (
            <span className="shrink-0 text-[0.625rem] text-ide-accent px-1 py-0 rounded-sm font-medium">
              {t('sidebar.section.selectedCount', { count: selectedCount })}
            </span>
          )}
        </div>
        {headerActions && (
          <div className="section-header-actions" onClick={(event) => event.stopPropagation()}>
            {headerActions}
          </div>
        )}
        {(onToggleSelectionMode || onAdd) && (
          <div className={clsx('overlay-rail overlay-rail--end', selectionMode ? 'overlay-reveal--visible' : 'overlay-reveal')}>
            {/* Select 모드 토글 */}
            {onToggleSelectionMode && (
              <button
                onClick={(e) => {
                  e.stopPropagation()
                  onToggleSelectionMode()
                }}
                className={clsx(
                  'btn-icon !p-1 inline-flex',
                  selectionMode ? 'text-ide-accent' : 'text-ide-muted hover:text-ide-text'
                )}
                title={selectionMode ? t('sidebar.section.exitSelectionMode') : t('sidebar.section.selectionMode')}
              >
                {selectionMode ? <X size={12} /> : <CheckSquare size={12} />}
              </button>
            )}
            {onAdd && (
              <button
                onClick={(e) => {
                  e.stopPropagation()
                  onAdd()
                }}
                className="btn-icon !p-1 inline-flex text-ide-muted hover:text-ide-text"
                title={`Add ${title}`}
              >
                <Plus size={12} />
              </button>
            )}
          </div>
        )}
      </div>
      {expanded && (
        <div className="section-content pb-2">
          {/* Select 모드일 때 컨트롤 바 */}
          {selectionMode && (
            <div className="px-2.5 py-1.5 mx-1 rounded-md flex items-center justify-between">
              <button
                onClick={(e) => {
                  e.stopPropagation()
                  onSelectAll?.()
                }}
                className="text-xs text-ide-muted hover:text-ide-text transition-colors"
              >
                {t('sidebar.section.selectAllToggle')}
              </button>
              {selectedCount !== undefined && selectedCount > 0 && (
                <button
                  onClick={(e) => {
                    e.stopPropagation()
                    onBulkDelete?.()
                  }}
                  className="text-xs text-ide-error hover:opacity-80 transition-colors font-medium"
                >
                  {t('sidebar.section.deleteSelected')}
                </button>
              )}
            </div>
          )}
          {children}
        </div>
      )}
    </div>
  )
}

export default memo(Section)

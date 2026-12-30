import { memo, type ReactNode, type HTMLAttributes } from 'react'
import clsx from 'clsx'
import { ChevronRight } from 'lucide-react'

// =============================================================================
// Types
// =============================================================================

export interface PropertySectionProps extends Omit<HTMLAttributes<HTMLDivElement>, 'title'> {
  /** 섹션 제목 */
  title: string
  /** 확장 상태 */
  expanded: boolean
  /** 토글 핸들러 */
  onToggle: () => void
  /** 자식 요소 */
  children: ReactNode
}

// =============================================================================
// PropertySection Component
// =============================================================================

/**
 * PropertySection - 접이식 속성 섹션 컴포넌트
 *
 * @example
 * <PropertySection title="Settings" expanded={isExpanded} onToggle={() => setExpanded(!isExpanded)}>
 *   <PropertyField label="Name">...</PropertyField>
 * </PropertySection>
 */
function PropertySection({
  title,
  expanded,
  onToggle,
  children,
  className,
  ...props
}: PropertySectionProps) {
  return (
    <div className={clsx('card !p-0 overflow-hidden', className)} {...props}>
      <button
        onClick={onToggle}
        className="w-full px-3 py-2.5 flex items-center justify-between bg-ide-panel hover:bg-ide-hover transition-colors"
      >
        <span className="text-sm font-medium text-ide-text">{title}</span>
        <ChevronRight
          size={14}
          className={clsx('text-ide-muted transition-transform duration-150', expanded && 'rotate-90')}
        />
      </button>
      {expanded && (
        <div className="p-3 space-y-3 bg-ide-sidebar border-t border-ide-border animate-fade-in">
          {children}
        </div>
      )}
    </div>
  )
}

export default memo(PropertySection)

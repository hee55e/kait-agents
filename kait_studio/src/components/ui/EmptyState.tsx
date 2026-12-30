import { memo, forwardRef, type ReactNode, type HTMLAttributes, type MouseEventHandler } from 'react'
import clsx from 'clsx'
import { Button } from './Button'

// =============================================================================
// Types
// =============================================================================

export type EmptyStateVariant = 'default' | 'gradient'
export type EmptyStateSize = 'sm' | 'md' | 'lg'

export interface EmptyStateProps extends HTMLAttributes<HTMLDivElement> {
  /** 아이콘 */
  icon?: ReactNode
  /** 제목 */
  title?: string
  /** 설명 */
  description?: string
  /** 커스텀 액션 컴포넌트 */
  action?: ReactNode
  /** 액션 버튼 라벨 (action 대신 사용) */
  actionLabel?: string
  /** 액션 버튼 클릭 핸들러 (actionLabel과 함께 사용) */
  onAction?: MouseEventHandler<HTMLButtonElement>
  /** 스타일 변형 */
  variant?: EmptyStateVariant
  /** 크기 */
  size?: EmptyStateSize
}

export interface EmptyStateCompactProps extends HTMLAttributes<HTMLDivElement> {
  /** 아이콘 */
  icon?: ReactNode
  /** 메시지 */
  message: string
}

// =============================================================================
// Constants
// =============================================================================

const sizeClasses: Record<EmptyStateSize, string> = {
  sm: 'py-6',
  md: 'py-12',
  lg: 'py-16',
}

const iconSizeClasses: Record<EmptyStateSize, string> = {
  sm: 'w-12 h-12',
  md: 'w-16 h-16',
  lg: 'w-20 h-20',
}

// =============================================================================
// EmptyState Component
// =============================================================================

/**
 * EmptyState Component
 *
 * 빈 상태 표시 컴포넌트
 *
 * @example
 * <EmptyState
 *   icon={<Inbox size={32} />}
 *   title="No items yet"
 *   description="Create your first item to get started"
 *   action={<Button variant="primary">Create</Button>}
 * />
 */
const EmptyState = forwardRef<HTMLDivElement, EmptyStateProps>(function EmptyState(
  {
    icon,
    title,
    description,
    action,
    actionLabel,
    onAction,
    variant = 'default',
    size = 'md',
    className,
    ...props
  },
  ref
) {
  return (
    <div
      ref={ref}
      className={clsx('empty-state', sizeClasses[size], className)}
      {...props}
    >
      {icon && (
        <div
          className={clsx(
            'mx-auto mb-4 rounded-2xl flex items-center justify-center',
            iconSizeClasses[size],
            variant === 'gradient' ? 'empty-state-icon-gradient' : 'empty-state-icon'
          )}
        >
          {icon}
        </div>
      )}
      {title && <h3 className="empty-state-title">{title}</h3>}
      {description && <p className="empty-state-description max-w-sm mx-auto">{description}</p>}
      {(action || (actionLabel && onAction)) && (
        <div className="mt-4">
          {action || (
            <Button variant="primary" onClick={onAction}>
              {actionLabel}
            </Button>
          )}
        </div>
      )}
    </div>
  )
})

// =============================================================================
// EmptyStateCompact Component
// =============================================================================

/**
 * EmptyStateCompact Component
 *
 * 컴팩트한 빈 상태 표시 (리스트 등에서 사용)
 */
const EmptyStateCompact = memo(function EmptyStateCompact({
  icon,
  message,
  className,
}: EmptyStateCompactProps) {
  return (
    <div
      className={clsx(
        'flex flex-col items-center justify-center py-8 text-center text-ide-muted',
        className
      )}
    >
      {icon && <div className="mb-2 opacity-50">{icon}</div>}
      <p className="text-sm">{message}</p>
    </div>
  )
})

// =============================================================================
// Exports
// =============================================================================

export default memo(EmptyState)
export { EmptyState, EmptyStateCompact }

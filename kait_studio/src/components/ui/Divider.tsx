import { memo, forwardRef, type ReactNode, type HTMLAttributes } from 'react'
import clsx from 'clsx'

// =============================================================================
// Types
// =============================================================================

export type DividerOrientation = 'horizontal' | 'vertical'
export type DividerSpacing = 'none' | 'xs' | 'sm' | 'md' | 'lg' | 'xl'

export interface DividerProps extends HTMLAttributes<HTMLDivElement> {
  /** 구분선 방향 */
  orientation?: DividerOrientation
  /** 라벨 텍스트 (horizontal 전용) */
  label?: ReactNode
  /** 간격 크기 */
  spacing?: DividerSpacing
}

// =============================================================================
// Constants
// =============================================================================

const getSpacingClass = (spacing: DividerSpacing, orientation: DividerOrientation): string => {
  const spacingClasses: Record<DividerSpacing, Record<DividerOrientation, string>> = {
    none: { horizontal: '', vertical: '' },
    xs: { horizontal: 'my-1', vertical: 'mx-1' },
    sm: { horizontal: 'my-2', vertical: 'mx-2' },
    md: { horizontal: 'my-3', vertical: 'mx-3' },
    lg: { horizontal: 'my-4', vertical: 'mx-4' },
    xl: { horizontal: 'my-6', vertical: 'mx-6' },
  }
  return spacingClasses[spacing][orientation]
}

// =============================================================================
// Divider Component
// =============================================================================

/**
 * Divider Component
 *
 * 구분선 컴포넌트
 *
 * @example
 * <Divider />
 * <Divider orientation="vertical" />
 * <Divider label="OR" />
 * <Divider spacing="lg" />
 */
const Divider = forwardRef<HTMLDivElement, DividerProps>(function Divider(
  {
    orientation = 'horizontal',
    label,
    spacing = 'md',
    className,
    ...props
  },
  ref
) {
  const spacingClass = getSpacingClass(spacing, orientation)

  // Vertical divider
  if (orientation === 'vertical') {
    return (
      <div
        ref={ref}
        className={clsx('divider-vertical', spacingClass, className)}
        role="separator"
        aria-orientation="vertical"
        {...props}
      />
    )
  }

  // Horizontal divider with label
  if (label) {
    return (
      <div
        ref={ref}
        className={clsx('flex items-center gap-3', spacingClass, className)}
        role="separator"
        {...props}
      >
        <div className="flex-1 h-px bg-ide-border" />
        <span className="text-xs text-ide-muted font-medium">{label}</span>
        <div className="flex-1 h-px bg-ide-border" />
      </div>
    )
  }

  // Horizontal divider without label
  return (
    <div
      ref={ref}
      className={clsx('divider', spacingClass, className)}
      role="separator"
      aria-orientation="horizontal"
      {...props}
    />
  )
})

// =============================================================================
// Exports
// =============================================================================

export default memo(Divider)
export { Divider }

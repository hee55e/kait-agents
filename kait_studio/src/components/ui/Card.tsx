import { forwardRef, memo, type ReactNode, type HTMLAttributes, type MouseEventHandler } from 'react'
import clsx from 'clsx'

// =============================================================================
// Types
// =============================================================================

export type CardVariant = 'default' | 'outlined' | 'filled' | 'glass'
export type CardPadding = 'none' | 'xs' | 'sm' | 'md' | 'lg' | 'xl'

export interface CardProps extends HTMLAttributes<HTMLDivElement> {
  /** 카드 내용 */
  children?: ReactNode
  /** 카드 스타일 변형 */
  variant?: CardVariant
  /** 호버 효과 */
  hoverable?: boolean
  /** 패딩 크기 */
  padding?: CardPadding
  /** 클릭 핸들러 */
  onClick?: MouseEventHandler<HTMLDivElement>
}

export interface CardHeaderProps extends HTMLAttributes<HTMLDivElement> {
  /** 헤더 내용 */
  children?: ReactNode
  /** 액션 버튼 영역 */
  actions?: ReactNode
}

export interface CardTitleProps extends HTMLAttributes<HTMLHeadingElement> {
  /** 제목 */
  children?: ReactNode
}

export interface CardDescriptionProps extends HTMLAttributes<HTMLParagraphElement> {
  /** 설명 */
  children?: ReactNode
}

export interface CardContentProps extends HTMLAttributes<HTMLDivElement> {
  /** 컨텐츠 */
  children?: ReactNode
}

export interface CardFooterProps extends HTMLAttributes<HTMLDivElement> {
  /** 푸터 내용 */
  children?: ReactNode
}

// =============================================================================
// Constants
// =============================================================================

const variantClasses: Record<CardVariant, string> = {
  default: 'card',
  outlined: 'bg-transparent border border-ide-border rounded-xl',
  filled: 'bg-ide-panel border-0 rounded-xl',
  glass: 'glass-panel',
}

const paddingClasses: Record<CardPadding, string> = {
  none: '!p-0',
  xs: '!p-2',
  sm: '!p-3',
  md: '', // 기본값
  lg: '!p-5',
  xl: '!p-6',
}

// =============================================================================
// Card Component
// =============================================================================

/**
 * Card Component
 *
 * 콘텐츠 컨테이너 - 다양한 변형 지원
 *
 * @example
 * <Card>Basic Card</Card>
 * <Card hoverable>Hoverable Card</Card>
 * <Card variant="outlined">Outlined Card</Card>
 * <Card padding="lg">Large Padding Card</Card>
 */
const Card = forwardRef<HTMLDivElement, CardProps>(function Card(
  {
    children,
    variant = 'default',
    hoverable = false,
    padding = 'md',
    className,
    onClick,
    ...props
  },
  ref
) {
  return (
    <div
      ref={ref}
      className={clsx(
        hoverable ? 'card-hover' : variantClasses[variant],
        paddingClasses[padding],
        onClick && 'cursor-pointer',
        className
      )}
      onClick={onClick}
      {...props}
    >
      {children}
    </div>
  )
})

// =============================================================================
// CardHeader Component
// =============================================================================

/**
 * CardHeader Component
 *
 * 카드 헤더 영역
 */
const CardHeader = forwardRef<HTMLDivElement, CardHeaderProps>(function CardHeader(
  { children, className, actions, ...props },
  ref
) {
  return (
    <div
      ref={ref}
      className={clsx(
        'flex items-center justify-between pb-3 mb-3 border-b border-ide-border',
        className
      )}
      {...props}
    >
      <div className="flex items-center gap-2">{children}</div>
      {actions && <div className="flex items-center gap-1">{actions}</div>}
    </div>
  )
})

// =============================================================================
// CardTitle Component
// =============================================================================

/**
 * CardTitle Component
 */
const CardTitle = forwardRef<HTMLHeadingElement, CardTitleProps>(function CardTitle(
  { children, className, ...props },
  ref
) {
  return (
    <h3
      ref={ref}
      className={clsx('text-sm font-semibold text-ide-text', className)}
      {...props}
    >
      {children}
    </h3>
  )
})

// =============================================================================
// CardDescription Component
// =============================================================================

/**
 * CardDescription Component
 */
const CardDescription = forwardRef<HTMLParagraphElement, CardDescriptionProps>(function CardDescription(
  { children, className, ...props },
  ref
) {
  return (
    <p
      ref={ref}
      className={clsx('text-xs text-ide-muted', className)}
      {...props}
    >
      {children}
    </p>
  )
})

// =============================================================================
// CardContent Component
// =============================================================================

/**
 * CardContent Component
 */
const CardContent = forwardRef<HTMLDivElement, CardContentProps>(function CardContent(
  { children, className, ...props },
  ref
) {
  return (
    <div ref={ref} className={clsx('space-y-3', className)} {...props}>
      {children}
    </div>
  )
})

// =============================================================================
// CardFooter Component
// =============================================================================

/**
 * CardFooter Component
 */
const CardFooter = forwardRef<HTMLDivElement, CardFooterProps>(function CardFooter(
  { children, className, ...props },
  ref
) {
  return (
    <div
      ref={ref}
      className={clsx(
        'flex items-center justify-end gap-2 pt-3 mt-3 border-t border-ide-border',
        className
      )}
      {...props}
    >
      {children}
    </div>
  )
})

// =============================================================================
// Exports
// =============================================================================

export default memo(Card)
export { Card, CardHeader, CardTitle, CardDescription, CardContent, CardFooter }

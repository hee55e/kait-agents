import { memo, forwardRef, type ReactNode, type HTMLAttributes, type SVGAttributes } from 'react'
import clsx from 'clsx'

// =============================================================================
// Types
// =============================================================================

export type SpinnerSize = 'xs' | 'sm' | 'md' | 'lg' | 'xl'
export type SpinnerColor = 'accent' | 'muted' | 'white' | 'current'
export type SkeletonVariant = 'rectangular' | 'circle' | 'text'

export interface SpinnerProps extends SVGAttributes<SVGSVGElement> {
  /** 스피너 크기 */
  size?: SpinnerSize
  /** 스피너 색상 */
  color?: SpinnerColor
}

export interface LoadingOverlayProps extends HTMLAttributes<HTMLDivElement> {
  /** 로딩 메시지 */
  message?: string
}

export interface LoadingTextProps extends HTMLAttributes<HTMLDivElement> {
  /** 로딩 텍스트 */
  children?: ReactNode
}

export interface SkeletonProps extends HTMLAttributes<HTMLDivElement> {
  /** 스켈레톤 형태 */
  variant?: SkeletonVariant
  /** 너비 */
  width?: number | string
  /** 높이 */
  height?: number | string
  /** 원형 크기 (variant="circle" 전용) */
  size?: number
  /** 텍스트 라인 수 (variant="text" 전용) */
  lines?: number
}

export type SkeletonCardProps = HTMLAttributes<HTMLDivElement>

export interface SkeletonListProps extends HTMLAttributes<HTMLDivElement> {
  /** 아이템 개수 */
  count?: number
}

// =============================================================================
// Constants
// =============================================================================

const spinnerSizeClasses: Record<SpinnerSize, string> = {
  xs: 'w-3 h-3',
  sm: 'w-4 h-4',
  md: 'w-5 h-5',
  lg: 'w-6 h-6',
  xl: 'w-8 h-8',
}

const spinnerColorClasses: Record<SpinnerColor, string> = {
  accent: 'text-ide-accent',
  muted: 'text-ide-muted',
  white: 'text-white',
  current: 'text-current',
}

// =============================================================================
// Spinner Component
// =============================================================================

/**
 * Spinner Component
 *
 * 로딩 스피너
 *
 * @example
 * <Spinner />
 * <Spinner size="lg" color="accent" />
 */
const Spinner = memo(function Spinner({
  size = 'md',
  color = 'accent',
  className,
  ...props
}: SpinnerProps) {
  return (
    <svg
      className={clsx(
        'animate-spin',
        spinnerSizeClasses[size],
        spinnerColorClasses[color],
        className
      )}
      viewBox="0 0 24 24"
      fill="none"
      {...props}
    >
      <circle
        className="opacity-20"
        cx="12"
        cy="12"
        r="10"
        stroke="currentColor"
        strokeWidth="3"
        strokeLinecap="round"
      />
      <path
        className="opacity-100"
        stroke="currentColor"
        strokeWidth="3"
        strokeLinecap="round"
        d="M12 2a10 10 0 0 1 10 10"
      />
    </svg>
  )
})

// =============================================================================
// LoadingOverlay Component
// =============================================================================

/**
 * LoadingOverlay Component
 *
 * 전체 영역 로딩 오버레이
 */
const LoadingOverlay = memo(function LoadingOverlay({
  message,
  className,
}: LoadingOverlayProps) {
  return (
    <div
      className={clsx(
        'absolute inset-0 flex flex-col items-center justify-center backdrop-blur-sm z-overlay',
        className
      )}
    >
      <Spinner size="lg" />
      {message && (
        <p className="mt-3 text-sm text-ide-muted animate-fade-in">{message}</p>
      )}
    </div>
  )
})

// =============================================================================
// LoadingText Component
// =============================================================================

/**
 * LoadingText Component
 *
 * 텍스트와 함께 표시되는 로딩
 */
const LoadingText = memo(function LoadingText({
  children,
  className,
}: LoadingTextProps) {
  return (
    <div className={clsx('loading-text', className)}>
      <Spinner size="sm" />
      <span>{children}</span>
    </div>
  )
})

// =============================================================================
// Skeleton Component
// =============================================================================

/**
 * Skeleton Component
 *
 * 콘텐츠 로딩 스켈레톤
 *
 * @example
 * <Skeleton width={200} height={20} />
 * <Skeleton variant="circle" size={40} />
 * <Skeleton variant="text" lines={3} />
 */
const Skeleton = forwardRef<HTMLDivElement, SkeletonProps>(function Skeleton(
  {
    variant = 'rectangular',
    width,
    height,
    size,
    lines = 1,
    className,
    ...props
  },
  ref
) {
  // Circle variant
  if (variant === 'circle') {
    return (
      <div
        ref={ref}
        className={clsx('skeleton rounded-full', className)}
        style={{
          width: size || width || 40,
          height: size || height || 40,
        }}
        {...props}
      />
    )
  }

  // Text variant
  if (variant === 'text') {
    return (
      <div className={clsx('space-y-2', className)}>
        {Array.from({ length: lines }).map((_, i) => (
          <div
            key={i}
            ref={i === 0 ? ref : undefined}
            className="skeleton h-4"
            style={{ width: i === lines - 1 ? '60%' : '100%' }}
            {...props}
          />
        ))}
      </div>
    )
  }

  // Rectangular variant (default)
  return (
    <div
      ref={ref}
      className={clsx('skeleton', className)}
      style={{ width, height }}
      {...props}
    />
  )
})

// =============================================================================
// SkeletonCard Component
// =============================================================================

/**
 * SkeletonCard Component
 *
 * 카드 형태의 스켈레톤
 */
const SkeletonCard = memo(function SkeletonCard({ className }: SkeletonCardProps) {
  return (
    <div className={clsx('card space-y-3', className)}>
      <div className="flex items-center gap-3">
        <Skeleton variant="circle" size={32} />
        <Skeleton variant="text" lines={1} className="flex-1" />
      </div>
      <Skeleton variant="text" lines={2} />
      <Skeleton height={60} />
    </div>
  )
})

// =============================================================================
// SkeletonList Component
// =============================================================================

/**
 * SkeletonList Component
 *
 * 리스트 형태의 스켈레톤
 */
const SkeletonList = memo(function SkeletonList({
  count = 3,
  className,
}: SkeletonListProps) {
  return (
    <div className={clsx('space-y-2', className)}>
      {Array.from({ length: count }).map((_, i) => (
        <div key={i} className="flex items-center gap-3 px-3 py-2">
          <Skeleton variant="circle" size={24} />
          <Skeleton height={16} className="flex-1" />
        </div>
      ))}
    </div>
  )
})

// =============================================================================
// Exports
// =============================================================================

export { Spinner, LoadingOverlay, LoadingText, Skeleton, SkeletonCard, SkeletonList }

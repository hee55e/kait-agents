import { memo, forwardRef, type ReactNode, type HTMLAttributes } from 'react'
import clsx from 'clsx'

// =============================================================================
// Types
// =============================================================================

export type BadgeColor =
  | 'gray'
  | 'purple'
  | 'blue'
  | 'green'
  | 'yellow'
  | 'orange'
  | 'cyan'
  | 'emerald'
  | 'red'
  | 'openai'
  | 'anthropic'
  | 'google'

export type BadgeSize = 'xs' | 'sm' | 'md' | 'lg'
export type DotColor = 'green' | 'yellow' | 'red' | 'blue' | 'gray'

export interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  children?: ReactNode
  color?: BadgeColor
  variant?: 'subtle' | 'solid'
  size?: BadgeSize
  icon?: ReactNode
  dot?: boolean
  dotColor?: DotColor
}

export type StatusType =
  | 'success'
  | 'active'
  | 'warning'
  | 'pending'
  | 'error'
  | 'failed'
  | 'inactive'
  | 'idle'

export interface StatusBadgeProps extends Omit<HTMLAttributes<HTMLSpanElement>, 'color'> {
  status: StatusType
  label?: string
  showDot?: boolean
}

export type ProviderType =
  | 'openai'
  | 'anthropic'
  | 'google'
  | 'deepseek'
  | 'custom'

export interface ProviderBadgeProps extends Omit<HTMLAttributes<HTMLSpanElement>, 'color'> {
  provider: string
  showLabel?: boolean
}

export interface CountBadgeProps extends HTMLAttributes<HTMLSpanElement> {
  count: number
  max?: number
  color?: 'red' | 'blue' | 'gray'
}

// =============================================================================
// Constants
// =============================================================================

const colorClasses: Record<BadgeColor, string> = {
  gray: 'badge-gray',
  purple: 'badge-purple',
  blue: 'badge-blue',
  green: 'badge-green',
  yellow: 'badge-yellow',
  orange: 'badge-orange',
  cyan: 'badge-cyan',
  emerald: 'badge-emerald',
  red: 'badge-red',
  openai: 'badge-openai',
  anthropic: 'badge-anthropic',
  google: 'badge-google',
}

const sizeClasses: Record<BadgeSize, string> = {
  xs: 'px-1.5 py-0.5 text-2xs',
  sm: 'px-2 py-0.5 text-2xs',
  md: '', // 기본 badge 클래스
  lg: 'px-2.5 py-1 text-sm',
}

const dotColorClasses: Record<DotColor, string> = {
  green: 'bg-ide-success',
  yellow: 'bg-ide-warning',
  red: 'bg-ide-error',
  blue: 'bg-ide-accent',
  gray: 'bg-ide-muted',
}

interface StatusConfig {
  color: BadgeColor
  dotClass: string
  defaultLabel: string
}

const statusConfig: Record<StatusType, StatusConfig> = {
  success: {
    color: 'green',
    dotClass: 'status-dot-success',
    defaultLabel: 'Success',
  },
  active: {
    color: 'green',
    dotClass: 'status-dot-success',
    defaultLabel: 'Active',
  },
  warning: {
    color: 'yellow',
    dotClass: 'status-dot-warning',
    defaultLabel: 'Warning',
  },
  pending: {
    color: 'yellow',
    dotClass: 'status-dot-warning',
    defaultLabel: 'Pending',
  },
  error: {
    color: 'red',
    dotClass: 'status-dot-error',
    defaultLabel: 'Error',
  },
  failed: {
    color: 'red',
    dotClass: 'status-dot-error',
    defaultLabel: 'Failed',
  },
  inactive: {
    color: 'gray',
    dotClass: 'status-dot',
    defaultLabel: 'Inactive',
  },
  idle: {
    color: 'gray',
    dotClass: 'status-dot',
    defaultLabel: 'Idle',
  },
}

interface ProviderConfig {
  color: BadgeColor
  label: string
}

const providerConfig: Record<ProviderType, ProviderConfig> = {
  openai: { color: 'openai', label: 'OpenAI' },
  anthropic: { color: 'anthropic', label: 'Anthropic' },
  google: { color: 'google', label: 'Google' },
  deepseek: { color: 'blue', label: 'DeepSeek' },
  custom: { color: 'gray', label: 'Custom' },
}

// =============================================================================
// Badge Component
// =============================================================================

/**
 * Badge Component
 *
 * 상태, 카테고리, Tags 등을 표시하는 배지
 *
 * @example
 * <Badge>Default</Badge>
 * <Badge color="green">Success</Badge>
 * <Badge color="purple" variant="solid">Active</Badge>
 * <Badge icon={<Check size={12} />}>Verified</Badge>
 * <Badge dot dotColor="green">Online</Badge>
 */
const Badge = forwardRef<HTMLSpanElement, BadgeProps>(function Badge(
  {
    children,
    color = 'gray',
    variant = 'subtle',
    size = 'md',
    icon,
    dot,
    dotColor,
    className,
    ...props
  },
  ref
) {
  const resolvedDotColor = dotColor || (color as DotColor)

  return (
    <span
      ref={ref}
      className={clsx(
        colorClasses[color] || colorClasses.gray,
        size !== 'md' && sizeClasses[size],
        className
      )}
      {...props}
    >
      {dot && (
        <span
          className={clsx(
            'w-1.5 h-1.5 rounded-full',
            dotColorClasses[resolvedDotColor] || dotColorClasses.gray
          )}
        />
      )}
      {icon && <span className="flex-shrink-0">{icon}</span>}
      {children}
    </span>
  )
})

// =============================================================================
// StatusBadge Component
// =============================================================================

/**
 * StatusBadge Component
 *
 * 상태 표시 전용 배지 (success, warning, error, pending)
 */
const StatusBadge = memo(function StatusBadge({
  status,
  label,
  showDot = true,
  className,
  ...props
}: StatusBadgeProps) {
  const config = statusConfig[status] || statusConfig.inactive

  return (
    <Badge color={config.color} className={className} {...props}>
      {showDot && <span className={config.dotClass} />}
      {label || config.defaultLabel}
    </Badge>
  )
})

// =============================================================================
// ProviderBadge Component
// =============================================================================

/**
 * ProviderBadge Component
 *
 * LLM 제공자 배지
 */
const ProviderBadge = memo(function ProviderBadge({
  provider,
  showLabel = true,
  className,
  ...props
}: ProviderBadgeProps) {
  const key = provider?.toLowerCase() as ProviderType
  const config = providerConfig[key] || providerConfig.custom

  return (
    <Badge color={config.color} size="sm" className={className} {...props}>
      {showLabel ? config.label : provider}
    </Badge>
  )
})

// =============================================================================
// CountBadge Component
// =============================================================================

/**
 * CountBadge Component
 *
 * 숫자 카운트 배지 (알림 등)
 */
const CountBadge = memo(function CountBadge({
  count,
  max = 99,
  color = 'red',
  className,
  ...props
}: CountBadgeProps) {
  if (!count || count <= 0) return null

  const displayCount = count > max ? `${max}+` : count

  return (
    <span
      className={clsx(
        'inline-flex items-center justify-center min-w-[18px] h-[18px] px-1 text-2xs font-medium rounded-full',
        color === 'red' && 'bg-ide-error text-white',
        color === 'blue' && 'bg-ide-accent text-white',
        color === 'gray' && 'text-ide-muted',
        className
      )}
      {...props}
    >
      {displayCount}
    </span>
  )
})

// =============================================================================
// Exports
// =============================================================================

export default memo(Badge)
export { Badge, StatusBadge, ProviderBadge, CountBadge }

import { forwardRef, memo, type ReactNode, type ButtonHTMLAttributes, type HTMLAttributes } from 'react'
import clsx from 'clsx'
import { Spinner } from './Loading'

// =============================================================================
// Types
// =============================================================================

export type ButtonVariant = 'primary' | 'secondary' | 'ghost' | 'danger' | 'success'
export type ButtonSize = 'xs' | 'sm' | 'md' | 'lg'
export type IconPosition = 'left' | 'right'

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  /** 버튼 내용 */
  children?: ReactNode
  /** 버튼 스타일 변형 */
  variant?: ButtonVariant
  /** 버튼 크기 */
  size?: ButtonSize
  /** 아이콘 */
  icon?: ReactNode
  /** 아이콘 위치 */
  iconPosition?: IconPosition
  /** 로딩 상태 */
  loading?: boolean
  /** 전체 너비 */
  fullWidth?: boolean
}

export type IconButtonVariant = 'default' | 'danger'

export interface IconButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  /** 아이콘 (필수) */
  icon: ReactNode
  /** 버튼 크기 */
  size?: ButtonSize
  /** 버튼 스타일 변형 */
  variant?: IconButtonVariant
  /** Enable 상태 */
  active?: boolean
}

export interface ButtonGroupProps extends HTMLAttributes<HTMLDivElement> {
  /** 버튼 그룹 내용 */
  children: ReactNode
}

// =============================================================================
// Constants
// =============================================================================

const variantClasses: Record<ButtonVariant, string> = {
  primary: 'btn-primary',
  secondary: 'btn-secondary',
  ghost: 'btn-ghost',
  danger: 'btn-danger',
  success: 'btn-success',
}

const buttonSizeClasses: Record<ButtonSize, string> = {
  xs: 'px-2 py-1 text-xs gap-1',
  sm: 'px-3 py-1.5 text-xs gap-1.5',
  md: '', // 기본 btn 클래스에서 처리
  lg: 'px-5 py-3 text-base gap-2.5',
}

const iconButtonSizeClasses: Record<ButtonSize, string> = {
  xs: 'p-1',
  sm: 'btn-icon-sm',
  md: 'btn-icon',
  lg: 'p-3',
}

// =============================================================================
// Button Component
// =============================================================================

/**
 * Button Component
 *
 * KAIT Studio의 표준 버튼 컴포넌트
 * components.css의 btn-* 클래스를 활용
 *
 * @example
 * <Button variant="primary">Primary Button</Button>
 * <Button variant="secondary" size="sm">Secondary Small</Button>
 * <Button variant="ghost" loading>Loading...</Button>
 * <Button variant="danger" icon={<Trash />}>Delete</Button>
 */
const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  {
    children,
    variant = 'secondary',
    size = 'md',
    icon,
    iconPosition = 'left',
    loading = false,
    disabled = false,
    fullWidth = false,
    className,
    'aria-busy': ariaBusy,
    ...props
  },
  ref
) {
  // Spinner sizes map to Spinner component sizes
  const spinnerSizeMap: Record<ButtonSize, 'xs' | 'sm' | 'md' | 'lg'> = {
    xs: 'xs',
    sm: 'sm',
    md: 'sm', // md button uses sm spinner usually
    lg: 'md'
  }
  const spinnerSize = spinnerSizeMap[size] || 'sm'

  return (
    <button
      ref={ref}
      type="button"
      disabled={disabled || loading}
      aria-busy={ariaBusy ?? (loading || undefined)}
      className={clsx(
        variantClasses[variant] || variantClasses.secondary,
        size !== 'md' && buttonSizeClasses[size],
        fullWidth && 'w-full',
        loading && 'cursor-wait',
        className
      )}
      {...props}
    >
      {loading ? (
        <>
          <Spinner size={spinnerSize} color="current" aria-hidden="true" focusable="false" />
          <span>{children}</span>
        </>
      ) : (
        <>
          {icon && iconPosition === 'left' && icon}
          {children && <span>{children}</span>}
          {icon && iconPosition === 'right' && icon}
        </>
      )}
    </button>
  )
})

// =============================================================================
// IconButton Component
// =============================================================================

/**
 * IconButton Component
 *
 * 아이콘만 있는 버튼 (툴바, 액션 등)
 *
 * @example
 * <IconButton icon={<Settings />} />
 * <IconButton icon={<X />} variant="danger" size="sm" />
 * <IconButton icon={<Check />} active />
 */
const IconButtonBase = forwardRef<HTMLButtonElement, IconButtonProps>(function IconButton(
  {
    icon,
    size = 'md',
    variant = 'default',
    active = false,
    disabled = false,
    className,
    ...props
  },
  ref
) {
  const getVariantClass = (): string => {
    if (variant === 'danger') {
      return active ? 'btn-icon-active btn-icon-danger' : 'btn-icon btn-icon-danger'
    }
    if (active) {
      return size === 'sm' ? 'btn-icon-sm-active' : 'btn-icon-active'
    }
    return iconButtonSizeClasses[size]
  }

  return (
    <button
      ref={ref}
      type="button"
      disabled={disabled}
      className={clsx(
        getVariantClass(),
        size === 'xs' && 'p-1 rounded',
        size === 'lg' && 'p-3 rounded-lg',
        className
      )}
      {...props}
    >
      {icon}
    </button>
  )
})

const IconButton = memo(IconButtonBase)
IconButton.displayName = 'IconButton'

// =============================================================================
// ButtonGroup Component
// =============================================================================

/**
 * ButtonGroup Component
 *
 * 버튼 그룹 래퍼
 *
 * @example
 * <ButtonGroup>
 *   <Button>Left</Button>
 *   <Button>Right</Button>
 * </ButtonGroup>
 */
function ButtonGroup({ children, className, ...props }: ButtonGroupProps) {
  return (
    <div
      className={clsx('inline-flex items-center rounded-lg overflow-hidden', className)}
      role="group"
      {...props}
    >
      {children}
    </div>
  )
}

// =============================================================================
// Exports
// =============================================================================

export default memo(Button)
export { Button, IconButton, ButtonGroup }

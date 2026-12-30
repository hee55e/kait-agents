import {
  forwardRef,
  memo,
  useState,
  type ReactNode,
  type InputHTMLAttributes,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
  type ChangeEvent,
} from 'react'
import clsx from 'clsx'
import { Eye, EyeOff, Search, X } from 'lucide-react'

// =============================================================================
// Types
// =============================================================================

export type InputSize = 'sm' | 'md' | 'lg'

export interface InputProps extends Omit<InputHTMLAttributes<HTMLInputElement>, 'size'> {
  /** 라벨 */
  label?: string
  /** 에러 메시지 */
  error?: string
  /** Help */
  helper?: string
  /** Input 크기 */
  size?: InputSize
  /** 왼쪽 아이콘 */
  leftIcon?: ReactNode
  /** 오른쪽 아이콘 */
  rightIcon?: ReactNode
  /** 컨테이너 클래스 */
  containerClassName?: string
}

export interface SearchInputProps extends InputHTMLAttributes<HTMLInputElement> {
  /** 현재 값 */
  value?: string
  /** 변경 핸들러 */
  onChange?: (e: ChangeEvent<HTMLInputElement>) => void
  /** Reset 핸들러 */
  onClear?: () => void
}

export interface SelectProps extends Omit<SelectHTMLAttributes<HTMLSelectElement>, 'size'> {
  /** 라벨 */
  label?: string
  /** 에러 메시지 */
  error?: string
  /** Help */
  helper?: string
  /** 크기 */
  size?: InputSize
  /** 옵션들 */
  children?: ReactNode
  /** 컨테이너 클래스 */
  containerClassName?: string
}

export interface TextareaProps extends TextareaHTMLAttributes<HTMLTextAreaElement> {
  /** 라벨 */
  label?: string
  /** 에러 메시지 */
  error?: string
  /** Help */
  helper?: string
  /** 컨테이너 클래스 */
  containerClassName?: string
}

export interface CheckboxProps extends Omit<InputHTMLAttributes<HTMLInputElement>, 'type'> {
  /** 라벨 */
  label?: string
}

export interface ToggleProps {
  /** 라벨 */
  label?: string
  /** 체크 상태 */
  checked?: boolean
  /** 변경 핸들러 */
  onChange?: (checked: boolean) => void
  /** Disable */
  disabled?: boolean
  /** Add 클래스 */
  className?: string
}

// =============================================================================
// Constants
// =============================================================================

const inputSizeClasses: Record<InputSize, string> = {
  sm: 'input-sm',
  md: 'input',
  lg: 'input py-3 text-base',
}

const selectSizeClasses: Record<InputSize, string> = {
  sm: 'select-sm',
  md: 'select',
  lg: 'select py-3 text-base',
}

// =============================================================================
// Input Component
// =============================================================================

/**
 * Input Component
 *
 * 표준 텍스트 Input 컴포넌트
 *
 * @example
 * <Input placeholder="Enter text..." />
 * <Input label="Email" type="email" required />
 * <Input error="Invalid email" />
 * <Input leftIcon={<Mail />} />
 */
const Input = forwardRef<HTMLInputElement, InputProps>(function Input(
  {
    label,
    error,
    helper,
    size = 'md',
    leftIcon,
    rightIcon,
    type = 'text',
    disabled = false,
    className,
    containerClassName,
    ...props
  },
  ref
) {
  const [showPassword, setShowPassword] = useState(false)
  const isPassword = type === 'password'
  const inputType = isPassword ? (showPassword ? 'text' : 'password') : type

  return (
    <div className={clsx('field', containerClassName)}>
      {label && (
        <label className="field-label">
          {label}
          {props.required && <span className="text-ide-error ml-0.5">*</span>}
        </label>
      )}
      <div className="relative">
        {leftIcon && (
          <div className="absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted pointer-events-none">
            {leftIcon}
          </div>
        )}
        <input
          ref={ref}
          type={inputType}
          className={clsx(
            inputSizeClasses[size],
            leftIcon && 'pl-10',
            (rightIcon || isPassword) && 'pr-10',
            error && 'border-ide-error [--control-border-focus:var(--accent-error)]',
            className
          )}
          {...props}
          disabled={disabled}
        />
        {isPassword && (
          <button
            type="button"
            onClick={() => setShowPassword(!showPassword)}
            disabled={disabled}
            aria-label={showPassword ? 'Hide password' : 'Show password'}
            aria-pressed={showPassword}
            className="field-affordance absolute right-3 top-1/2 -translate-y-1/2"
          >
            {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
          </button>
        )}
        {rightIcon && !isPassword && (
          <div className="absolute right-3 top-1/2 -translate-y-1/2 text-ide-muted">
            {rightIcon}
          </div>
        )}
      </div>
      {error && <p className="text-xs text-ide-error mt-1">{error}</p>}
      {helper && !error && <p className="field-helper mt-1">{helper}</p>}
    </div>
  )
})

// =============================================================================
// SearchInput Component
// =============================================================================

/**
 * SearchInput Component
 *
 * Search 전용 Input 컴포넌트
 */
const SearchInput = forwardRef<HTMLInputElement, SearchInputProps>(function SearchInput(
  { value, onChange, onClear, placeholder = 'Search...', disabled = false, className, ...props },
  ref
) {
  return (
    <div className={clsx('relative', className)}>
      <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted" />
      <input
        ref={ref}
        type="text"
        value={value}
        onChange={onChange}
        placeholder={placeholder}
        className="input-sm w-full pl-9 pr-8"
        {...props}
        disabled={disabled}
      />
      {value && onClear && (
        <button
          type="button"
          onClick={onClear}
          disabled={disabled}
          aria-label="Clear search"
          className="field-affordance absolute right-2 top-1/2 -translate-y-1/2 rounded p-1"
        >
          <X size={12} />
        </button>
      )}
    </div>
  )
})

// =============================================================================
// Select Component
// =============================================================================

/**
 * Select Component
 *
 * 드롭다운 Select 컴포넌트
 */
const Select = forwardRef<HTMLSelectElement, SelectProps>(function Select(
  { label, error, helper, size = 'md', children, className, containerClassName, ...props },
  ref
) {
  return (
    <div className={clsx('field', containerClassName)}>
      {label && (
        <label className="field-label">
          {label}
          {props.required && <span className="text-ide-error ml-0.5">*</span>}
        </label>
      )}
      <select
        ref={ref}
        className={clsx(
          selectSizeClasses[size],
          error && 'border-ide-error [--control-border-focus:var(--accent-error)]',
          className
        )}
        {...props}
      >
        {children}
      </select>
      {error && <p className="text-xs text-ide-error mt-1">{error}</p>}
      {helper && !error && <p className="field-helper mt-1">{helper}</p>}
    </div>
  )
})

// =============================================================================
// Textarea Component
// =============================================================================

/**
 * Textarea Component
 *
 * 멀티라인 텍스트 Input
 */
const Textarea = forwardRef<HTMLTextAreaElement, TextareaProps>(function Textarea(
  { label, error, helper, rows = 3, className, containerClassName, ...props },
  ref
) {
  return (
    <div className={clsx('field', containerClassName)}>
      {label && (
        <label className="field-label">
          {label}
          {props.required && <span className="text-ide-error ml-0.5">*</span>}
        </label>
      )}
      <textarea
        ref={ref}
        rows={rows}
        className={clsx(
          'textarea',
          error && 'border-ide-error focus:border-ide-error',
          className
        )}
        {...props}
      />
      {error && <p className="text-xs text-ide-error mt-1">{error}</p>}
      {helper && !error && <p className="field-helper mt-1">{helper}</p>}
    </div>
  )
})

// =============================================================================
// Checkbox Component
// =============================================================================

/**
 * Checkbox Component
 */
const Checkbox = forwardRef<HTMLInputElement, CheckboxProps>(function Checkbox(
  { label, className, ...props },
  ref
) {
  return (
    <label className={clsx('inline-flex items-center gap-2 cursor-pointer group', className)}>
      <input
        ref={ref}
        type="checkbox"
        className="checkbox w-4 h-4"
        {...props}
      />
      {label && (
        <span className="text-sm text-ide-muted group-hover:text-ide-text transition-colors">
          {label}
        </span>
      )}
    </label>
  )
})

// =============================================================================
// Toggle Component
// =============================================================================

/**
 * Toggle Component
 */
const Toggle = forwardRef<HTMLButtonElement, ToggleProps>(function Toggle(
  { label, checked, onChange, disabled, className, ...props },
  ref
) {
  return (
    <label
      className={clsx(
        'inline-flex items-center gap-2 cursor-pointer',
        disabled && 'opacity-50 cursor-not-allowed',
        className
      )}
    >
      <button
        ref={ref}
        type="button"
        role="switch"
        aria-checked={checked}
        disabled={disabled}
        onClick={() => onChange?.(!checked)}
        className={clsx(
          'relative w-9 h-5 rounded-full transition-colors duration-200',
          checked ? 'bg-ide-accent' : 'bg-ide-border'
        )}
        {...props}
      >
        <span
          className={clsx(
            'absolute top-0.5 left-0.5 w-4 h-4 rounded-full bg-white transition-transform duration-200',
            checked && 'translate-x-4'
          )}
        />
      </button>
      {label && <span className="text-sm text-ide-text">{label}</span>}
    </label>
  )
})

// =============================================================================
// Exports
// =============================================================================

export default memo(Input)
export { Input, SearchInput, Select, Textarea, Checkbox, Toggle }

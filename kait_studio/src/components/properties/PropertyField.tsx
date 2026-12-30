import { memo, type ReactNode, type HTMLAttributes } from 'react'
import clsx from 'clsx'

// =============================================================================
// Types
// =============================================================================

export interface PropertyFieldProps extends HTMLAttributes<HTMLDivElement> {
  /** 필드 라벨 */
  label: string
  /** Help 텍스트 */
  helper?: string
  /** 자식 요소 */
  children: ReactNode
}

// =============================================================================
// PropertyField Component
// =============================================================================

/**
 * PropertyField - 속성 필드 래퍼 컴포넌트
 *
 * @example
 * <PropertyField label="Name" helper="Enter your name">
 *   <Input />
 * </PropertyField>
 */
function PropertyField({
  label,
  helper,
  children,
  className,
  ...props
}: PropertyFieldProps) {
  return (
    <div className={clsx('field', className)} {...props}>
      <label className="field-label">{label}</label>
      {children}
      {helper && <div className="field-helper">{helper}</div>}
    </div>
  )
}

export default memo(PropertyField)

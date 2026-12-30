import { ChevronRight } from 'lucide-react'
import clsx from 'clsx'
import type { ReactNode } from 'react'

/** PropertySection props */
export interface PropertySectionProps {
  title: string
  expanded: boolean
  onToggle: () => void
  children: ReactNode
}

/** PropertyField props */
export interface PropertyFieldProps {
  label: string
  helper?: string
  children: ReactNode
}

/**
 * 공통 PropertySection 컴포넌트
 */
export function PropertySection({ title, expanded, onToggle, children }: PropertySectionProps) {
  return (
    <div className="section">
      <button onClick={onToggle} className="section-header">
        <span>{title}</span>
        <ChevronRight
          size={14}
          className={clsx('text-ide-muted transition-transform duration-150', expanded && 'rotate-90')}
        />
      </button>
      {expanded && <div className="section-content">{children}</div>}
    </div>
  )
}

/**
 * 공통 PropertyField 컴포넌트
 */
export function PropertyField({ label, helper, children }: PropertyFieldProps) {
  return (
    <div className="field">
      <label className="field-label">{label}</label>
      {children}
      {helper && <p className="field-helper">{helper}</p>}
    </div>
  )
}

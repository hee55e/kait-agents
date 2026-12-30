import type { ReactNode } from 'react'

interface AuthFieldProps {
  id: string
  index: string
  label: string
  hint?: string
  children: ReactNode
}

export function AuthField({ id, index, label, hint, children }: AuthFieldProps) {
  return (
    <label className="auth-field" htmlFor={id}>
      <span className="auth-field__index" aria-hidden="true">{index}</span>
      <span className="auth-field__body">
        <span className="auth-field__topline">
          <span className="auth-field__label">{label}</span>
          {hint ? <span className="auth-field__hint">{hint}</span> : null}
        </span>
        <span className="auth-field__control">{children}</span>
      </span>
      <span className="auth-field__current" aria-hidden="true" />
    </label>
  )
}

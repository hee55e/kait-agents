import type { ReactNode } from 'react'

export const CALM_CONTROL_FIELD_CLASSNAME =
  'calm-focus-field w-full bg-ide-control-bg border border-ide-border rounded-lg px-3 py-2.5 text-sm text-ide-text focus:outline-none transition-all'

export const CALM_CONTROL_SELECT_CLASSNAME = `${CALM_CONTROL_FIELD_CLASSNAME} appearance-none`

export const CALM_CONTROL_TEXTAREA_CLASSNAME = `${CALM_CONTROL_FIELD_CLASSNAME} resize-none`

export const CALM_CONTROL_CODE_TEXTAREA_CLASSNAME =
  'calm-focus-field w-full bg-ide-control-bg border border-ide-border rounded-lg px-3 py-2.5 text-xs font-mono text-ide-text focus:outline-none transition-all resize-y'

interface FieldProps {
  label: string
  helper?: string
  action?: ReactNode
  children: ReactNode
}

export function toReadableLabel(key: string): string {
  return key
    .replace(/_/g, ' ')
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .replace(/\b\w/g, (char) => char.toUpperCase())
}

export function Field({ label, helper, action, children }: FieldProps) {
  return (
    <div>
      <div className="mb-1 flex items-center justify-between gap-2">
        <label className="block text-xs text-ide-muted">{label}</label>
        {action && <div className="shrink-0">{action}</div>}
      </div>
      {children}
      {helper && <div className="text-xs text-ide-muted mt-1 opacity-70">{helper}</div>}
    </div>
  )
}

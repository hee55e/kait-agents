import clsx from 'clsx'
import type { ReactNode } from 'react'

type SettingsBadgeTone = 'neutral' | 'accent' | 'success' | 'warning' | 'error'

const TONE_CLASS: Record<SettingsBadgeTone, string> = {
  neutral: 'bg-ide-bg-secondary text-ide-muted',
  accent: 'bg-ide-accent/10 text-ide-accent',
  success: 'bg-ide-success/10 text-ide-success',
  warning: 'bg-ide-warning/10 text-ide-warning',
  error: 'bg-ide-error/10 text-ide-error',
}

interface SettingsBadgeProps {
  tone?: SettingsBadgeTone
  children: ReactNode
  className?: string
}

/**
 * Borderless tonal pill — replaces the boxy `border border-*` badges so counts
 * and statuses read as soft chips consistent across settings tabs.
 */
export function SettingsBadge({ tone = 'neutral', children, className }: SettingsBadgeProps) {
  return (
    <span
      className={clsx(
        'inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-medium leading-4',
        TONE_CLASS[tone],
        className
      )}
    >
      {children}
    </span>
  )
}

export default SettingsBadge

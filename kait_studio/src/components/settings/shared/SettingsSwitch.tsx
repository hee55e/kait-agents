import type { ChangeEvent, ReactNode } from 'react'
import clsx from 'clsx'

interface SettingsSwitchProps {
  checked: boolean
  onChange: (checked: boolean) => void
  disabled?: boolean
  ariaLabel?: string
  variant?: 'default' | 'settings-row'
  tone?: 'accent' | 'danger'
  className?: string
}

export function SettingsSwitch({
  checked,
  onChange,
  disabled = false,
  ariaLabel,
  variant = 'default',
  tone = 'accent',
  className,
}: SettingsSwitchProps) {
  return (
    <label
      className={clsx(
        variant === 'settings-row' ? 'settings-toggle shrink-0' : 'inline-flex shrink-0 items-center',
        disabled ? 'cursor-not-allowed opacity-55' : 'cursor-pointer',
        className
      )}
    >
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(event: ChangeEvent<HTMLInputElement>) => onChange(event.target.checked)}
        aria-label={ariaLabel}
        className="peer sr-only"
      />
      {variant === 'settings-row' ? (
        <span className="settings-toggle-knob" />
      ) : (
        <span
          className={clsx(
            'relative h-6 w-11 rounded-full border transition-colors duration-200 ease-out',
            'peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2',
            checked
              ? tone === 'danger'
                ? 'border-ide-error bg-ide-error'
                : 'border-ide-accent bg-ide-accent'
              : 'border-ide-border/70 bg-ide-border'
          )}
        >
          <span
            className={clsx(
              'absolute left-[3px] top-[3px] h-[18px] w-[18px] rounded-full transition-transform duration-200 ease-out',
              'bg-white',
              checked && 'translate-x-[20px]'
            )}
          />
        </span>
      )}
    </label>
  )
}

interface SettingsToggleRowProps {
  title: ReactNode
  description?: ReactNode
  checked: boolean
  onChange: (checked: boolean) => void
  disabled?: boolean
  tone?: 'accent' | 'danger'
  className?: string
  compact?: boolean
}

export function SettingsToggleRow({
  title,
  description,
  checked,
  onChange,
  disabled = false,
  tone = 'accent',
  className,
  compact = false,
}: SettingsToggleRowProps) {
  return (
    <div
      className={clsx(
        'flex min-w-0 items-center justify-between gap-3 rounded-[18px] border border-ide-border/60 transition-colors',
        compact ? 'px-3 py-2.5' : 'px-3.5 py-3',
        !disabled && '',
        disabled && 'opacity-65',
        className
      )}
    >
      <div className="min-w-0 flex-1">
        <div className={clsx('font-medium text-ide-text', compact ? 'text-[12px]' : 'text-sm')}>
          {title}
        </div>
        {description ? (
          <div className={clsx('mt-1 leading-5', compact ? 'text-[11px]' : 'text-[12px]')}>
            {description}
          </div>
        ) : null}
      </div>
      <SettingsSwitch
        checked={checked}
        disabled={disabled}
        onChange={onChange}
        tone={tone}
        ariaLabel={typeof title === 'string' ? title : undefined}
      />
    </div>
  )
}

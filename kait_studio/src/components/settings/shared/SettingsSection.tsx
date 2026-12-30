import clsx from 'clsx'
import type { ReactNode } from 'react'

interface SettingsSectionProps {
  icon?: ReactNode
  eyebrow?: ReactNode
  title?: ReactNode
  description?: ReactNode
  /** Right-aligned header actions (buttons, search, filters). */
  actions?: ReactNode
  /** Render the flat tonal surface. Set false for a header-only, background-less block. */
  surface?: boolean
  className?: string
  headerClassName?: string
  children?: ReactNode
}

/**
 * Flat settings section — one consistent header (optional icon, title,
 * description, actions) over a borderless tonal surface. The reference
 * settings pages put a plain sentence-case label above the rows with no icon
 * chip, no uppercase eyebrow and no page blurb, so this header keeps only what
 * the reference actually shows.
 */
export function SettingsSection({
  icon,
  eyebrow,
  title,
  description,
  actions,
  surface = true,
  className,
  headerClassName,
  children,
}: SettingsSectionProps) {
  const hasHeader = Boolean(icon || eyebrow || title || description || actions)

  return (
    <section className={clsx('space-y-4', surface && 'settings-surface rounded-2xl p-4 sm:p-5', className)}>
      {hasHeader ? (
        <div className={clsx('flex flex-col gap-3 md:flex-row md:items-center md:justify-between', headerClassName)}>
          <div className="flex min-w-0 items-center gap-2">
            {icon ? (
              <span className="flex shrink-0 items-center justify-center text-ide-muted">
                {icon}
              </span>
            ) : null}
            <div className="min-w-0">
              {eyebrow ? (
                <p className="text-xs text-ide-muted">{eyebrow}</p>
              ) : null}
              {title ? <h3 className="text-sm font-medium leading-5 text-ide-text">{title}</h3> : null}
              {description ? (
                <p className="mt-1 max-w-2xl text-xs leading-5 text-ide-muted">{description}</p>
              ) : null}
            </div>
          </div>
          {actions ? <div className="flex shrink-0 flex-wrap items-center gap-1.5">{actions}</div> : null}
        </div>
      ) : null}
      {children}
    </section>
  )
}

export default SettingsSection

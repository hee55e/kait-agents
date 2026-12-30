import { Search } from 'lucide-react'
import clsx from 'clsx'

interface SettingsSearchFieldProps {
  value: string
  onChange: (value: string) => void
  placeholder?: string
  autoFocus?: boolean
  className?: string
  ariaLabel?: string
}

/**
 * Consistent search field for every settings tab.
 * One source of truth for the search input so Providers / Env / … stay aligned.
 */
export function SettingsSearchField({
  value,
  onChange,
  placeholder,
  autoFocus,
  className,
  ariaLabel,
}: SettingsSearchFieldProps) {
  return (
    <div className={clsx('relative', className)}>
      <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted" />
      <input
        type="text"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        autoFocus={autoFocus}
        aria-label={ariaLabel ?? placeholder}
        className="input pl-9"
      />
    </div>
  )
}

export default SettingsSearchField

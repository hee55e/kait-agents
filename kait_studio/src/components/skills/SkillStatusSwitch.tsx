import { useTranslation } from '../../locales'
import { memo } from 'react'
import clsx from 'clsx'
import { Check, Loader2, Minus } from 'lucide-react'

interface SkillStatusSwitchProps {
  checked: boolean
  disabled?: boolean
  loading?: boolean
  label: string
  onClick: () => void
  compact?: boolean
}

const SkillStatusSwitch = memo(function SkillStatusSwitch({
  checked,
  disabled = false,
  loading = false,
  label,
  onClick,
  compact = false,
}: SkillStatusSwitchProps) {
  const { t } = useTranslation()
  const unavailable = disabled || loading

  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={unavailable}
      onClick={onClick}
      className={clsx(
        'group relative shrink-0 overflow-hidden rounded-full border font-bold tracking-[0.14em] transition-all duration-200 focus:outline-none focus-visible:ring-2 focus-visible:ring-ide-border focus-visible:ring-offset-2 focus-visible:ring-offset-ide-bg',
        compact ? 'h-7 w-[68px] text-[9px]' : 'h-8 w-[76px] text-[10px]',
        checked
          ? 'border-[color:var(--status-success-border)] bg-[color:var(--status-success-surface)] text-[color:var(--status-success-text)] shadow-[inset_0_1px_0_rgba(255,255,255,0.05)]'
          : 'border-ide-border/70 bg-ide-panel text-ide-muted shadow-[inset_0_1px_0_rgba(255,255,255,0.035)] hover:border-ide-border hover:text-ide-text',
        unavailable && 'cursor-not-allowed opacity-55',
      )}
    >
      <span
        className={clsx(
          'pointer-events-none absolute top-1/2 -translate-y-1/2 transition-opacity duration-200',
          checked ? 'left-3 opacity-100' : 'right-3 opacity-80',
        )}
      >
        {t(checked ? 'skills.status.on' : 'skills.status.off')}
      </span>
      <span
        className={clsx(
          'absolute left-1 top-1 grid place-items-center rounded-full transition-transform duration-200',
          compact ? 'h-5 w-5' : 'h-6 w-6',
          checked ? (compact ? 'translate-x-[40px]' : 'translate-x-[44px]') : 'translate-x-0',
          checked ? 'bg-[color:var(--status-success-text)] text-[color:var(--status-success-surface)]' : 'text-ide-bg',
        )}
      >
        {loading ? (
          <Loader2 size={compact ? 11 : 12} className="animate-spin" />
        ) : checked ? (
          <Check size={compact ? 11 : 12} strokeWidth={3} />
        ) : (
          <Minus size={compact ? 11 : 12} strokeWidth={3} />
        )}
      </span>
    </button>
  )
})

export default SkillStatusSwitch

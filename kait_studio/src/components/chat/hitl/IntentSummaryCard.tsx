import clsx from 'clsx'
import { useTranslation } from '../../../locales'
import { ClipboardList } from 'lucide-react'

import type { HitlIntentSummary, HitlRiskLevel } from './intentSummary'

interface SummaryRowProps {
  label: string
  value: string
  mono?: boolean
  emphasized?: boolean
}

function SummaryRow({ label, value, mono = false, emphasized = false }: SummaryRowProps) {
  return (
    <div className="grid grid-cols-[46px,1fr] items-start gap-1.5 text-[11px]">
      <span className="pt-0.5 text-[9px] font-medium uppercase tracking-[0.08em]">
        {label}
      </span>
      <div className="min-w-0">
        <span
          className={clsx(
            'break-words leading-snug',
            mono
              ? 'inline-block max-w-full rounded-md border px-1.5 py-0.5 font-mono text-[10px] break-all'
              : '',
            emphasized ? 'text-ide-text font-medium' : ''
          )}
        >
          {value}
        </span>
      </div>
    </div>
  )
}

export interface IntentSummaryCardProps {
  summary: HitlIntentSummary
  className?: string
  compact?: boolean
  showReason?: boolean
  tone?: HitlRiskLevel
  embedded?: boolean
  hideTitle?: boolean
  hideAction?: boolean
}

function IntentSummaryCard({
  summary,
  className,
  compact = false,
  showReason = true,
  tone = 'safe',
  embedded = false,
  hideTitle = false,
  hideAction = false,
}: IntentSummaryCardProps) {
  const { t } = useTranslation()
  const toneBorderClass: Record<HitlRiskLevel, string> = {
    high: 'border-red-500/20',
    moderate: 'border-amber-500/20',
    safe: 'border-blue-500/20',
  }

  const toneIconClass: Record<HitlRiskLevel, string> = {
    high: 'border-red-500/18 bg-red-500/10 text-red-500',
    moderate: 'border-amber-500/18 bg-amber-500/10 text-amber-500',
    safe: 'border-blue-500/18 bg-blue-500/10 text-blue-500',
  }

  return (
    <div
      className={clsx(
        embedded
          ? compact
            ? 'space-y-1'
            : 'space-y-1.5'
          : clsx(
              'rounded-xl border bg-panel-bg/70',
              toneBorderClass[tone],
              compact ? 'space-y-1.5 p-2' : 'space-y-2 p-3'
            ),
        className
      )}
    >
      {hideTitle ? (
        <div className="flex items-center gap-1.5">
          <div className="flex h-3.5 w-3.5 items-center justify-center rounded-md text-ide-accent">
            <ClipboardList size={9} />
          </div>
          <p className="text-[9px] font-medium uppercase tracking-[0.08em]">
            {t('chat.hitl.executionIntent')}
          </p>
        </div>
      ) : (
        <div className="flex items-start gap-2">
          <div
            className={clsx(
              'flex h-5 w-5 flex-shrink-0 items-center justify-center rounded-md border border-ide-border/60',
              toneIconClass[tone]
            )}
          >
            <ClipboardList size={10} />
          </div>
          <div className="min-w-0">
            <p className="text-[9px] font-medium uppercase tracking-[0.08em]">
              {t('chat.hitl.executionIntent')}
            </p>
            <p className="mt-0.5 break-words text-[11px] font-semibold leading-snug text-ide-text">
              {summary.title}
            </p>
          </div>
        </div>
      )}

      <div
        className={clsx(
          'space-y-1',
          !embedded && 'border-t border-ide-border/60 pt-1.5'
        )}
      >
        {!hideAction && <SummaryRow label={t('chat.hitl.action')} value={summary.action} emphasized />}
        {summary.target && <SummaryRow label={t('chat.hitl.target')} value={summary.target} mono />}
        {summary.method && <SummaryRow label={t('chat.hitl.how')} value={summary.method} mono />}
      </div>

      {showReason && summary.reason && (
        <p className="break-words border-t border-ide-border/60 pt-1.5 text-[10px] leading-snug">
          {summary.reason}
        </p>
      )}
    </div>
  )
}

export default IntentSummaryCard

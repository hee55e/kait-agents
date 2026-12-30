import { useTranslation } from '../../../locales'
import type { ProfileInsightItem } from './profileMetricsTypes'

interface ProfileInsightsPanelProps {
  insights: ProfileInsightItem[]
}

export default function ProfileInsightsPanel({ insights }: ProfileInsightsPanelProps) {
  const { t } = useTranslation()
  if (insights.length === 0) return null

  // Label on the left, figure on the right, no rule between rows — the reference's
  // insight list separates rows with space alone. Drawing a hairline on every row
  // turned a quiet list into a table of stripes; the reference has exactly one
  // bordered element on the whole page and it is the stats strip.
  return (
    <section className="min-w-0">
      <h3 className="text-[15px] font-semibold text-ide-text">
        {t('userSettings.profile.insights.title')}
      </h3>
      <dl className="mt-3 space-y-3.5">
        {insights.map((item) => (
          <div key={item.key} className="flex items-baseline justify-between gap-4">
            <dt className="min-w-0 text-[13px] text-ide-muted">
              <span className="block">{item.label}</span>
              {item.sublabel ? (
                <span className="mt-0.5 block text-[11px] text-ide-muted/70">{item.sublabel}</span>
              ) : null}
            </dt>
            <dd className="shrink-0 truncate text-[13px] font-medium tabular-nums text-ide-text">{item.value}</dd>
          </div>
        ))}
      </dl>
    </section>
  )
}

import type { ProfileSummaryItem } from './profileMetricsTypes'

interface ProfileSummaryStripProps {
  items: ProfileSummaryItem[]
}

export default function ProfileSummaryStrip({ items }: ProfileSummaryStripProps) {
  if (items.length === 0) return null

  // The one bordered element on the page, as in the reference: a single quiet strip
  // of figures. The heavy drop shadow and 24px radius made it read as a floating
  // card among other cards; a hairline edge keeps it a strip.
  return (
    <section className="overflow-hidden rounded-xl border border-[var(--settings-hairline)]">
      <div className="grid divide-y divide-[var(--settings-hairline)] sm:grid-cols-5 sm:divide-x sm:divide-y-0">
        {items.map((item) => (
          <div key={item.key} className="min-w-0 px-4 py-3.5 text-center">
            <div className="truncate text-[17px] font-semibold leading-tight text-ide-text">{item.value}</div>
            <div className="mt-1 truncate text-[11px] font-medium text-ide-muted">{item.label}</div>
            {item.sublabel ? (
              <div className="mt-0.5 truncate text-[10px] text-ide-muted">{item.sublabel}</div>
            ) : null}
          </div>
        ))}
      </div>
    </section>
  )
}

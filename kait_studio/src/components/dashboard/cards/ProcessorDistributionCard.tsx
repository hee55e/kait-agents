import { useMemo } from 'react'
import { Cpu } from 'lucide-react'
import type { DashboardProcessorUnit } from '../services/dashboardApi'
import { useTranslation } from '../../../locales'

interface ProcessorDistributionCardProps {
  processors: DashboardProcessorUnit[]
}

interface DistributionItem {
  label: string
  count: number
}

function toDistribution(values: string[]): DistributionItem[] {
  const counter = new Map<string, number>()
  for (const value of values) {
    if (!value) continue
    counter.set(value, (counter.get(value) || 0) + 1)
  }
  return Array.from(counter.entries())
    .map(([label, count]) => ({ label, count }))
    .sort((a, b) => b.count - a.count)
}

export default function ProcessorDistributionCard({ processors }: ProcessorDistributionCardProps) {
  const { t } = useTranslation()
  const typeDistribution = useMemo(
    () => toDistribution(processors.map((item) => item.processor_type)).slice(0, 8),
    [processors]
  )

  const maxCount = useMemo(
    () => Math.max(1, ...typeDistribution.map((item) => item.count)),
    [typeDistribution]
  )

  return (
    <section className="dashboard-feature-card">
      <header className="mb-4 flex items-center gap-2">
        <Cpu size={16} className="text-ide-accent" />
        <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.processorDistribution.title')}</h2>
      </header>

      <div className="space-y-2">
        {typeDistribution.map((item) => {
          const ratio = (item.count / maxCount) * 100
          return (
            <article key={item.label} className="rounded-lg border border-ide-border px-3 py-2">
              <div className="mb-1 flex items-center justify-between gap-2">
                <span className="truncate text-xs text-ide-text">{item.label}</span>
                <span className="text-[11px] text-ide-muted">{item.count}</span>
              </div>
              <div className="h-1.5 overflow-hidden rounded-full bg-ide-bg">
                <div
                  className="h-full rounded-full bg-ide-accent"
                  style={{ width: `${ratio}%` }}
                />
              </div>
            </article>
          )
        })}
      </div>

      {typeDistribution.length === 0 && (
        <p className="text-xs text-ide-muted">{t('dashboard.processorDistribution.empty')}</p>
      )}
    </section>
  )
}

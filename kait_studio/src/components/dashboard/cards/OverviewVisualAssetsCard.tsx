import { useEffect, useState } from 'react'
import { Bot, Loader2 } from 'lucide-react'
import type { DashboardAIInstance, DashboardTopAIMetrics } from '../services/dashboardApi'
import { loadDashboardAIInstancesCached } from '../resources/dashboardAIInventoryResource'
import { toRenderableProfileImageUrl } from '../../../utils/profileImageGuard'
import { useDashboardMetrics } from '../context/DashboardMetricsContext'
import { useTranslation } from '../../../locales'

interface RankedAI {
  ai_instance_id: string
  name: string
  message_count: number | null
  share_ratio: number | null
  profile_image_url?: string | null
}

function formatPercent(value: number): string {
  return `${Math.round(value * 100)}%`
}

function buildFromTopAis(
  topAis: DashboardTopAIMetrics[],
  instances: DashboardAIInstance[],
): RankedAI[] {
  const instanceMap = new Map<string, DashboardAIInstance>()
  for (const inst of instances) instanceMap.set(inst.ai_instance_id, inst)

  return topAis.slice(0, 6).map((ai) => {
    const inst = ai.ai_instance_id ? instanceMap.get(ai.ai_instance_id) : undefined
    return {
      ai_instance_id: ai.ai_instance_id ?? ai.name,
      name: ai.name,
      message_count: ai.message_count,
      share_ratio: ai.share_ratio,
      profile_image_url: inst?.profile_image_url ?? null,
    }
  })
}

function buildFromInstances(instances: DashboardAIInstance[]): RankedAI[] {
  return [...instances]
    .sort((a, b) => {
      const left = new Date(a.updated_at || a.created_at || 0).getTime()
      const right = new Date(b.updated_at || b.created_at || 0).getTime()
      return right - left
    })
    .slice(0, 6)
    .map((inst) => ({
      ai_instance_id: inst.ai_instance_id,
      name: inst.name,
      message_count: null,
      share_ratio: null,
      profile_image_url: inst.profile_image_url,
    }))
}

export default function OverviewVisualAssetsCard() {
  const { t } = useTranslation()
  const { metrics, loading: metricsLoading } = useDashboardMetrics()
  const [ranked, setRanked] = useState<RankedAI[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const topAis: DashboardTopAIMetrics[] = metrics?.activity.top_ais ?? []
  const hasRanking = topAis.length > 0

  useEffect(() => {
    if (metricsLoading) return
    let active = true

    const load = async () => {
      try {
        setLoading(true)
        setError(null)
        const allInstances = await loadDashboardAIInstancesCached()
        if (!active) return

        const result = hasRanking
          ? buildFromTopAis(topAis, allInstances)
          : buildFromInstances(allInstances)

        setRanked(result)
        setLoading(false)
      } catch (err: unknown) {
        if (!active) return
        const message = err instanceof Error && err.message ? err.message : 'Failed to load.'
        setError(message)
        setLoading(false)
      }
    }

    load()
    return () => { active = false }
  }, [metricsLoading, hasRanking])

  return (
    <section className="dashboard-feature-card dashboard-col-12 dashboard-ai-showcase">
      <header className="flex items-center justify-between gap-2">
        <div>
          <p className="text-[10px] font-medium uppercase tracking-[0.14em] text-ide-muted">
            {hasRanking ? t('dashboard.aiInventory.sortLabel') : t('dashboard.identitySummary.operatorProfile')}
          </p>
          <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.aiInventory.title')}</h2>
        </div>
        <span className="dashboard-count-badge">{ranked.length}</span>
      </header>

      {loading && (
        <div className="flex items-center justify-center py-4">
          <Loader2 size={16} className="animate-spin text-ide-muted" />
        </div>
      )}

      {!loading && ranked.length === 0 && (
        <p className="py-4 text-center text-xs text-ide-muted">{t('dashboard.aiInventory.empty')}</p>
      )}

      {!loading && ranked.length > 0 && (
        <div className="dashboard-ai-showcase__grid">
          {ranked.map((item) => {
            const imageUrl = toRenderableProfileImageUrl(item.profile_image_url)
            return (
              <article key={item.ai_instance_id} className="dashboard-ai-card" title={item.name}>
                <div className="dashboard-ai-card__image">
                  {imageUrl ? (
                    <img src={imageUrl} alt={item.name} className="h-full w-full object-cover" loading="lazy" decoding="async" />
                  ) : (
                    <div className="flex h-full w-full items-center justify-center text-ide-muted">
                      <Bot size={24} strokeWidth={1.2} />
                    </div>
                  )}
                </div>
                <div className="dashboard-ai-card__body">
                  <p className="dashboard-ai-card__name">{item.name}</p>
                  <p className="dashboard-ai-card__category">
                    {item.message_count != null
                      ? `${item.message_count.toLocaleString()} msgs · ${formatPercent(item.share_ratio ?? 0)}`
                      : (item.profile_image_url ? '' : t('dashboard.aiInventory.uncategorized'))
                    }
                  </p>
                </div>
              </article>
            )
          })}
        </div>
      )}

      {error && <p className="mt-1 text-[10px] text-status-error">{error}</p>}
    </section>
  )
}

import { useMemo } from 'react'
import { Bot, Loader2, RefreshCw } from 'lucide-react'
import { AIIdentityAvatar } from '../../ui/AIIdentityAvatar'
import type { DashboardAIInstance } from '../services/dashboardApi'
import { useTranslation } from '../../../locales'

interface AIInventoryCardProps {
  aiInstances: DashboardAIInstance[]
  loading: boolean
  onRefresh: () => void
}

function formatDate(value?: string): string {
  if (!value) return '-'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '-'
  return date.toLocaleString()
}

function toPreviewDescription(value?: string | null): string {
  if (!value) return ''
  const normalized = value.trim()
  if (normalized.length <= 90) return normalized
  return `${normalized.slice(0, 90)}...`
}

export default function AIInventoryCard({ aiInstances, loading, onRefresh }: AIInventoryCardProps) {
  const { t } = useTranslation()
  const sortedInstances = useMemo(() => {
    return [...aiInstances]
      .sort((a, b) => {
        const left = new Date(a.updated_at || a.created_at || 0).getTime()
        const right = new Date(b.updated_at || b.created_at || 0).getTime()
        return right - left
      })
      .slice(0, 12)
  }, [aiInstances])

  return (
    <section className="dashboard-feature-card">
      <header className="mb-4 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Bot size={16} className="text-ide-accent" />
          <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.aiInventory.title')}</h2>
        </div>

        <div className="flex items-center gap-1">
          <button
            type="button"
            className="btn-icon"
            title={t('dashboard.aiInventory.refreshTitle')}
            onClick={onRefresh}
            disabled={loading}
          >
            {loading ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
          </button>
        </div>
      </header>

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {sortedInstances.map((item) => {
          const tags = item.tags?.filter(Boolean).slice(0, 2) || []
          return (
            <article
              key={item.ai_instance_id}
              className="rounded-xl border border-ide-border p-3"
            >
              <div className="mb-2 flex items-start gap-2">
                <div className="flex h-12 w-12 items-center justify-center overflow-visible rounded-xl border border-ide-border bg-ide-bg">
                  <AIIdentityAvatar
                    aiInstanceId={item.ai_instance_id}
                    profileImageUrl={item.profile_image_url}
                    alt={item.name}
                    size={48}
                    imageShape="rounded"
                  />
                </div>
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-semibold text-ide-text">{item.name}</p>
                  <p className="text-xs text-ide-muted">{item.category || t('dashboard.aiInventory.uncategorized')}</p>
                </div>
              </div>

              <p className="min-h-[34px] text-xs leading-5 text-ide-muted">
                {toPreviewDescription(item.description) || t('dashboard.aiInventory.noDescription')}
              </p>

              <div className="mt-2 flex flex-wrap gap-1">
                {tags.length > 0 ? (
                  tags.map((tag) => (
                    <span key={tag} className="chip text-[11px]">
                      {tag}
                    </span>
                  ))
                ) : (
                  <span className="chip text-[11px]">{t('dashboard.aiInventory.noTags')}</span>
                )}
              </div>

              <p className="mt-2 text-[11px] text-ide-muted">
                {t('dashboard.aiInventory.updatedAt', { updatedAt: formatDate(item.updated_at || item.created_at) })}
              </p>
            </article>
          )
        })}
      </div>

      {!loading && sortedInstances.length === 0 && (
        <p className="mt-3 text-xs text-ide-muted">{t('dashboard.aiInventory.empty')}</p>
      )}
    </section>
  )
}

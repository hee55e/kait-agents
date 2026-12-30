import { useEffect, useState } from 'react'
import { Activity, Bot, Code2, Cpu, Play, Radio, ShieldCheck, UserCircle2, Zap } from 'lucide-react'
import type { DashboardSectionId } from '../config/dashboardSections'
import type { LucideIcon } from 'lucide-react'
import { useTranslation, type TranslationKey } from '../../../locales'
import { dashboardApi, type DashboardRuntimeMonitorSummary } from '../services/dashboardApi'

interface OverviewNavigatorCardProps {
  onSelectSection: (sectionId: DashboardSectionId) => void
}

interface JumpTarget {
  id: DashboardSectionId
  titleKey: TranslationKey
  icon: LucideIcon
}

const JUMP_TARGETS: readonly JumpTarget[] = [
  { id: 'usage', titleKey: 'dashboard.overviewNavigator.targets.usage.title', icon: Activity },
  { id: 'account', titleKey: 'dashboard.overviewNavigator.targets.account.title', icon: UserCircle2 },
  { id: 'ai', titleKey: 'dashboard.overviewNavigator.targets.ai.title', icon: Bot },
  { id: 'security', titleKey: 'dashboard.overviewNavigator.targets.security.title', icon: ShieldCheck },
  { id: 'developer', titleKey: 'dashboard.overviewNavigator.targets.developer.title', icon: Code2 },
]

interface RuntimeTile {
  icon: LucideIcon
  labelKey: TranslationKey
  value: number | string
  accent?: boolean
}

function buildRuntimeTiles(summary: DashboardRuntimeMonitorSummary | null): RuntimeTile[] {
  if (!summary) {
    return [
      { icon: Radio, labelKey: 'dashboard.runtimeMonitor.stats.activeAIs', value: '—' },
      { icon: Play, labelKey: 'dashboard.runtimeMonitor.stats.activeSessions', value: '—' },
      { icon: Cpu, labelKey: 'dashboard.runtimeMonitor.stats.activeExecutions', value: '—' },
      { icon: Zap, labelKey: 'dashboard.runtimeMonitor.stats.liveTokens', value: '—' },
    ]
  }
  const totalTokens = summary.token_totals.total_tokens
  const tokenDisplay = totalTokens >= 1_000_000
    ? `${(totalTokens / 1_000_000).toFixed(1)}M`
    : totalTokens >= 1_000
      ? `${(totalTokens / 1_000).toFixed(1)}K`
      : String(totalTokens)

  return [
    { icon: Radio, labelKey: 'dashboard.runtimeMonitor.stats.activeAIs', value: summary.active_ai_count, accent: summary.active_ai_count > 0 },
    { icon: Play, labelKey: 'dashboard.runtimeMonitor.stats.activeSessions', value: summary.active_session_count, accent: summary.active_session_count > 0 },
    { icon: Cpu, labelKey: 'dashboard.runtimeMonitor.stats.activeExecutions', value: summary.active_execution_count, accent: summary.active_execution_count > 0 },
    { icon: Zap, labelKey: 'dashboard.runtimeMonitor.stats.liveTokens', value: tokenDisplay },
  ]
}

export default function OverviewNavigatorCard({ onSelectSection }: OverviewNavigatorCardProps) {
  const { t } = useTranslation()
  const [summary, setSummary] = useState<DashboardRuntimeMonitorSummary | null>(null)

  useEffect(() => {
    let active = true
    // The summary counts now describe the full active set regardless of `limit`, but
    // token_totals/budget are aggregated over the returned detail rows — so ask for a
    // real page rather than one row, or those two would describe a single execution.
    dashboardApi.getRuntimeMonitor(100)
      .then((res) => { if (active) setSummary(res.summary) })
      .catch(() => {})
    return () => { active = false }
  }, [])

  const runtimeTiles = buildRuntimeTiles(summary)

  return (
    <section className="dashboard-feature-card dashboard-col-5 dashboard-nav-card">
      <p className="text-[10px] font-medium uppercase tracking-[0.14em] text-ide-muted mb-1.5">
        {t('dashboard.runtimeMonitor.title')}
      </p>
      <div className="dashboard-nav-card__grid">
        {runtimeTiles.map((tile) => {
          const Icon = tile.icon
          return (
            <div key={tile.labelKey} className="dashboard-nav-card__tile">
              <div className="dashboard-nav-card__tile-head">
                <Icon size={11} className={tile.accent ? 'text-ide-accent' : 'text-ide-muted'} />
                <span className="dashboard-nav-card__tile-label">{t(tile.labelKey)}</span>
              </div>
              <span className={`dashboard-nav-card__tile-value${tile.accent ? ' text-ide-accent' : ''}`}>
                {tile.value}
              </span>
            </div>
          )
        })}
      </div>

      <p className="text-[10px] font-medium uppercase tracking-[0.14em] text-ide-muted mb-1 mt-2">
        {t('dashboard.overviewNavigator.title')}
      </p>
      <div className="dashboard-nav-card__grid">
        {JUMP_TARGETS.map((target) => {
          const Icon = target.icon
          return (
            <button
              key={target.id}
              type="button"
              onClick={() => onSelectSection(target.id)}
              className="dashboard-nav-card__item"
            >
              <span className="dashboard-nav-card__item-icon">
                <Icon size={12} />
              </span>
              <span className="dashboard-nav-card__item-title">{t(target.titleKey)}</span>
            </button>
          )
        })}
      </div>
    </section>
  )
}

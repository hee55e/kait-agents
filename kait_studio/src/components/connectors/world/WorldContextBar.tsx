import { Plus, RefreshCw } from 'lucide-react'
import clsx from 'clsx'

import { useTranslation } from '../../../locales'
import { countSelectedRoutes } from './worldModel'
import type { WorldCapabilityStatus, WorldRoute } from './worldTypes'

interface WorldContextBarProps {
  className?: string
  connectorId?: string
  bindingSetCount: number
  runtimeBindingSetName: string | null
  inspectedBindingSetName: string | null
  selectedBindingSetName: string | null
  routeSelections: Partial<Record<WorldRoute, string | null>>
  capabilityCounts: Record<WorldCapabilityStatus, number>
  actionPending: boolean
  onRefresh: () => Promise<void> | void
  onCreateNew: () => void
}

export function WorldContextBar({
  className,
  connectorId,
  bindingSetCount,
  runtimeBindingSetName,
  inspectedBindingSetName,
  selectedBindingSetName,
  routeSelections,
  capabilityCounts,
  actionPending,
  onRefresh,
  onCreateNew,
}: WorldContextBarProps) {
  const { t } = useTranslation()
  const noneLabel = t('worldConnector.context.none')
  const selectedRoutes = countSelectedRoutes(routeSelections)
  const inspectionLabel = selectedBindingSetName || inspectedBindingSetName || noneLabel
  const runtimeLabel = runtimeBindingSetName || noneLabel

  const metrics = [
    {
      label: t('worldConnector.context.runtime'),
      value: runtimeLabel,
      detail: connectorId || 'native-world',
      tone: 'runtime',
    },
    {
      label: t('worldConnector.context.inspecting'),
      value: inspectionLabel,
      detail: t('worldConnector.context.bindingSetCount', { count: bindingSetCount }),
      tone: 'selection',
    },
    {
      label: t('worldConnector.context.available'),
      value: String(capabilityCounts.available),
      detail: t('worldConnector.context.capabilityCount'),
      tone: 'available',
    },
    {
      label: t('worldConnector.context.routes'),
      value: String(selectedRoutes),
      detail: t('worldConnector.context.routeCount'),
      tone: 'routes',
    },
  ]

  return (
    <section className={clsx('world-connector-context-bar world-connector-toolbar', className)} aria-label={t('worldConnector.context.title')}>
      <div className="world-connector-context-copy">
        <span className="world-connector-context-eyebrow">{t('worldConnector.context.eyebrow')}</span>
        <strong>{t('worldConnector.context.title')}</strong>
        <span>{t('worldConnector.context.subtitle')}</span>
      </div>

      <div className="world-connector-context-metrics">
        {metrics.map((metric) => (
          <div key={metric.label} className={clsx('world-connector-context-metric', `world-connector-context-metric--${metric.tone}`)}>
            <span>{metric.label}</span>
            <strong title={metric.value}>{metric.value}</strong>
            <small>{metric.detail}</small>
          </div>
        ))}
      </div>

      <div className="world-connector-context-actions">
        <button
          type="button"
          className="btn-secondary-sm flex items-center gap-2"
          onClick={() => void onRefresh()}
          disabled={actionPending}
        >
          <RefreshCw size={14} />
          <span>{t('worldConnector.actions.refresh')}</span>
        </button>
        <button
          type="button"
          className="btn-primary-sm flex items-center gap-2"
          onClick={onCreateNew}
          disabled={actionPending}
        >
          <Plus size={14} />
          <span>{t('worldConnector.actions.newBindingSet')}</span>
        </button>
      </div>
    </section>
  )
}

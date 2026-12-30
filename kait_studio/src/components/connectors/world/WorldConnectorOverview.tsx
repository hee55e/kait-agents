import clsx from 'clsx'

import { useTranslation } from '../../../locales'
import { CAPABILITY_STATUS_LABEL_KEYS, ROUTE_ORDER } from './worldConstants'
import { countSelectedRoutes, countUniqueCandidateEngines, resolveWorldRouteLabel } from './worldModel'
import { getRouteStatusClassName, ROUTE_ICONS } from './worldPresentation'
import type { WorldCapabilityRow, WorldCapabilityStatus, WorldRoute } from './worldTypes'

interface WorldConnectorOverviewProps {
  className?: string
  connectorId?: string
  bindingSetCount: number
  capabilityRows: WorldCapabilityRow[]
  capabilityCounts: Record<WorldCapabilityStatus, number>
  routeSelections: Partial<Record<WorldRoute, string | null>>
  inspectedBindingSetName: string | null
}

export function WorldConnectorOverview({
  className,
  connectorId,
  bindingSetCount,
  capabilityRows,
  capabilityCounts,
  routeSelections,
  inspectedBindingSetName,
}: WorldConnectorOverviewProps) {
  const { t } = useTranslation()
  const selectedRoutes = countSelectedRoutes(routeSelections)
  const candidateEngines = countUniqueCandidateEngines(capabilityRows)
  const routeRowsByPath = new Map<WorldRoute, WorldCapabilityRow>()
  capabilityRows.forEach((row) => routeRowsByPath.set(row.path, row))

  const metrics = [
    {
      label: t('worldConnector.sections.bindingSets.title'),
      value: bindingSetCount,
    },
    {
      label: t('worldConnector.actions.selected'),
      value: selectedRoutes,
    },
    {
      label: t(CAPABILITY_STATUS_LABEL_KEYS.available),
      value: capabilityCounts.available,
    },
    {
      label: t('worldConnector.sections.editor.routePickerTitle'),
      value: candidateEngines,
    },
  ]

  return (
    <section className={clsx('world-connector-overview', className)} aria-label={t('worldConnector.title')}>
      <div className="world-connector-hero">
        <div className="world-connector-hero-copy">
          <div className="world-connector-eyebrow">{connectorId || 'native-world'}</div>
          <h3 className="world-connector-title">{t('worldConnector.title')}</h3>
          <p className="world-connector-subtitle">{t('worldConnector.subtitle')}</p>
        </div>
        <div className="world-connector-metrics" aria-label={t('worldConnector.sections.capabilities.title')}>
          {metrics.map((metric) => (
            <div key={metric.label} className="world-connector-metric">
              <span className="world-connector-metric-value">{metric.value}</span>
              <span className="world-connector-metric-label">{metric.label}</span>
            </div>
          ))}
        </div>
      </div>

      <div className="world-connector-route-map" aria-label={t('worldConnector.sections.editor.routePickerTitle')}>
        {ROUTE_ORDER.map((route) => {
          const RouteIcon = ROUTE_ICONS[route]
          const row = routeRowsByPath.get(route)
          const selected = Boolean(routeSelections[route])
          const routeLabel = resolveWorldRouteLabel(route, t)
          return (
            <div
              key={route}
              className={clsx(getRouteStatusClassName(row?.status), selected && 'world-connector-route-node--selected')}
              title={routeLabel}
            >
              <RouteIcon size={13} />
              <span>{routeLabel}</span>
            </div>
          )
        })}
        {inspectedBindingSetName && (
          <div className="world-connector-runtime-chip">
            <span>{t('worldConnector.badges.runtime')}</span>
            <strong>{inspectedBindingSetName}</strong>
          </div>
        )}
      </div>
    </section>
  )
}

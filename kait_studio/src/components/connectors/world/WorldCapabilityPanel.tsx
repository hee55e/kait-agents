import { AlertCircle } from 'lucide-react'
import clsx from 'clsx'

import { useTranslation } from '../../../locales'
import {
  CAPABILITY_STATUS_LABEL_KEYS,
  WORLD_CAPABILITY_STATUSES,
} from './worldConstants'
import { formatEngineLabel, resolveWorldRouteLabel } from './worldModel'
import { CAPABILITY_STATUS_ICONS, getCapabilityStatusClassName, ROUTE_ICONS } from './worldPresentation'
import type { WorldCapabilityRow, WorldCapabilityStatus } from './worldTypes'

interface WorldCapabilityPanelProps {
  className?: string
  capabilityRows: WorldCapabilityRow[]
  capabilityCounts: Record<WorldCapabilityStatus, number>
  inspectedBindingSetName: string | null
}

export function WorldCapabilityPanel({
  className,
  capabilityRows,
  capabilityCounts,
  inspectedBindingSetName,
}: WorldCapabilityPanelProps) {
  const { t } = useTranslation()
  const noEngineLabel = t('worldConnector.engine.clearSelection')

  return (
    <section className={clsx('settings-group', className)}>
      <div className="settings-group-label">{t('worldConnector.sections.capabilities.title')}</div>
      <div className="world-connector-section-body">
        <div className="world-connector-status-strip">
          {WORLD_CAPABILITY_STATUSES.map((status) => {
            const StatusIcon = CAPABILITY_STATUS_ICONS[status]
            return (
              <span key={status} className={getCapabilityStatusClassName(status)}>
                <StatusIcon size={11} />
                <span>{t(CAPABILITY_STATUS_LABEL_KEYS[status])}</span>
                <strong>{capabilityCounts[status]}</strong>
              </span>
            )
          })}
          {inspectedBindingSetName && (
            <span className="world-connector-runtime-pill">
              <span>{t('worldConnector.badges.runtime')}</span>
              <strong>{inspectedBindingSetName}</strong>
            </span>
          )}
        </div>

        {capabilityRows.length === 0 ? (
          <div className="settings-empty settings-empty--muted">
            <AlertCircle size={16} className="settings-empty-icon" />
            <div className="settings-empty-text">{t('worldConnector.sections.capabilities.empty')}</div>
          </div>
        ) : (
          <div className="world-connector-route-list">
            {capabilityRows.map((row) => {
              const StatusIcon = CAPABILITY_STATUS_ICONS[row.status]
              const RouteIcon = ROUTE_ICONS[row.path]
              const routeLabel = resolveWorldRouteLabel(row.path, t)
              return (
                <article key={row.path} className="world-connector-route-card">
                  <div className="world-connector-route-card-main">
                    <span className="world-connector-route-icon"><RouteIcon size={14} /></span>
                    <div className="world-connector-route-copy">
                      <div className="world-connector-route-title">{routeLabel}</div>
                      <div className="world-connector-route-subtitle">{row.operation}</div>
                    </div>
                    <span className={getCapabilityStatusClassName(row.status)}>
                      <StatusIcon size={11} />
                      {t(CAPABILITY_STATUS_LABEL_KEYS[row.status])}
                    </span>
                  </div>
                  <div className="world-connector-route-meta">
                    <code>{formatEngineLabel(row.selected_engine, noEngineLabel)}</code>
                    {row.resolved_route?.target_ref ? <span>{row.resolved_route.target_ref}</span> : null}
                    {row.candidate_engines.length > 0 ? <span>{row.candidate_engines.length}</span> : null}
                  </div>
                  {row.reason && <p className="world-connector-route-reason">{row.reason}</p>}
                </article>
              )
            })}
          </div>
        )}
      </div>
    </section>
  )
}

import clsx from 'clsx'

import { useTranslation } from '../../../../locales'
import { CAPABILITY_STATUS_LABEL_KEYS } from '../worldConstants'
import { findEngineById, formatEngineLabel, resolveWorldRouteLabel } from '../worldModel'
import { CAPABILITY_STATUS_ICONS, getCapabilityStatusClassName, ROUTE_ICONS } from '../worldPresentation'
import type { WorldCapabilityRow, WorldRoute } from '../worldTypes'

interface WorldRouteRowProps {
  route: WorldRoute
  row?: WorldCapabilityRow
  selectedEngineId: string | null | undefined
  onSelectRouteEngine: (route: WorldRoute, engineId: string | null) => void
}

export function WorldRouteRow({ route, row, selectedEngineId, onSelectRouteEngine }: WorldRouteRowProps) {
  const { t } = useTranslation()
  const RouteIcon = ROUTE_ICONS[route]
  const status = row?.status || 'unsupported'
  const StatusIcon = CAPABILITY_STATUS_ICONS[status]
  const candidates = row?.candidate_engines || []
  const selectedEngine = findEngineById(candidates, selectedEngineId) || row?.selected_engine
  const routeLabel = resolveWorldRouteLabel(route, t)

  return (
    <article className="world-route-row">
      <div className="world-route-row-header">
        <span className="world-connector-route-icon"><RouteIcon size={15} /></span>
        <div className="world-connector-route-copy">
          <strong className="world-connector-route-title">{routeLabel}</strong>
          <span className="world-connector-route-subtitle">{row?.operation || t('worldConnector.context.noOperation')}</span>
        </div>
        <span className={getCapabilityStatusClassName(status)}>
          <StatusIcon size={12} />
          <span>{t(CAPABILITY_STATUS_LABEL_KEYS[status])}</span>
        </span>
      </div>

      <div className="world-route-row-meta">
        <span>{t('worldConnector.context.selectedEngine')}</span>
        <code>{formatEngineLabel(selectedEngine, t('worldConnector.engine.clearSelection'))}</code>
        {row?.resolved_route?.target_ref ? <span>{row.resolved_route.target_ref}</span> : null}
        {candidates.length > 0 ? <span>{t('worldConnector.context.candidateCount', { count: candidates.length })}</span> : null}
      </div>

      <label className="world-connector-field world-route-row-select" htmlFor={`world-route-${route}`}>
        <span>{t('worldConnector.sections.editor.routePickerTitle')}</span>
        <select
          id={`world-route-${route}`}
          className="settings-input w-full"
          value={selectedEngineId || ''}
          onChange={(event) => onSelectRouteEngine(route, event.target.value || null)}
        >
          <option value="">{t('worldConnector.engine.clearSelection')}</option>
          {candidates.map((candidate) => (
            <option key={`${route}-${candidate.engine_id}`} value={candidate.engine_id}>
              {candidate.display_name}
            </option>
          ))}
        </select>
      </label>

      {candidates.length > 0 ? (
        <div className="world-route-row-candidates">
          {candidates.map((candidate) => {
            const isSelected = selectedEngineId === candidate.engine_id
            return (
              <button
                key={`${route}-${candidate.engine_id}`}
                type="button"
                className={clsx('world-connector-engine-pill', isSelected && 'world-connector-engine-pill--selected')}
                onClick={() => onSelectRouteEngine(route, candidate.engine_id)}
              >
                <span>{candidate.display_name}</span>
                {candidate.slot ? <small>{candidate.slot}</small> : null}
              </button>
            )
          })}
        </div>
      ) : (
        <p className="world-connector-empty-inline">{t('worldConnector.sections.capabilities.empty')}</p>
      )}

      {row?.reason ? <p className="world-connector-route-reason">{row.reason}</p> : null}
    </article>
  )
}

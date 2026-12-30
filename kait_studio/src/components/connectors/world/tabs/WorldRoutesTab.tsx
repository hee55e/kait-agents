import { useTranslation } from '../../../../locales'
import { ROUTE_ORDER } from '../worldConstants'
import { WorldRouteRow } from './WorldRouteRow'
import type { WorldCapabilityRow, WorldEditorState, WorldRoute } from '../worldTypes'

interface WorldRoutesTabProps {
  editor: WorldEditorState
  routeRowsByPath: Map<WorldRoute, WorldCapabilityRow>
  onSelectRouteEngine: (route: WorldRoute, engineId: string | null) => void
}

export function WorldRoutesTab({ editor, routeRowsByPath, onSelectRouteEngine }: WorldRoutesTabProps) {
  const { t } = useTranslation()

  return (
    <div className="world-workbench-tab-stack">
      <div className="world-workbench-tab-heading">
        <div>
          <span className="world-workbench-tab-eyebrow">{t('worldConnector.workbench.routesEyebrow')}</span>
          <h3>{t('worldConnector.workbench.routesTitle')}</h3>
        </div>
        <p>{t('worldConnector.workbench.routesDescription')}</p>
      </div>
      <section className="settings-group world-connector-route-configuration" aria-label={t('worldConnector.workbench.routeConfigurationLabel')}>
        <div className="settings-group-label">{t('worldConnector.workbench.routeEngineSelection')}</div>
        <div className="world-connector-section-body">
          <div className="world-route-grid">
            {ROUTE_ORDER.map((route) => (
              <WorldRouteRow
                key={route}
                route={route}
                row={routeRowsByPath.get(route)}
                selectedEngineId={editor.routeSelections[route]}
                onSelectRouteEngine={onSelectRouteEngine}
              />
            ))}
          </div>
        </div>
      </section>
    </div>
  )
}

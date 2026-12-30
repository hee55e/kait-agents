import { useTranslation } from '../../../../locales'
import { WorldCapabilityPanel } from '../WorldCapabilityPanel'
import { WorldConnectorOverview } from '../WorldConnectorOverview'
import type { WorldCapabilityStatus, WorldCapabilityRow, WorldRoute } from '../worldTypes'

interface WorldOverviewTabProps {
  connectorId?: string
  bindingSetCount: number
  capabilityRows: WorldCapabilityRow[]
  capabilityCounts: Record<WorldCapabilityStatus, number>
  routeSelections: Partial<Record<WorldRoute, string | null>>
  inspectedBindingSetName: string | null
}

export function WorldOverviewTab({
  connectorId,
  bindingSetCount,
  capabilityRows,
  capabilityCounts,
  routeSelections,
  inspectedBindingSetName,
}: WorldOverviewTabProps) {
  const { t } = useTranslation()

  return (
    <div className="world-workbench-tab-stack">
      <div className="world-workbench-tab-heading">
        <div>
          <span className="world-workbench-tab-eyebrow">{t('worldConnector.workbench.overviewEyebrow')}</span>
          <h3>{t('worldConnector.workbench.overviewTitle')}</h3>
        </div>
        <p>{t('worldConnector.workbench.overviewDescription')}</p>
      </div>
      <WorldConnectorOverview
        className="world-connector-overview"
        connectorId={connectorId}
        bindingSetCount={bindingSetCount}
        capabilityRows={capabilityRows}
        capabilityCounts={capabilityCounts}
        routeSelections={routeSelections}
        inspectedBindingSetName={inspectedBindingSetName}
      />
      <WorldCapabilityPanel
        className="world-connector-capabilities"
        capabilityRows={capabilityRows}
        capabilityCounts={capabilityCounts}
        inspectedBindingSetName={inspectedBindingSetName}
      />
    </div>
  )
}

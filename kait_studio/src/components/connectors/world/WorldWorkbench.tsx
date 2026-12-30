import { useState } from 'react'
import clsx from 'clsx'

import { ConnectorStatusToast } from '../shared/ConnectorStatusToast'
import { useTranslation } from '../../../locales'
import { useWorldConnectorController } from './useWorldConnectorController'
import { WorldContextBar } from './WorldContextBar'
import { WorldSaveBar } from './WorldSaveBar'
import { WorldBindingSetsTab } from './tabs/WorldBindingSetsTab'
import { WorldOverviewTab } from './tabs/WorldOverviewTab'
import { WorldRoutesTab } from './tabs/WorldRoutesTab'

type WorldConnectorController = ReturnType<typeof useWorldConnectorController>
type WorldWorkbenchTab = 'overview' | 'binding-sets' | 'routes'

interface WorldWorkbenchProps {
  controller: WorldConnectorController
  connectorId?: string
  platform?: boolean
  processorActivationLabel?: string
}

export function WorldWorkbench({
  controller,
  connectorId,
  platform = false,
  processorActivationLabel,
}: WorldWorkbenchProps) {
  const { t } = useTranslation()
  const [activeTab, setActiveTab] = useState<WorldWorkbenchTab>('binding-sets')

  const tabs: Array<{ id: WorldWorkbenchTab; label: string; description: string }> = [
    {
      id: 'overview',
      label: t('worldConnector.tabs.overview'),
      description: t('worldConnector.tabs.overviewDescription'),
    },
    {
      id: 'binding-sets',
      label: t('worldConnector.tabs.bindingSets'),
      description: t('worldConnector.tabs.bindingSetsDescription'),
    },
    {
      id: 'routes',
      label: t('worldConnector.tabs.routes'),
      description: t('worldConnector.tabs.routesDescription'),
    },
  ]

  const selectTab = (tab: WorldWorkbenchTab) => setActiveTab(tab)
  const handleCreateNew = () => {
    controller.handleCreateNew()
    setActiveTab('binding-sets')
  }
  const handleSelectBindingSet = async (bindingSetName: string) => {
    setActiveTab('binding-sets')
    await controller.handleSelectBindingSet(bindingSetName)
  }

  return (
    <div className={clsx('world-connector-workbench', platform && 'world-connector-workbench--platform')}>
      <ConnectorStatusToast error={controller.feedback.error} success={controller.feedback.success} />

      <WorldContextBar
        connectorId={connectorId}
        bindingSetCount={controller.bindingSets.length}
        runtimeBindingSetName={controller.runtimeBindingSet?.name || null}
        inspectedBindingSetName={controller.inspectedBindingSetName}
        selectedBindingSetName={controller.selectedBindingSetName}
        routeSelections={controller.editor.routeSelections}
        capabilityCounts={controller.capabilityCounts}
        actionPending={controller.actionPending}
        onRefresh={controller.handleRefresh}
        onCreateNew={handleCreateNew}
      />

      <div className="world-workbench-tabs-shell">
        <nav className="world-workbench-tabs" aria-label={t('worldConnector.tabs.title')} role="tablist">
          {tabs.map((tab) => {
            const isActive = activeTab === tab.id
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={isActive}
                className={clsx('world-workbench-tab', isActive && 'world-workbench-tab--active')}
                onClick={() => selectTab(tab.id)}
              >
                <span>{tab.label}</span>
                <small>{tab.description}</small>
              </button>
            )
          })}
        </nav>
      </div>

      <main className="world-workbench-content">
        {activeTab === 'overview' && (
          <WorldOverviewTab
            connectorId={connectorId}
            bindingSetCount={controller.bindingSets.length}
            capabilityRows={controller.capabilityRows}
            capabilityCounts={controller.capabilityCounts}
            routeSelections={controller.editor.routeSelections}
            inspectedBindingSetName={controller.inspectedBindingSetName}
          />
        )}
        {activeTab === 'binding-sets' && (
          <WorldBindingSetsTab
            bindingSets={controller.bindingSets}
            selectedBindingSetName={controller.selectedBindingSetName}
            editor={controller.editor}
            actionPending={controller.actionPending}
            onSelect={handleSelectBindingSet}
            onActivate={controller.handleActivate}

            processorActivationLabel={processorActivationLabel}
            onDelete={controller.handleDelete}
            onFieldChange={controller.handleFieldChange}
          />
        )}
        {activeTab === 'routes' && (
          <WorldRoutesTab
            editor={controller.editor}
            routeRowsByPath={controller.routeRowsByPath}
            onSelectRouteEngine={controller.handleSelectRouteEngine}
          />
        )}
      </main>

      <WorldSaveBar
        editor={controller.editor}
        selectedBindingSetName={controller.selectedBindingSetName}
        actionPending={controller.actionPending}
        onDelete={controller.handleDelete}
        onSave={controller.handleSave}
      />
    </div>
  )
}

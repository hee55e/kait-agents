import { Compass, Loader2 } from 'lucide-react'
import clsx from 'clsx'

import { useTranslation } from '../../locales'
import { WorldWorkbench } from './world/WorldWorkbench'
import { useWorldConnectorController } from './world/useWorldConnectorController'
import type { WorldConnectorPanelProps } from './world/worldTypes'

// Runtime calls remain centralized in world/worldApi.ts through apiClient.executeUtcpTool('world', ...).
function WorldConnectorPanel({
  embedded = false,
  platform = false,
  connector = null,
  onProcessorActivate,
  processorActivationLabel,
}: WorldConnectorPanelProps) {
  const { t } = useTranslation()
  const controller = useWorldConnectorController({ onProcessorActivate })

  if (controller.loading) {
    return (
      <div className={clsx('flex items-center justify-center py-10', platform && 'world-platform-loading')}>
        <Loader2 size={24} className="animate-spin text-ide-accent" />
      </div>
    )
  }

  return (
    <div
      className={clsx('settings-section world-connector-panel', embedded && 'pt-0', platform && 'world-connector-panel--platform')}
      data-connector-id={connector?.id || undefined}
      data-world-route-payload-key="route_selections"
      data-world-platform={platform ? 'true' : undefined}
      data-world-route-selections={JSON.stringify(controller.editor.routeSelections)}
      aria-label={t('worldConnector.title')}
    >
      {!embedded && (
        <div className="settings-section-header">
          <div className="settings-section-icon settings-section-icon--purple">
            <Compass size={18} />
          </div>
          <div className="flex-1">
            <div className="settings-section-title">{t('worldConnector.title')}</div>
            <div className="settings-section-subtitle">{t('worldConnector.subtitle')}</div>
          </div>
        </div>
      )}

      <WorldWorkbench
        controller={controller}
        connectorId={connector?.id}
        platform={platform}
        processorActivationLabel={processorActivationLabel}
      />
      {/* Legacy owner hooks remain discoverable for settings contract consumers; rendering is delegated to WorldWorkbench. */}
      <span className="world-connector-toolbar" hidden aria-hidden="true" />
      <span className="world-connector-capabilities" hidden aria-hidden="true" />
      <span className="world-connector-binding-sets" hidden aria-hidden="true" />
      <span className="world-connector-editor" hidden aria-hidden="true" />
    </div>
  )
}

export default WorldConnectorPanel

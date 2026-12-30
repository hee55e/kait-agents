import { memo, type KeyboardEvent as ReactKeyboardEvent, type ReactNode } from 'react'
import clsx from 'clsx'
import { Cpu, Monitor, Network, Plug, ShieldCheck, Smartphone } from 'lucide-react'

import { useTranslation, type TranslationKey } from '../../../locales'
import { resolveConnectorPresentation } from '../shared/connectorLocalization'
import {
  resolveDeviceMeshPrimaryEntry,
  resolveDeviceMeshRole,
  type DeviceMeshRole,
} from './deviceMeshGrouping'
import type { DeviceMeshConnectorEntry, DeviceMeshConnectorLike } from './types'

export interface DeviceMeshSuiteCardProps<TConnector extends DeviceMeshConnectorLike = DeviceMeshConnectorLike> {
  entries: DeviceMeshConnectorEntry<TConnector>[]
  onDetails: (connectorId: string) => void
  variant?: 'hero' | 'compact'
}

function getDeviceMeshRoleLabel(
  role: DeviceMeshRole,
  t: (key: TranslationKey, params?: Record<string, string | number>) => string,
): string {
  if (role === 'core') return t('nativeConnectors.deviceMesh.coreLabel')
  if (role === 'android') return t('nativeConnectors.deviceMesh.androidLabel')
  if (role === 'desktop') return t('nativeConnectors.deviceMesh.desktopLabel')
  return t('nativeConnectors.deviceMesh.peerLabel')
}

function renderDeviceMeshRoleIcon(role: DeviceMeshRole): ReactNode {
  if (role === 'core') return <Cpu size={17} />
  if (role === 'android') return <Smartphone size={17} />
  if (role === 'desktop') return <Monitor size={17} />
  return <Plug size={17} />
}

const DeviceMeshSuiteCard = memo(function DeviceMeshSuiteCard<TConnector extends DeviceMeshConnectorLike>({
  entries,
  onDetails,
  variant = 'hero',
}: DeviceMeshSuiteCardProps<TConnector>) {
  const { t } = useTranslation()
  const primaryEntry = resolveDeviceMeshPrimaryEntry(entries)
  const connectedCount = entries.filter(({ connector }) => connector.is_connected).length
  const readyCount = entries.filter(({ connector }) => connector.is_ready !== false).length
  const status = connectedCount > 0 ? 'connected' : 'disconnected'
  const isCompact = variant === 'compact'

  const handleOpenPrimary = () => {
    if (primaryEntry) onDetails(primaryEntry.connector.id)
  }

  const handleKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key !== 'Enter' && event.key !== ' ') return
    event.preventDefault()
    handleOpenPrimary()
  }

  return (
    <div
      className={clsx(
        'connector-device-mesh-card connector-device-mesh-card--clickable',
        isCompact ? 'connector-device-mesh-card--compact' : 'connector-device-mesh-card--hero',
      )}
      role="button"
      tabIndex={0}
      onClick={handleOpenPrimary}
      onKeyDown={handleKeyDown}
      aria-label={t('nativeConnectors.deviceMesh.title')}
    >
      <span className={clsx('connector-status-dot', `connector-status-dot--${status}`)} aria-hidden="true" />
      <div className="connector-device-mesh-hero" aria-hidden="true">
        <div className="connector-device-mesh-orbit">
          <span className="connector-device-mesh-node connector-device-mesh-node--core"><Cpu size={18} /></span>
          <span className="connector-device-mesh-node connector-device-mesh-node--android"><Smartphone size={18} /></span>
          <span className="connector-device-mesh-node connector-device-mesh-node--desktop"><Monitor size={18} /></span>
          <span className="connector-device-mesh-orbit-center"><Network size={22} /></span>
        </div>
      </div>

      <div className="connector-device-mesh-content">
        <div className="connector-device-mesh-kicker">
          <Network size={13} />
          <span>{t('nativeConnectors.deviceMesh.eyebrow')}</span>
        </div>
        <h3 className="connector-device-mesh-title">{t('nativeConnectors.deviceMesh.title')}</h3>
        <p className="connector-device-mesh-description">{t('nativeConnectors.deviceMesh.subtitle')}</p>

        <div className="connector-device-mesh-members">
          {entries.map(({ connector }) => {
            const role = resolveDeviceMeshRole(connector.id)
            const { displayName } = resolveConnectorPresentation(connector, t)
            return (
              <button
                key={connector.id}
                type="button"
                className={clsx('connector-device-mesh-member', `connector-device-mesh-member--${role}`)}
                onClick={(event) => {
                  event.stopPropagation()
                  onDetails(connector.id)
                }}
              >
                <span className="connector-device-mesh-member-icon" aria-hidden="true">
                  {renderDeviceMeshRoleIcon(role)}
                </span>
                <span className="connector-device-mesh-member-copy">
                  <span className="connector-device-mesh-member-role">{getDeviceMeshRoleLabel(role, t)}</span>
                  <span className="connector-device-mesh-member-name">{displayName}</span>
                </span>
              </button>
            )
          })}
        </div>

        <div className="connector-device-mesh-footer">
          <span className="connector-device-mesh-footnote">
            <ShieldCheck size={13} />
            {t('nativeConnectors.deviceMesh.nativeRuntime')}
          </span>
          <span className="connector-device-mesh-count">
            {t('nativeConnectors.deviceMesh.memberCount', { count: entries.length })}
            {' · '}
            {t('nativeConnectors.deviceMesh.readyCount', { count: readyCount })}
          </span>
        </div>
      </div>
    </div>
  )
})

DeviceMeshSuiteCard.displayName = 'DeviceMeshSuiteCard'

export default DeviceMeshSuiteCard

import { Compass, SlidersHorizontal, X } from 'lucide-react'

import { useTranslation } from '../../locales'
import WorldConnectorPanel from './WorldConnectorPanel'
import { resolveConnectorPresentation } from './shared/connectorLocalization'

interface WorldPlatformConnector {
  id?: string
  connector_type?: string
  display_name?: string
  description?: string
  icon_url?: string
  metadata?: Record<string, unknown> | null
}

interface WorldConnectorPlatformModalProps {
  connector: WorldPlatformConnector
  onClose: () => void
}

function WorldConnectorPlatformModal({ connector, onClose }: WorldConnectorPlatformModalProps) {
  const { t } = useTranslation()
  const { displayName } = resolveConnectorPresentation(connector, t)

  return (
    <div className="platform-modal-stage z-modal world-platform-overlay">
      <section
        className="modal-surface-solid modal-product-opaque world-platform-modal animate-in fade-in zoom-in-95 duration-200"
        aria-labelledby="world-platform-title"
      >
        <header className="world-platform-header">
          <div className="world-platform-title-cluster">
            <div className="world-platform-logo" aria-hidden="true">
              <Compass size={22} />
              <span className="world-platform-logo-orbit" />
              <span className="world-platform-logo-pulse" />
            </div>
            <div className="world-platform-title-copy">
              <div className="world-platform-eyebrow">{t('worldConnector.platform.eyebrow')}</div>
              <h2 id="world-platform-title" className="world-platform-title">
                {t('worldConnector.platform.title')}
              </h2>
              <p className="world-platform-subtitle">
                {displayName} · {t('worldConnector.platform.router.subtitle')}
              </p>
            </div>
          </div>

          <div className="world-platform-header-actions">
            <div className="world-platform-contract-pill">
              <SlidersHorizontal size={14} />
              <span>{t('worldConnector.platform.router.contract')}</span>
            </div>
            <button
              type="button"
              onClick={onClose}
              className="btn-icon world-platform-close"
              aria-label={t('worldConnector.platform.closeLabel')}
            >
              <X size={18} />
            </button>
          </div>
        </header>

        <div className="world-platform-workbench-body">
          <WorldConnectorPanel embedded platform connector={connector} />
        </div>
      </section>
    </div>
  )
}

export default WorldConnectorPlatformModal

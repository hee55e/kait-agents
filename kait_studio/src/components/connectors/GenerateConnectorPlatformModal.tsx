import { SlidersHorizontal, Wand2, X } from 'lucide-react'

import { useTranslation } from '../../locales'
import GenerateConnectorSettingsSurface from './shared/GenerateConnectorSettingsSurface'
import { resolveConnectorPresentation } from './shared/connectorLocalization'

interface GeneratePlatformConnector {
  id?: string
  connector_type?: string
  display_name?: string
  description?: string
  icon_url?: string
  metadata?: Record<string, unknown> | null
}

interface GenerateConnectorPlatformModalProps {
  connector: GeneratePlatformConnector
  onClose: () => void
}

function GenerateConnectorPlatformModal({ connector, onClose }: GenerateConnectorPlatformModalProps) {
  const { t } = useTranslation()
  const { displayName } = resolveConnectorPresentation(connector, t)

  return (
    <div className="platform-modal-stage z-modal generate-platform-overlay">
      <section
        className="modal-surface-solid modal-product-opaque generate-platform-modal generate-platform-modal--workbench animate-in fade-in zoom-in-95 duration-200"
        aria-labelledby="generate-platform-title"
      >
        <header className="generate-platform-header generate-platform-header--workbench">
          <div className="generate-platform-title-cluster">
            <div className="generate-platform-logo" aria-hidden="true">
              <Wand2 size={22} />
              <span className="generate-platform-logo-pulse" />
            </div>
            <div>
              <div className="generate-platform-eyebrow">{t('generateConnector.platform.eyebrow')}</div>
              <h2 id="generate-platform-title" className="generate-platform-title">
                {t('generateConnector.platform.title')}
              </h2>
              <p className="generate-platform-subtitle">
                {displayName} · {t('generateConnector.platform.router.subtitle')}
              </p>
            </div>
          </div>

          <div className="generate-platform-header-actions">
            <div className="generate-platform-contract-pill">
              <SlidersHorizontal size={14} />
              <span>{t('generateConnector.platform.contracts')}</span>
            </div>
            <button
              type="button"
              onClick={onClose}
              className="btn-icon generate-platform-close"
              aria-label={t('generateConnector.platform.closeLabel')}
            >
              <X size={18} />
            </button>
          </div>
        </header>

        <div className="generate-platform-workbench-body">
          <GenerateConnectorSettingsSurface connector={connector} presentation="platform" />
        </div>
      </section>
    </div>
  )
}

export default GenerateConnectorPlatformModal

import { useId, useState, type KeyboardEvent } from 'react'
import { Route, ShieldCheck } from 'lucide-react'
import clsx from 'clsx'

import { useTranslation } from '../../../locales'
import GenerateConnectorPanel from '../GenerateConnectorPanel'
import type { ConnectorProfileUseSiteContext } from '../../../stores/uiStore'
import NativePolicyConfigPanel from '../NativePolicyConfigPanel'
import { getNativePolicyConfigSpecForConnector } from './nativePolicyConfigContract'

type GenerateSettingsTab = 'routing' | 'policy'

type GenerateSettingsConnector = {
  id?: string
  connector_type?: string
  metadata?: Record<string, unknown> | null
} | null | undefined

interface GenerateConnectorSettingsSurfaceProps {
  connector: GenerateSettingsConnector
  presentation?: 'embedded' | 'platform' | 'use_site'
  onProcessorActivate?: (bindingSetName: string) => Promise<void> | void
  processorActivationLabel?: string
  useSiteContext?: ConnectorProfileUseSiteContext
}

const PLATFORM_TAB_ORDER: GenerateSettingsTab[] = ['routing', 'policy']

function GenerateConnectorSettingsSurface({
  connector,
  presentation = 'embedded',
  onProcessorActivate,
  processorActivationLabel,
  useSiteContext,
}: GenerateConnectorSettingsSurfaceProps) {
  const { t } = useTranslation()
  const tabIdPrefix = useId()
  const [activeTab, setActiveTab] = useState<GenerateSettingsTab>('routing')
  const policySpec = getNativePolicyConfigSpecForConnector(connector)

  if (presentation === 'embedded') {
    return (
      <>
        {policySpec && <NativePolicyConfigPanel spec={policySpec} embedded connector={connector} />}
        <GenerateConnectorPanel
          embedded
          connector={connector}
          onProcessorActivate={onProcessorActivate}
          processorActivationLabel={processorActivationLabel}
          useSiteContext={useSiteContext}
          key={useSiteContext ? JSON.stringify([useSiteContext.aiInstanceId, useSiteContext.processorId, useSiteContext.nodeId]) : 'global'}
        />
      </>
    )
  }

  const useSitePresentation = presentation === 'use_site'
  const availableTabs = policySpec && !useSitePresentation
    ? PLATFORM_TAB_ORDER
    : PLATFORM_TAB_ORDER.filter((tab) => tab !== 'policy')
  const selectTab = (tab: GenerateSettingsTab) => {
    if (tab === 'policy' && !policySpec) return
    setActiveTab(tab)
  }
  const handleTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>, currentTab: GenerateSettingsTab) => {
    const currentIndex = availableTabs.indexOf(currentTab)
    let nextIndex = currentIndex
    if (event.key === 'ArrowRight') nextIndex = (currentIndex + 1) % availableTabs.length
    if (event.key === 'ArrowLeft') nextIndex = (currentIndex - 1 + availableTabs.length) % availableTabs.length
    if (event.key === 'Home') nextIndex = 0
    if (event.key === 'End') nextIndex = availableTabs.length - 1
    if (nextIndex === currentIndex) return
    event.preventDefault()
    const nextTab = availableTabs[nextIndex]
    selectTab(nextTab)
    document.getElementById(`${tabIdPrefix}-${nextTab}-tab`)?.focus()
  }

  return (
    <div className="generate-settings-surface generate-settings-surface--platform">
      <div className="generate-platform-tabs" role="tablist" aria-label={t('generateConnector.platform.tabs.label')}>
        <button
          id={`${tabIdPrefix}-routing-tab`}
          type="button"
          role="tab"
          aria-selected={activeTab === 'routing'}
          aria-controls={`${tabIdPrefix}-routing-panel`}
          tabIndex={activeTab === 'routing' ? 0 : -1}
          className={clsx('generate-platform-tab', activeTab === 'routing' && 'generate-platform-tab--active')}
          onClick={() => selectTab('routing')}
          onKeyDown={(event) => handleTabKeyDown(event, 'routing')}
        >
          <span className="generate-platform-tab-icon" aria-hidden="true"><Route size={15} /></span>
          <span className="generate-platform-tab-copy">
            <strong>{t('generateConnector.platform.tabs.routing.title')}</strong>
            <small>{t('generateConnector.platform.tabs.routing.description')}</small>
          </span>
          <span className="generate-platform-tab-contract">{t('generateConnector.platform.router.contract')}</span>
        </button>
        {policySpec && !useSitePresentation && (
          <button
            id={`${tabIdPrefix}-policy-tab`}
            type="button"
            role="tab"
            aria-selected={activeTab === 'policy'}
            aria-controls={`${tabIdPrefix}-policy-panel`}
            tabIndex={activeTab === 'policy' ? 0 : -1}
            className={clsx('generate-platform-tab', activeTab === 'policy' && 'generate-platform-tab--active')}
            onClick={() => selectTab('policy')}
            onKeyDown={(event) => handleTabKeyDown(event, 'policy')}
          >
            <span className="generate-platform-tab-icon generate-platform-tab-icon--policy" aria-hidden="true"><ShieldCheck size={15} /></span>
            <span className="generate-platform-tab-copy">
              <strong>{t('generateConnector.platform.tabs.policy.title')}</strong>
              <small>{t('generateConnector.platform.tabs.policy.description')}</small>
            </span>
            <span className="generate-platform-tab-contract">{policySpec.envKey}</span>
          </button>
        )}
      </div>

      {policySpec && !useSitePresentation && (
        <section
          id={`${tabIdPrefix}-policy-panel`}
          role="tabpanel"
          aria-labelledby={`${tabIdPrefix}-policy-tab`}
          hidden={activeTab !== 'policy'}
          className="generate-platform-tabpanel generate-platform-tabpanel--policy"
        >
          <div className="generate-policy-workbench">
            <NativePolicyConfigPanel spec={policySpec} connector={connector} />
          </div>
        </section>
      )}

      <section
        id={`${tabIdPrefix}-routing-panel`}
        role="tabpanel"
        aria-labelledby={`${tabIdPrefix}-routing-tab`}
        hidden={activeTab !== 'routing'}
        className="generate-platform-tabpanel generate-platform-tabpanel--routing"
      >
        <GenerateConnectorPanel
          platform
          connector={connector}
          onProcessorActivate={onProcessorActivate}
          processorActivationLabel={processorActivationLabel}
          useSiteContext={useSiteContext}
          key={useSiteContext ? JSON.stringify([useSiteContext.aiInstanceId, useSiteContext.processorId, useSiteContext.nodeId]) : 'global'}
        />
      </section>
    </div>
  )
}

export default GenerateConnectorSettingsSurface

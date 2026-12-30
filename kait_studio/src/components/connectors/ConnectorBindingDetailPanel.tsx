/**
 * ConnectorBindingDetailPanel
 *
 * 바인딩 모드에서 커넥터를 클릭하면 별도 모달 대신 메인 패널이 이 상세 뷰로
 * 전환된다(목록 → 상세 + 뒤로가기). ToolConnectorProfile은 도구 투영을,
 * connector metadata는 설정/연관 Skill disclosure를 제공한다. 실제 Skill 바인딩과
 * AI schema exposure 정책은 processor-owned controller가 각각 처리한다.
 */
import clsx from 'clsx'
import { ArrowLeft, Check, Eye, EyeOff, PlugZap, RotateCcw } from 'lucide-react'
import { lazy, memo, Suspense, useEffect, useRef, useState } from 'react'

import useStore from '../../stores/useStore'
import { getConnectorApiErrorMessage } from './shared/apiError'
import { resolveConnectorPresentation, resolveConnectorToolPresentation } from './shared/connectorLocalization'

import { useTranslation } from '../../locales'
import type { ConnectorProfileUseSiteContext } from '../../stores/uiStore'
import ToolExposureBulkButton from './ToolExposureBulkButton'
import { readConnectorSkillSurface } from './shared/connectorSkillSurface'
import { ConnectorSettingsSurface, hasConnectorSettingsSurface } from './shared/ConnectorSettingsSurface'
import {
  getToolExposureOverride,
  resolveEffectiveToolExposure,
  type ConnectorToolExposureState,
  type ToolExposureBindingDefault,
  type ToolExposureOverride,
  type ToolExposurePolicy,
} from './shared/toolExposurePolicy'
import type {
  ToolCapabilityItem,
  ToolCapabilityTier,
  ToolConnectorProfile,
} from './shared/toolConnectorProjection'

const TIER_ORDER: ToolCapabilityTier[] = ['action', 'core', 'sub']

const ProcessorConnectorSkillsPanel = lazy(() => import('./ProcessorConnectorSkillsPanel'))

interface ConnectorBindingDetailPanelProps {
  profile: ToolConnectorProfile | null
  /** 카탈로그의 커넥터 원본 — 설정 표면 해석에 사용. */
  connector: Record<string, any> | null
  processorId: string | null
  connectorProfileUseSiteContext?: ConnectorProfileUseSiteContext | null
  fallbackName: string
  selectedToolSet: Set<string>
  recommendedToolNames: string[]
  onToggleTool: (toolName: string) => void
  onToggleRecommended: () => void
  onBack: () => void
  toolExposurePolicy?: ToolExposurePolicy
  toolExposureState?: ConnectorToolExposureState
  toolExposureBindingDefault?: ToolExposureBindingDefault
  toolExposureDisabled?: boolean

  toolExposureError?: string | null
  toolExposureStaged?: boolean
  onToggleToolExposure?: () => void
  onSetToolExposureOverride?: (toolName: string, override: ToolExposureOverride) => void
}

function BindingToolCard({
  item,
  selected,
  onToggle,
  connectorKey,
  bindingDefault,
  exposurePolicy,
  exposureDisabled = false,
  onSetExposureOverride,
}: {
  item: ToolCapabilityItem
  selected: boolean
  onToggle: () => void
  connectorKey?: string
  bindingDefault?: ToolExposureBindingDefault
  exposurePolicy?: ToolExposurePolicy
  exposureDisabled?: boolean
  onSetExposureOverride?: (override: ToolExposureOverride) => void
}) {
  const { t } = useTranslation()
  const riskLabel = item.risk === 'critical'
    ? t('connectors.binding.riskCritical')
    : item.risk === 'high'
      ? t('connectors.binding.riskHigh')
      : null
  const canConfigureExposure = Boolean(
    selected
    && connectorKey
    && bindingDefault
    && exposurePolicy
    && onSetExposureOverride,
  )
  const exposureOverride = exposurePolicy
    ? getToolExposureOverride(exposurePolicy, item.toolName)
    : 'inherit'
  const effectiveExposure = connectorKey && bindingDefault && exposurePolicy
    ? resolveEffectiveToolExposure(exposurePolicy, {
      connectorKey,
      toolName: item.toolName,
      bindingDefault,
      isBound: selected,
    })
    : null

  const exposureOptions: Array<{
    value: ToolExposureOverride
    label: string
    title: string
    icon: typeof RotateCcw
  }> = [
    {
      value: 'inherit',
      label: t('connectors.binding.exposureOverrideInherit'),
      title: t('connectors.binding.exposureOverrideInheritTitle'),
      icon: RotateCcw,
    },
    {
      value: 'expanded',
      label: t('connectors.binding.exposureOverrideExpanded'),
      title: t('connectors.binding.exposureExpandAction'),
      icon: Eye,
    },
    {
      value: 'folded',
      label: t('connectors.binding.exposureOverrideFolded'),
      title: t('connectors.binding.exposureFoldAction'),
      icon: EyeOff,
    },
  ]

  return (
    <div
      className={clsx(
        'connector-bind-tool-card',
        selected && 'connector-bind-tool-card--selected',
      )}
    >
      <button
        type="button"
        role="checkbox"
        aria-checked={selected}
        onClick={onToggle}
        className="connector-bind-tool-card-binding"
        title={item.toolName}
      >
        <span className="connector-bind-tool-card-check" aria-hidden="true">
          <Check size={11} strokeWidth={3} />
        </span>
        <span className="connector-bind-tool-card-label">{item.label}</span>
        <span className="connector-bind-tool-card-desc">{item.description}</span>
        <span className="connector-bind-tool-card-meta">
          <span className="connector-bind-tool-card-name">{item.toolName}</span>
          {riskLabel ? (
            <span className={clsx('connector-bind-tool-card-risk', `connector-bind-tool-card-risk--${item.risk}`)}>
              {riskLabel}
            </span>
          ) : null}
        </span>
      </button>

      {canConfigureExposure ? (
        <div
          className="connector-bind-tool-exposure"
          role="group"
          aria-label={t('connectors.binding.exposureOverrideGroup', { label: item.label })}
        >
          <span className={clsx(
            'connector-bind-tool-exposure-effective',
            effectiveExposure && `connector-bind-tool-exposure-effective--${effectiveExposure}`,
          )}>
            {effectiveExposure === 'expanded'
              ? t('connectors.binding.exposureEffectiveExpanded')
              : t('connectors.binding.exposureEffectiveFolded')}
          </span>
          <span className="connector-bind-tool-exposure-options">
            {exposureOptions.map((option) => {
              const OptionIcon = option.icon
              return (
                <button
                  key={option.value}
                  type="button"
                  className={clsx(
                    'connector-bind-tool-exposure-btn',
                    exposureOverride === option.value && 'connector-bind-tool-exposure-btn--active',
                  )}
                  aria-pressed={exposureOverride === option.value}
                  title={option.title}
                  disabled={exposureDisabled}
                  onClick={() => onSetExposureOverride?.(option.value)}
                >
                  <OptionIcon size={11} aria-hidden="true" />
                  <span>{option.label}</span>
                </button>
              )
            })}
          </span>
        </div>
      ) : null}
    </div>
  )
}

function ConnectorBindingDetailPanel({
  profile,
  connector,
  processorId,
  connectorProfileUseSiteContext,
  fallbackName,
  selectedToolSet,
  recommendedToolNames,
  onToggleTool,
  onToggleRecommended,
  onBack,
  toolExposurePolicy,
  toolExposureState,
  toolExposureBindingDefault,
  toolExposureDisabled = false,

  toolExposureError,
  toolExposureStaged = false,
  onToggleToolExposure,
  onSetToolExposureOverride,
}: ConnectorBindingDetailPanelProps) {
  const { t } = useTranslation()
  // 바인딩이 주 임무이므로 도구 뷰가 기본. 설정/Skill은 실제 표면이 있을 때만 세그먼트로.
  const [activeView, setActiveView] = useState<'tools' | 'skills' | 'settings'>('tools')
  const hasSettings = hasConnectorSettingsSurface(connector)
  const skillSurface = readConnectorSkillSurface(connector?.metadata)
  const hasSkills = Boolean(processorId)
    && skillSurface.state === 'valid'
    && Boolean(skillSurface.surface?.associations.length)
  const showSkillsView = hasSkills && activeView === 'skills'
  const showSettingsView = hasSettings && activeView === 'settings'
  const showToolsView = !showSkillsView && !showSettingsView
  const validUseSiteContext = Boolean(
    processorId
    && connectorProfileUseSiteContext?.aiInstanceId.trim()
    && connectorProfileUseSiteContext.processorId.trim() === processorId.trim(),
  )
  const connectorKey = String(profile?.connector?.id || connector?.id || '').trim()
  const presentation = resolveConnectorPresentation(connector || profile?.connector || {}, t)
  const canConfigureExposure = Boolean(
    processorId
    && connectorKey
    && toolExposurePolicy
    && toolExposureState
    && toolExposureBindingDefault
    && profile?.tools.some((tool) => selectedToolSet.has(tool.name))
    && onToggleToolExposure
    && onSetToolExposureOverride,
  )

  const tierLabels: Record<ToolCapabilityTier, string> = {
    action: t('connectors.binding.tierAction'),
    core: t('connectors.binding.tierCore'),
    sub: t('connectors.binding.tierSub'),
  }
  // Registration is account-scoped, but feedback belongs only to this exact view.
  // A completed request must never update a successor connector/processor view.
  const requestScope = useRef<object | null>(null)
  const requestBusy = useRef(false)
  const [registrationBusy, setRegistrationBusy] = useState(false)
  const [registrationError, setRegistrationError] = useState<string | null>(null)
  const [registrationCommitted, setRegistrationCommitted] = useState(false)
  const [registrationChecked, setRegistrationChecked] = useState(false)
  const globalToolsBusy = useStore((state) => state.mcpToolsLoading[connectorKey])
  const isMcp = String(connector?.connector_type || connector?.type || '').toLowerCase() === 'mcp'
  const requiresApproval = connector?.local_execution?.approval_required === true
  const canRegister = Boolean(connectorKey && isMcp && !requiresApproval)

  useEffect(() => {
    const scope = {}
    requestScope.current = scope
    requestBusy.current = false
    setRegistrationBusy(false)
    setRegistrationError(null)
    setRegistrationCommitted(false)
    setRegistrationChecked(false)
    return () => { if (requestScope.current === scope) requestScope.current = null }
  }, [connectorKey, processorId])

  const handleRegisterTools = async () => {
    if (!canRegister || requestBusy.current || globalToolsBusy) return
    const scope = requestScope.current
    const isCurrent = () => scope !== null && requestScope.current === scope
    requestBusy.current = true
    setRegistrationBusy(true)
    setRegistrationError(null)
    let committed = registrationCommitted
    try {
      if (!committed) {
        await useStore.getState().registerMCPTools(connectorKey)
        committed = true
        if (isCurrent()) setRegistrationCommitted(true)
      }
      // The store invalidates connector/shared discovery caches. Await canonical
      // shared tools as well: a successful mutation is not proof of UI refresh.
      await Promise.all([
        useStore.getState().loadAllTools(true),
        useStore.getState().loadConnectors({ force: true }),
      ])
      if (isCurrent()) setRegistrationChecked(true)
    } catch (error) {
      if (isCurrent()) setRegistrationError(t(
        committed ? 'connectors.binding.registrationRefreshFailed' : 'connectors.binding.registrationFailed',
        { error: getConnectorApiErrorMessage(error, t('connectors.feedback.registrationFallback')) },
      ))
    } finally {
      if (isCurrent()) {
        requestBusy.current = false
        setRegistrationBusy(false)
      }
    }
  }

  const totalCount = profile?.tools.length || 0
  const selectedCount = profile
    ? profile.tools.reduce((count, tool) => count + (selectedToolSet.has(tool.name) ? 1 : 0), 0)
    : 0
  const allRecommendedSelected = recommendedToolNames.length > 0
    && recommendedToolNames.every((name) => selectedToolSet.has(name))

  return (
    <div className="connector-bind-detail">
      <div className="connector-bind-detail-header">
        <button
          type="button"
          className="connector-bind-detail-back"
          onClick={onBack}
          aria-label={t('connectors.binding.back')}
          title={t('connectors.binding.back')}
        >
          <ArrowLeft size={16} />
        </button>
        {profile?.iconUrl ? (
          <img src={profile.iconUrl} alt="" className="connector-bind-detail-icon" draggable={false} />
        ) : (
          <span className="connector-bind-detail-icon connector-bind-detail-icon--fallback" aria-hidden="true">
            <PlugZap size={15} />
          </span>
        )}
        <div className="connector-bind-detail-heading">
          <h3 className="connector-bind-detail-name">{presentation.displayName || profile?.displayName || fallbackName}</h3>
          {profile?.subtitle ? (
            <p className="connector-bind-detail-subtitle">{profile.subtitle}</p>
          ) : null}
        </div>
        <div className="connector-bind-detail-header-actions">
          {(hasSkills || hasSettings) && (
            <div className="connector-bind-detail-view-switch" role="tablist" aria-label={t('connectors.binding.boundTitle')}>
              <button
                type="button"
                role="tab"
                aria-selected={showToolsView}
                className={clsx('connector-bind-detail-view-tab', showToolsView && 'connector-bind-detail-view-tab--active')}
                onClick={() => setActiveView('tools')}
              >
                {t('connectors.binding.viewTools')}
              </button>
              {hasSkills && (
                <button
                  type="button"
                  role="tab"
                  aria-selected={showSkillsView}
                  className={clsx('connector-bind-detail-view-tab', showSkillsView && 'connector-bind-detail-view-tab--active')}
                  onClick={() => setActiveView('skills')}
                >
                  {t('connectors.binding.viewSkills')}
                </button>
              )}
              {hasSettings && (
                <button
                  type="button"
                  role="tab"
                  aria-selected={showSettingsView}
                  className={clsx('connector-bind-detail-view-tab', showSettingsView && 'connector-bind-detail-view-tab--active')}
                  onClick={() => setActiveView('settings')}
                >
                  {t('connectors.binding.viewSettings')}
                </button>
              )}
            </div>
          )}
          {showToolsView && (
            <span className="connector-bind-detail-count">
              {t('connectors.binding.selectedOf', { selected: selectedCount, total: totalCount })}
            </span>
          )}
          {showToolsView && canConfigureExposure && (
            <ToolExposureBulkButton
              state={toolExposureState as ConnectorToolExposureState}
              disabled={toolExposureDisabled}
              onClick={onToggleToolExposure as () => void}
            />
          )}
          {showToolsView && recommendedToolNames.length > 0 && (
            <button
              type="button"
              className={clsx(
                'connector-bind-detail-recommended-btn',
                allRecommendedSelected && 'connector-bind-detail-recommended-btn--active'
              )}
              onClick={onToggleRecommended}
            >
              {allRecommendedSelected
                ? t('connectors.binding.recommendedClear')
                : t('connectors.binding.recommendedAll')}
            </button>
          )}
        </div>
      </div>

      {showSettingsView ? (
        /* 설정 표면 CSS 스코프(.connector-details-modal--settings)를 빌려
           기존 설정 스타일링을 그대로 재사용한다 — 크기만 인패널로 오버라이드. */
        <div className="connector-bind-detail-settings connector-details-modal--settings scrollbar-thin">
          <ConnectorSettingsSurface
            resolvedConnector={connector}
            mode={validUseSiteContext
              ? { kind: 'use_site', context: connectorProfileUseSiteContext as ConnectorProfileUseSiteContext }
              : {
                kind: 'unavailable',
                reason: 'This Connector Settings view needs the exact AI ID and matching Processor ID captured from the graph node. It will not infer authority or save global settings.',
              }}
          />
        </div>
      ) : showSkillsView && processorId ? (
        <Suspense fallback={<div className="connector-bind-skills-loading">{t('connectors.binding.skillsLoading')}</div>}>
          <ProcessorConnectorSkillsPanel
            processorId={processorId}
            metadata={connector?.metadata}
          />
        </Suspense>
      ) : (
        <>
          {presentation.description || profile?.description ? (
            <p className="connector-bind-detail-description">{presentation.description || profile?.description}</p>
          ) : null}
          {canConfigureExposure ? (
            <p className="connector-bind-detail-exposure-note">
              {t(toolExposureStaged ? 'connectors.binding.exposureDraftNote' : 'connectors.binding.exposureImmediateNote')}
            </p>
          ) : null}

          {toolExposureError ? (
            <p className="connector-bind-detail-exposure-error" role="alert">
              {t('connectors.binding.exposureError', { error: toolExposureError })}
            </p>
          ) : null}

          {!profile || totalCount === 0 ? (
            <div className="connector-bound-empty">
              <p className="connector-bound-empty-title">{t('connectors.binding.noTools')}</p>
              {isMcp ? (
                <>
                  <p className="connector-bound-empty-hint">
                    {t(requiresApproval
                      ? 'connectors.binding.registrationApprovalRequired'
                      : registrationChecked
                        ? 'connectors.binding.registrationEmpty'
                        : 'connectors.binding.registrationHint')}
                  </p>
                  {registrationError ? <p role="alert">{registrationError}</p> : null}
                  {canRegister ? (
                    <button
                      type="button"
                      className="btn-secondary mt-3"
                      disabled={registrationBusy || Boolean(globalToolsBusy)}
                      aria-busy={registrationBusy || Boolean(globalToolsBusy)}
                      onClick={() => { void handleRegisterTools() }}
                    >
                      {t(registrationBusy || globalToolsBusy
                        ? 'connectors.binding.registrationBusy'
                        : registrationCommitted
                          ? 'connectors.binding.registrationRefresh'
                          : registrationError
                            ? 'connectors.binding.registrationRetry'
                            : 'connectors.binding.registrationAction')}
                    </button>
                  ) : null}
                </>
              ) : null}
            </div>
          ) : (
            <div className="connector-bind-detail-sections scrollbar-thin">
              {TIER_ORDER.map((tier) => {
                const items = profile.capabilityGroups[tier]
                if (!items || items.length === 0) return null
                return (
                  <section key={tier} className="connector-bind-detail-section">
                    <div className="connector-bind-detail-section-header">
                      <span className={clsx('connector-bind-detail-section-title', `connector-bind-detail-section-title--${tier}`)}>
                        {tierLabels[tier]}
                      </span>
                      <span className="connector-bind-detail-section-count">{items.length}</span>
                    </div>
                    <div className="connector-bind-detail-grid">
                      {items.map((item) => (
                        <BindingToolCard
                          key={item.id}
                          item={{ ...item, ...resolveConnectorToolPresentation(connectorKey, item, t) }}
                          selected={selectedToolSet.has(item.toolName)}
                          onToggle={() => onToggleTool(item.toolName)}
                          connectorKey={canConfigureExposure ? connectorKey : undefined}
                          bindingDefault={canConfigureExposure ? toolExposureBindingDefault : undefined}
                          exposurePolicy={canConfigureExposure ? toolExposurePolicy : undefined}
                          exposureDisabled={toolExposureDisabled}
                          onSetExposureOverride={canConfigureExposure
                            ? (override) => onSetToolExposureOverride?.(item.toolName, override)
                            : undefined}
                        />
                      ))}
                    </div>
                  </section>
                )
              })}
            </div>
          )}
        </>
      )}
    </div>
  )
}

export default memo(ConnectorBindingDetailPanel)

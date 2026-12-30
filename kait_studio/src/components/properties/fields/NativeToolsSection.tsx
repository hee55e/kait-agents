/**
 * NativeToolsSection - Provider Native Tools Select UI
 *
 * LLM 프로바이더가 제공하는 네이티브 도구(예: Google Grounding)를 토글합니다.
 * ProcessorEditor와 LLMConfigSection에서 재사용됩니다.
 */

import { type ChangeEvent } from 'react'
import PropertySection from '../PropertySection'
import { useTranslation } from '../../../locales'
import { resolveModelCompatWarning } from '../../../utils/modelCompatWarnings'

/** Native tool type from provider schema */
interface NativeTool {
  type?: string
  name?: string
  display_name?: string
  description?: string
  applies_to_models?: string[]
  applies_to_capabilities?: string[]
  compatibility?: {
    status?: 'verified' | 'unverified' | 'unsupported' | 'unspecified' | string
    warning?: string | null
    warning_i18n_key?: string | null
  }
}

interface SupportedModel {
  id: string
  supports?: string[]
}

interface ModelVerification {
  selected_model?: string | null
  matched_model_id?: string | null
  status?: 'verified' | 'unverified' | 'unsupported' | 'unspecified' | string
  verified?: boolean
  warning?: string | null
  warning_i18n_key?: string | null
}

/** Tool categories metadata */
interface ToolCategories {
  native_tools?: {
    display_name?: string
    icon?: string
    description?: string
    exclusive?: boolean
    priority?: number
  }
  [key: string]: unknown
}

/** Component props */
interface NativeToolsSectionProps {
  /** 섹션 확장 상태 */
  expanded: boolean
  /** 섹션 토글 핸들러 */
  onToggle: () => void
  /** Provider native tools 목록 */
  nativeTools: NativeTool[]
  /** Tool categories 메타데이터 */
  toolCategories?: ToolCategories
  /** Provider 표시 이름 */
  providerDisplayName?: string
  /** 현재 선택 모델 */
  selectedModel?: string
  /** Provider 지원 모델 목록 */
  supportedModels?: SupportedModel[]
  /** 모델 검증 결과 */
  modelVerification?: ModelVerification | null
  /** 현재 Settings값 조회 함수 */
  getValue: (configKey: string) => boolean
  /** Settings값 변경 핸들러 */
  onChange: (configKey: string, value: boolean) => void
}

/**
 * Native tool의 config key Create
 */
function getConfigKey(tool: NativeTool): string {
  const toolType = tool.type || tool.name || ''
  // grounding은 레거시 호환성을 위해 use_google_search 사용
  return toolType === 'grounding' ? 'use_google_search' : `use_${toolType}`
}

/**
 * NativeToolsSection Component
 */
function NativeToolsSection({
  expanded,
  onToggle,
  nativeTools,
  toolCategories,
  providerDisplayName,
  selectedModel,
  supportedModels,
  modelVerification,
  getValue,
  onChange,
}: NativeToolsSectionProps) {
  const { t } = useTranslation()
  // 비어있으면 렌더링 안함
  if (!nativeTools || nativeTools.length === 0) {
    return null
  }

  // Enable된 네이티브 도구가 있는지 Confirm
  const hasAnyNativeToolEnabled = nativeTools.some((tool) => {
    const configKey = getConfigKey(tool)
    return getValue(configKey)
  })

  // exclusive 모드 여부 (Google 등)
  const isExclusive = toolCategories?.native_tools?.exclusive ?? false
  const selectedModelKnown = Boolean(selectedModel && supportedModels?.some((m) => m.id === selectedModel))
  const modelStatus = modelVerification?.status || (selectedModel && !selectedModelKnown ? 'unverified' : 'unspecified')
  const modelWarning = resolveModelCompatWarning(
    t,
    modelVerification?.warning,
    modelVerification?.warning_i18n_key
  )
  const showUnverifiedModelWarning = modelStatus === 'unverified'

  return (
    <PropertySection
      title={t('modelCompat.nativeToolsTitle')}
      expanded={expanded}
      onToggle={onToggle}
    >
      {/* 설명 */}
      <div className="text-xs text-ide-muted mb-3">
        {t('modelCompat.nativeDescription', { provider: providerDisplayName || t('modelCompat.thisProvider') })}
      </div>

      {showUnverifiedModelWarning && (
        <div className="kait-status-callout kait-status-callout--warning mb-3 p-2 text-xs">
          <div className="font-medium">{t('modelCompat.unverifiedCustomModelTitle')}</div>
          <div>{modelWarning || t('modelCompat.unverifiedCustomModelBody')}</div>
        </div>
      )}

      {/* Exclusive 모드 경고 */}
      {isExclusive && (
        <div
          className={`kait-status-callout mb-3 p-2 text-xs ${
            hasAnyNativeToolEnabled
              ? 'kait-status-callout--warning'
              : 'kait-status-callout--muted'
          }`}
        >
          <div className="flex items-start gap-2">
            <span className="kait-status-text--warning">⚠️</span>
            <div>
              <span className="font-medium">{t('modelCompat.exclusiveModeNotePrefix')}</span>{' '}
              {t('modelCompat.exclusiveModeNoteBody', { provider: providerDisplayName || t('modelCompat.thisProvider') })}
            </div>
          </div>
        </div>
      )}

      {/* 네이티브 도구 목록 */}
      <div className="space-y-2">
        {nativeTools.map((tool) => {
          const toolType = tool.type || tool.name || ''
          const configKey = getConfigKey(tool)
          const isEnabled = getValue(configKey)
          const compatibilityStatus = tool.compatibility?.status || (showUnverifiedModelWarning ? 'unverified' : 'unspecified')
          const compatibilityWarning = resolveModelCompatWarning(
            t,
            tool.compatibility?.warning,
            tool.compatibility?.warning_i18n_key
          )
          const isUnsupported = compatibilityStatus === 'unsupported'
          const badgeClass =
            compatibilityStatus === 'verified'
              ? 'kait-status-badge kait-status-badge--success'
              : compatibilityStatus === 'unverified'
                ? 'kait-status-badge kait-status-badge--warning'
                : compatibilityStatus === 'unsupported'
                  ? 'kait-status-badge kait-status-badge--muted'
                  : 'kait-status-badge kait-status-badge--muted'
          const badgeLabel =
            compatibilityStatus === 'verified'
              ? t('modelCompat.status.verified').toUpperCase()
              : compatibilityStatus === 'unverified'
                ? t('modelCompat.status.unverified').toUpperCase()
                : compatibilityStatus === 'unsupported'
                  ? t('modelCompat.status.unsupported').toUpperCase()
                  : t('modelCompat.status.unknown').toUpperCase()

          return (
            <label
              key={toolType}
              className={`flex items-start gap-3 p-2 rounded ${isUnsupported ? 'opacity-60 cursor-not-allowed' : 'hover:bg-ide-border/30 cursor-pointer'}`}
            >
              <input
                type="checkbox"
                checked={isEnabled}
                onChange={(e: ChangeEvent<HTMLInputElement>) =>
                  onChange(configKey, e.target.checked)
                }
                disabled={isUnsupported}
                className="mt-1 rounded border-ide-border accent-ide-accent"
              />
              <div className="flex-1 min-w-0">
                <div className="flex items-center gap-2">
                  <span className="text-sm font-medium text-ide-text">
                    {tool.display_name || toolType}
                  </span>
                  <span className="kait-status-badge kait-status-badge--info">
                    {t('modelCompat.badgeNative')}
                  </span>
                  <span className={badgeClass}>
                    {badgeLabel}
                  </span>
                </div>
                {tool.description && (
                  <div className="text-xs text-ide-muted mt-0.5">
                    {tool.description}
                  </div>
                )}
                {compatibilityStatus === 'unverified' && (
                  <div className="text-2xs kait-status-text--warning mt-1">
                    {compatibilityWarning || t('modelCompat.nativeToolUnverifiedFallback')}
                  </div>
                )}
                {compatibilityStatus === 'unsupported' && (
                  <div className="text-2xs text-ide-muted mt-1">
                    {compatibilityWarning || t('modelCompat.nativeToolUnsupportedFallback')}
                  </div>
                )}
              </div>
            </label>
          )
        })}
      </div>
    </PropertySection>
  )
}

export default NativeToolsSection

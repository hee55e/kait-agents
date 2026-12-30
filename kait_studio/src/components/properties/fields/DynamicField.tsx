import { useState, useRef, useEffect, type ChangeEvent } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import PropertyField from '../PropertyField'
import { useTranslation } from '../../../locales'
import { resolveModelCompatWarning } from '../../../utils/modelCompatWarnings'
import {
  hasConfiguredProviderOptionValue,
  matchesProviderConfigCondition,
  reasoningSelection,
  updateReasoningSelection,
  resolveProviderNestedConfigEffectiveValue,
} from '../../common/providerConfigOptionStorage'

/** Select option type */
interface SelectOption {
  value: string
  label: string
}

/** Nested option for nested_config */
interface NestedOption {
  key: string
  type: 'select' | 'range' | 'number' | 'text' | 'boolean' | 'nested_config' | 'password'
  label: string
  helper?: string
  default?: unknown
  min?: number
  max?: number
  step?: number
  placeholder?: string
  options?: Array<SelectOption | string>
  applies_to_models?: string[]
  applies_to_capabilities?: string[]
  applies_to_auth_modes?: string[]
  expanded_by_default?: boolean
  activation_requirement?: {
    when?: { field: string; value: unknown }
    any_of: string[]
    message: string
  }
  nested_options?: NestedOption[]
  visible_when?: {
    field: string
    value?: unknown
    values?: unknown[]
  }
  compatibility?: {
    status?: 'verified' | 'unverified' | 'unsupported' | 'unspecified' | string
    warning?: string | null
    warning_i18n_key?: string | null
  }
}

/** Provider schema option */
type SchemaOption = NestedOption

/** Supported model type */
interface SupportedModel {
  id: string
  display_name?: string
  supports?: string[]
}

/** Component props */
interface DynamicFieldProps {
  option: SchemaOption
  value: unknown
  onChange: (value: unknown) => void
  selectedModel?: string
  supportedModels?: SupportedModel[]
  selectedAuthMode?: string
  modelVerificationStatus?: 'verified' | 'unverified' | 'unsupported' | 'unspecified' | string
}

/** Nested field props */
interface NestedFieldProps {
  option: SchemaOption
  value: Record<string, unknown> | undefined
  onChange: (value: Record<string, unknown>) => void
  selectedModel?: string
  supportedModels?: SupportedModel[]
  selectedAuthMode?: string
  modelVerificationStatus?: 'verified' | 'unverified' | 'unsupported' | 'unspecified' | string
}

/**
 * DynamicField - Provider Schema 기반 동적 필드 렌더링
 */
function DynamicField({
  option,
  value,
  onChange,
  selectedModel,
  supportedModels,
  selectedAuthMode,
  modelVerificationStatus,
}: DynamicFieldProps) {
  const { t } = useTranslation()
  const selectedModelKnown = Boolean(selectedModel && supportedModels?.some((m) => m.id === selectedModel))
  const isUnverifiedModel =
    modelVerificationStatus === 'unverified' ||
    (Boolean(selectedModel) && !selectedModelKnown)
  const hasModelConstraint = Boolean(option.applies_to_models || option.applies_to_capabilities)
  const optionCompatibilityStatus = option.compatibility?.status
  const compatibilityStatus = optionCompatibilityStatus || (isUnverifiedModel ? 'unverified' : undefined)
  const compatibilityWarning = resolveModelCompatWarning(
    t,
    option.compatibility?.warning,
    option.compatibility?.warning_i18n_key
  )
  const compatibilityHelper =
    hasModelConstraint && compatibilityStatus === 'verified'
      ? t('modelCompat.manifestVerifiedModel')
      : hasModelConstraint && compatibilityStatus === 'unverified'
        ? compatibilityWarning || t('modelCompat.optionUnverifiedFallback')
        : ''
  const effectiveHelper = [option.helper, compatibilityHelper].filter(Boolean).join(' ')

  // applies_to_models 체크
  if (option.applies_to_models) {
    if (!selectedModel) {
      return null
    }
    if (!isUnverifiedModel && !option.applies_to_models.includes(selectedModel)) {
      return null
    }
  }

  // applies_to_capabilities 체크
  if (option.applies_to_capabilities) {
    if (!isUnverifiedModel) {
      const model = supportedModels?.find((m) => m.id === selectedModel)
      const hasCapability = option.applies_to_capabilities.some(
        (cap) => model?.supports?.includes(cap)
      )
      if (!hasCapability) return null
    }
  }

  // applies_to_auth_modes 체크
  if (option.applies_to_auth_modes && selectedAuthMode) {
    if (!option.applies_to_auth_modes.includes(selectedAuthMode)) {
      return null
    }
  }

  const { type, label } = option

  switch (type) {
    case 'select':
      return (
        <PropertyField label={label} helper={effectiveHelper || undefined}>
          <select
            value={(value as string) ?? (option.default as string) ?? ''}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange(e.target.value)}
            className="w-full bg-ide-panel border border-ide-border rounded px-2 py-1.5 text-sm text-ide-text focus:outline-none focus:border-ide-accent"
          >
            {(option.options || []).map((opt) => {
              const optValue = typeof opt === 'object' ? opt.value : opt
              const optLabel = typeof opt === 'object' ? opt.label : opt
              return (
                <option key={optValue} value={optValue}>
                  {optLabel}
                </option>
              )
            })}
          </select>
        </PropertyField>
      )

    case 'range':
      return (
        <PropertyField
          label={`${label}: ${(value as number) ?? (option.default as number) ?? 0}`}
          helper={effectiveHelper || undefined}
        >
          <input
            type="range"
            min={option.min ?? 0}
            max={option.max ?? 1}
            step={option.step ?? 0.1}
            value={(value as number) ?? (option.default as number) ?? 0}
            onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(parseFloat(e.target.value))}
            className="w-full accent-ide-accent"
          />
        </PropertyField>
      )

    case 'number':
      return (
        <PropertyField label={label} helper={effectiveHelper || undefined}>
          <input
            type="number"
            min={option.min}
            max={option.max}
            step={option.step ?? 1}
            value={(value as number) ?? (option.default as number) ?? ''}
            placeholder={option.placeholder}
            onChange={(e: ChangeEvent<HTMLInputElement>) => {
              const val = e.target.value
              onChange(val === '' ? undefined : parseFloat(val))
            }}
            className="w-full bg-ide-panel border border-ide-border rounded px-2 py-1.5 text-sm text-ide-text focus:outline-none focus:border-ide-accent"
          />
        </PropertyField>
      )

    case 'text':
    case 'password':
      return (
        <PropertyField label={label} helper={effectiveHelper || undefined}>
          <input
            type={type}
            value={(value as string) ?? ''}
            placeholder={option.placeholder}
            onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(e.target.value)}
            className="w-full bg-ide-panel border border-ide-border rounded px-2 py-1.5 text-sm text-ide-text focus:outline-none focus:border-ide-accent"
          />
        </PropertyField>
      )

    case 'boolean':
      return (
        <label className="flex items-center gap-2 cursor-pointer py-1">
          <input
            type="checkbox"
            checked={(value as boolean) ?? (option.default as boolean) ?? false}
            onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(e.target.checked)}
            className="rounded border-ide-border accent-ide-accent"
          />
          <span className="text-xs text-ide-text">{label}</span>
        </label>
      )

    case 'nested_config':
      return (
        <NestedField
          option={option}
          value={value as Record<string, unknown> | undefined}
          onChange={onChange as (value: Record<string, unknown>) => void}
          selectedModel={selectedModel}
          supportedModels={supportedModels}
          selectedAuthMode={selectedAuthMode}
          modelVerificationStatus={modelVerificationStatus}
        />
      )

    default:
      return null
  }
}

/**
 * NestedField - 중첩 필드 (예: reasoning)
 */
function NestedField({
  option,
  value,
  onChange,
  selectedModel,
  supportedModels,
  selectedAuthMode,
  modelVerificationStatus,
}: NestedFieldProps) {
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState(option.expanded_by_default ?? false)
  // props에서 직접 계산하면 빠른 연속 변경 시 이전 값 손실 가능
  // ref를 사용하여 최신 값 유지
  const rawValue = value || {}
  const latestValueRef = useRef<Record<string, unknown>>(rawValue)
  useEffect(() => {
    latestValueRef.current = value || {}
  }, [value])

  const isReasoning = option.key === 'reasoning'
  const supportsPersistent = Boolean(option.nested_options?.find((opt) => opt.key === 'effort')?.options
    ?.some((item) => (typeof item === 'string' ? item : item.value) === 'persistent'))
  const currentValue = resolveProviderNestedConfigEffectiveValue(
    isReasoning ? reasoningSelection(rawValue, supportsPersistent) : rawValue, option.nested_options,
  )
  const activationRequirement = option.activation_requirement
  const activationRequirementApplies = matchesProviderConfigCondition(
    currentValue,
    activationRequirement?.when,
  )
  const activationRequirementSatisfied = !activationRequirement || activationRequirement.any_of.some(
    (key) => hasConfiguredProviderOptionValue(currentValue[key]),
  )

  const selectedModelKnown = Boolean(selectedModel && supportedModels?.some((m) => m.id === selectedModel))
  const isUnverifiedModel =
    modelVerificationStatus === 'unverified' ||
    (Boolean(selectedModel) && !selectedModelKnown)
  const hasModelConstraint = Boolean(option.applies_to_models || option.applies_to_capabilities)
  const compatibilityStatus = option.compatibility?.status || (isUnverifiedModel ? 'unverified' : undefined)
  const compatibilityWarning = resolveModelCompatWarning(
    t,
    option.compatibility?.warning,
    option.compatibility?.warning_i18n_key
  )

  if (option.applies_to_models) {
    if (!selectedModel) {
      return null
    }
    if (!isUnverifiedModel && !option.applies_to_models.includes(selectedModel)) {
      return null
    }
  }

  if (option.applies_to_auth_modes && selectedAuthMode) {
    if (!option.applies_to_auth_modes.includes(selectedAuthMode)) {
      return null
    }
  }

  const handleNestedChange = (key: string, val: unknown) => {
    // ref에서 최신 값을 가져와서 업데이트
    const latest = latestValueRef.current
    const updated = isReasoning && (supportsPersistent || latest.effort === 'persistent')
      ? updateReasoningSelection(latest, key, val, supportsPersistent)
      : { ...latest, [key]: val }
    latestValueRef.current = updated  // 즉시 ref 업데이트
    onChange(updated)
  }

  return (
    <div className="border border-ide-border rounded overflow-hidden">
      <button
        onClick={() => setExpanded(!expanded)}
        className="w-full flex items-center gap-2 px-2 py-1.5 bg-ide-panel text-left"
      >
        {expanded ? <ChevronDown size={10} /> : <ChevronRight size={10} />}
        <span className="text-xs font-medium text-ide-text">{option.label}</span>
      </button>
      {expanded && (
        <div className="p-2 space-y-2 bg-ide-sidebar">
          {(option.nested_options || [])
            .filter((nestedOpt) => {
              if (isReasoning && currentValue.effort === 'persistent' && ['mode', 'context', 'summary'].includes(nestedOpt.key)) return false
              const condition = nestedOpt.visible_when
              if (!condition) {
                return true
              }
              return matchesProviderConfigCondition(currentValue, condition)
            })
            .map((nestedOpt) => (
            <DynamicField
              key={nestedOpt.key}
              option={nestedOpt}
              value={currentValue[nestedOpt.key]}
              onChange={(val) => handleNestedChange(nestedOpt.key, val)}
              selectedModel={selectedModel}
              supportedModels={supportedModels}
              selectedAuthMode={selectedAuthMode}
              modelVerificationStatus={modelVerificationStatus}
            />
          ))}
          {activationRequirement && activationRequirementApplies && !activationRequirementSatisfied && (
            <div className="rounded border border-amber-500/30 bg-amber-500/10 px-2 py-1.5 text-2xs text-amber-300">
              {activationRequirement.message}
            </div>
          )}
          {hasModelConstraint && compatibilityStatus === 'unverified' && (
            <div className="text-2xs text-amber-300">
              {compatibilityWarning || t('modelCompat.optionUnverifiedNestedFallback')}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

export default DynamicField

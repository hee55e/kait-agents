import { useCallback, useEffect, useMemo, useState } from 'react'
import { Loader2 } from 'lucide-react'
import PropertyField from '../PropertyField'
import { apiClient } from '../../../api/client'

/**
 * Compaction summary model binding editor.
 *
 * The compaction interpreter reads `compaction_summary_llm` from the processor
 * config and requires three things to actually use it: a provider, a model, and
 * a declared input capacity. Missing any of them makes the summary call fall
 * back to the main model without a visible error, so this control keeps the
 * binding self-contained and states the fallback condition in place.
 *
 * Capacity comes from the provider manifest (`max_input_tokens`), which is the
 * same declaration the summary capacity gate reads. A model the manifest does
 * not describe has no capacity to inherit, so the value is asked for explicitly
 * instead of guessing a window.
 */

interface ProviderOption {
  provider: string
  display_name: string
}

interface SupportedModel {
  id: string
  display_name?: string
  max_input_tokens?: number | null
  context_window?: number | null
}

export interface CompactionSummaryBinding {
  provider?: string
  model?: string
  max_input_tokens?: number
}

interface CompactionSummaryModelFieldProps {
  value: CompactionSummaryBinding | undefined
  onChange: (next: CompactionSummaryBinding) => void
  providers: ProviderOption[]
  /** Provider/model of the main processor, offered as a starting point only. */
  mainProvider?: string
  mainModel?: string
}

function resolveManifestCapacity(model: SupportedModel | undefined): number | undefined {
  if (!model) return undefined
  const declared = model.max_input_tokens ?? model.context_window
  return typeof declared === 'number' && Number.isFinite(declared) && declared > 0
    ? Math.trunc(declared)
    : undefined
}

function formatTokens(value: number): string {
  return value.toLocaleString('en-US')
}

export default function CompactionSummaryModelField({
  value,
  onChange,
  providers,
  mainProvider,
  mainModel,
}: CompactionSummaryModelFieldProps) {
  const binding = value || {}
  const selectedProvider = typeof binding.provider === 'string' ? binding.provider : ''
  const selectedModel = typeof binding.model === 'string' ? binding.model : ''

  const [supportedModels, setSupportedModels] = useState<SupportedModel[]>([])
  const [loadingModels, setLoadingModels] = useState(false)
  const [modelsUnavailable, setModelsUnavailable] = useState(false)

  useEffect(() => {
    let cancelled = false
    if (!selectedProvider) {
      setSupportedModels([])
      setModelsUnavailable(false)
      return
    }
    setLoadingModels(true)
    setModelsUnavailable(false)
    apiClient
      .getProviderSchema(selectedProvider)
      .then((schema) => {
        if (cancelled) return
        const models = (schema?.supported_models || []) as SupportedModel[]
        setSupportedModels(models)
      })
      .catch(() => {
        if (cancelled) return
        setSupportedModels([])
        setModelsUnavailable(true)
      })
      .finally(() => {
        if (!cancelled) setLoadingModels(false)
      })
    return () => {
      cancelled = true
    }
  }, [selectedProvider])

  const selectedModelInfo = useMemo(
    () => supportedModels.find((model) => model.id === selectedModel),
    [supportedModels, selectedModel],
  )

  const manifestCapacity = resolveManifestCapacity(selectedModelInfo)
  const declaredCapacity =
    typeof binding.max_input_tokens === 'number' && binding.max_input_tokens > 0
      ? binding.max_input_tokens
      : undefined

  const applyChange = useCallback(
    (patch: CompactionSummaryBinding) => {
      const next: CompactionSummaryBinding = { ...binding, ...patch }
      if (!next.provider) delete next.provider
      if (!next.model) delete next.model
      if (!next.max_input_tokens) delete next.max_input_tokens
      onChange(next)
    },
    [binding, onChange],
  )

  const handleProviderChange = useCallback(
    (provider: string) => {
      // A model id only means something inside its own provider, and the
      // capacity belongs to the model, so both are dropped on a switch.
      onChange(provider ? { provider } : {})
    },
    [onChange],
  )

  const handleModelChange = useCallback(
    (model: string) => {
      const info = supportedModels.find((candidate) => candidate.id === model)
      applyChange({ model, max_input_tokens: resolveManifestCapacity(info) })
    },
    [applyChange, supportedModels],
  )

  const handleCapacityChange = useCallback(
    (raw: string) => {
      const parsed = Number.parseInt(raw, 10)
      applyChange({
        max_input_tokens: Number.isFinite(parsed) && parsed > 0 ? parsed : undefined,
      })
    },
    [applyChange],
  )

  const missingProvider = !selectedProvider
  const missingModel = !selectedModel
  const missingCapacity = !manifestCapacity && !declaredCapacity
  const incomplete = missingProvider || missingModel || missingCapacity

  const providerOptions = useMemo(() => {
    const options = providers.map((entry) => ({
      value: entry.provider,
      label: entry.display_name || entry.provider,
    }))
    if (selectedProvider && !options.some((option) => option.value === selectedProvider)) {
      options.push({ value: selectedProvider, label: selectedProvider })
    }
    return options
  }, [providers, selectedProvider])

  const modelOptions = useMemo(() => {
    const options = supportedModels.map((model) => ({
      value: model.id,
      label: model.display_name ? `${model.display_name} (${model.id})` : model.id,
    }))
    if (selectedModel && !options.some((option) => option.value === selectedModel)) {
      options.push({ value: selectedModel, label: selectedModel })
    }
    return options
  }, [supportedModels, selectedModel])

  const canAdoptMain = Boolean(mainProvider && mainModel)

  return (
    <div className="space-y-2 rounded border border-ide-border bg-ide-sidebar p-2" data-testid="compaction-summary-model-field">
      <div className="flex items-start justify-between gap-2">
        <div className="text-2xs text-ide-muted">
          요약 호출에 사용할 모델입니다. 프로바이더와 모델, 입력 용량이 모두 있어야 실제로 사용되며,
          하나라도 비면 메인 모델로 폴백합니다.
        </div>
        {canAdoptMain && (
          <button
            type="button"
            onClick={() =>
              onChange({ provider: mainProvider, model: mainModel })
            }
            className="shrink-0 rounded border border-ide-border px-1.5 py-0.5 text-2xs text-ide-muted hover:text-ide-text"
            title="메인 모델과 같은 모델을 요약에도 사용합니다. 이 경우 용량만 자동으로 채웁니다."
          >
            메인과 동일
          </button>
        )}
      </div>

      <PropertyField label="Provider">
        <select
          value={selectedProvider}
          onChange={(event) => handleProviderChange(event.target.value)}
          data-testid="summary-provider-select"
          className="w-full rounded border border-ide-border bg-ide-panel px-2 py-1 text-xs text-ide-text focus:border-ide-accent focus:outline-none"
        >
          <option value="">선택하세요</option>
          {providerOptions.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </PropertyField>

      <PropertyField
        label="Model"
        helper={
          modelsUnavailable
            ? '모델 목록을 불러오지 못했습니다. 모델 ID를 직접 입력하세요.'
            : undefined
        }
      >
        {loadingModels ? (
          <div className="flex items-center gap-2 px-2 py-1 text-xs text-ide-muted">
            <Loader2 size={12} className="animate-spin" />
            모델 목록 불러오는 중
          </div>
        ) : modelsUnavailable || (selectedProvider && modelOptions.length === 0) ? (
          <input
            type="text"
            value={selectedModel}
            onChange={(event) => handleModelChange(event.target.value.trim())}
            placeholder="모델 ID 직접 입력"
            className="w-full rounded border border-ide-border bg-ide-panel px-2 py-1 text-xs text-ide-text focus:border-ide-accent focus:outline-none"
          />
        ) : (
          <select
            value={selectedModel}
            onChange={(event) => handleModelChange(event.target.value)}
            disabled={!selectedProvider}
            data-testid="summary-model-select"
            className="w-full rounded border border-ide-border bg-ide-panel px-2 py-1 text-xs text-ide-text focus:border-ide-accent focus:outline-none disabled:opacity-50"
          >
            <option value="">선택하세요</option>
            {modelOptions.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        )}
      </PropertyField>

      <PropertyField
        label="입력 용량"
        helper={
          manifestCapacity
            ? '이 모델의 매니페스트 선언값을 그대로 사용합니다.'
            : '매니페스트에 용량이 없어 직접 입력해야 합니다. 비우면 요약은 메인 모델로 폴백합니다.'
        }
      >
        {manifestCapacity ? (
          <div className="px-2 py-1 text-xs text-ide-text">
            {formatTokens(manifestCapacity)} tokens
          </div>
        ) : (
          <input
            type="number"
            min={1}
            value={declaredCapacity ?? ''}
            onChange={(event) => handleCapacityChange(event.target.value)}
            placeholder="예: 200000"
            data-testid="summary-capacity-input"
            className="w-full rounded border border-ide-border bg-ide-panel px-2 py-1 text-xs text-ide-text focus:border-ide-accent focus:outline-none"
          />
        )}
      </PropertyField>

      {incomplete && (
        <div className="rounded border border-amber-500/30 bg-amber-500/10 px-2 py-1.5 text-2xs text-amber-300">
          {missingProvider
            ? '프로바이더를 선택하세요.'
            : missingModel
              ? '모델을 선택하세요.'
              : '입력 용량이 없어 요약이 메인 모델로 폴백합니다.'}
        </div>
      )}

      <div className="text-2xs text-ide-muted">
        이 모델을 쓰면 메인 프롬프트 재사용은 자동으로 꺼집니다 — 다른 모델은 프롬프트와 캐시
        네임스페이스가 달라 재사용이 적중하지 않습니다.
      </div>
    </div>
  )
}

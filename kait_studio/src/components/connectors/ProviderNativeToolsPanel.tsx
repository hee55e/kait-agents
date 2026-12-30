/**
 * ProviderNativeToolsPanel - provider native tool toggles inside the
 * Bind Connector Tools modal (processor_tool_binding mode).
 *
 * Native tools (web search, code interpreter, grounding, ...) are model
 * features from the provider manifest, not connectors, so they live behind a
 * separate bottom sidebar tab instead of the connector catalog. Toggles
 * persist immediately to the processor config (same direct-persistence
 * philosophy as the node's thinking/model quick controls) — the modal's Apply
 * button still owns only the connector tool selection.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { Loader2, Cpu } from 'lucide-react'
import apiClient from '../../api/client'
import useStore from '../../stores/useStore'
import NativeToolsSection from '../properties/fields/NativeToolsSection'
import { loadProviderSchemaCached } from '../../resources/providerSchemaResource'
import { resolveProviderBrand } from '../common/providerBranding'
import { useTranslation } from '../../locales'

interface ProcessorSnapshot {
  processor_id: string
  config?: Record<string, unknown>
}

interface ProviderSchemaView {
  display_name?: string
  supported_models?: Array<{ id: string; supports?: string[] }>
  native_tools?: Array<Record<string, unknown>>
  tool_categories?: Record<string, unknown>
  model_verification?: {
    status?: string
    warning?: string | null
    warning_i18n_key?: string | null
  } | null
}

interface ProviderNativeToolsPanelProps {
  processorId: string
}

function resolveEffectiveTarget(config: Record<string, unknown>): {
  provider: string
  model: string
  authMode: string | null
} {
  const isKait = String(config.provider || '') === 'kait'
  return {
    provider: String((isKait ? config.upstream_provider : config.provider) || ''),
    model: String((isKait ? config.upstream_model : config.model) || ''),
    authMode: typeof config.auth_mode === 'string' ? config.auth_mode : null,
  }
}

export default function ProviderNativeToolsPanel({ processorId }: ProviderNativeToolsPanelProps) {
  const { t } = useTranslation()
  const [loading, setLoading] = useState(true)
  const [configDraft, setConfigDraft] = useState<Record<string, unknown> | null>(null)
  const [schema, setSchema] = useState<ProviderSchemaView | null>(null)
  const configRef = useRef<Record<string, unknown>>({})

  useEffect(() => {
    configRef.current = configDraft || {}
  }, [configDraft])

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setSchema(null)
    setConfigDraft(null)

    apiClient
      .getProcessor(processorId)
      .then(async (processor) => {
        if (cancelled) return
        const config = ((processor as ProcessorSnapshot).config || {}) as Record<string, unknown>
        setConfigDraft(config)
        const { provider, model, authMode } = resolveEffectiveTarget(config)
        if (!provider) return
        const loaded = await loadProviderSchemaCached(provider, model || null, authMode)
        if (!cancelled) setSchema(loaded as unknown as ProviderSchemaView)
      })
      .catch(() => {
        if (!cancelled) setSchema(null)
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [processorId])

  // Read from state (not the ref): the ref only syncs in an effect AFTER
  // render, so reading it during render paints stale checkbox values.
  const getValue = useCallback(
    (configKey: string): boolean => Boolean((configDraft || {})[configKey]),
    [configDraft],
  )

  // Persist each toggle immediately (optimistic; revert on failure) and let the
  // explorer store re-sync so the editor/node see the change.
  const handleChange = useCallback((configKey: string, value: boolean) => {
    const prev = configRef.current
    const next = { ...prev, [configKey]: value }
    configRef.current = next
    setConfigDraft(next)
    apiClient
      .updateProcessor(processorId, { config: next })
      .then(() => {
        const state = useStore.getState() as { refreshProcessors?: () => void }
        state.refreshProcessors?.()
      })
      .catch(() => {
        configRef.current = prev
        setConfigDraft(prev)
      })
  }, [processorId])

  if (loading) {
    return (
      <div className="flex flex-1 items-center justify-center py-16 text-ide-muted">
        <Loader2 size={18} className="animate-spin" />
      </div>
    )
  }

  const config = configDraft || {}
  const { provider, model } = resolveEffectiveTarget(config)
  const brand = resolveProviderBrand(provider)
  const nativeTools = (schema?.native_tools || []) as Parameters<
    typeof NativeToolsSection
  >[0]['nativeTools']

  if (!provider) {
    return (
      <div className="flex flex-1 items-center justify-center py-16 text-sm text-ide-muted">
        {t('connectors.providerNative.noProvider')}
      </div>
    )
  }

  return (
    <div className="flex-1 overflow-y-auto px-1 py-2">
      <div className="mb-3 flex items-center gap-2.5 px-2">
        <span className={brand.iconColor}>
          <brand.Icon size={18} />
        </span>
        <div className="min-w-0">
          <div className="text-sm font-medium text-ide-text">
            {schema?.display_name || brand.displayName}
          </div>
          <div className="truncate text-xs text-ide-muted">
            {model || t('connectors.providerNative.noModel')}
          </div>
        </div>
        <span className="ml-auto inline-flex items-center gap-1 rounded-full border border-ide-border px-2 py-0.5 text-[10px] text-ide-muted">
          <Cpu size={10} />
          {t('connectors.providerNative.badge')}
        </span>
      </div>

      {nativeTools.length === 0 ? (
        <div className="px-2 py-10 text-center text-sm text-ide-muted">
          {t('connectors.providerNative.noTools')}
        </div>
      ) : (
        <NativeToolsSection
          expanded
          onToggle={() => {}}
          nativeTools={nativeTools}
          toolCategories={schema?.tool_categories}
          providerDisplayName={schema?.display_name || brand.displayName}
          selectedModel={model || undefined}
          supportedModels={schema?.supported_models}
          modelVerification={schema?.model_verification ?? null}
          getValue={getValue}
          onChange={handleChange}
        />
      )}
    </div>
  )
}

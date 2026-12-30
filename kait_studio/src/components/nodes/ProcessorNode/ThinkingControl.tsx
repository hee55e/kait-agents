import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type SyntheticEvent,
} from 'react'
import { createPortal } from 'react-dom'
import { Brain, Check } from 'lucide-react'
import clsx from 'clsx'
import { loadProviderSchemaCached } from '../../../resources/providerSchemaResource'
import { useTranslation } from '../../../locales'
import { reasoningSelection, updateReasoningSelection } from '../../common/providerConfigOptionStorage'

/**
 * Canonical reasoning value stored flat on the processor LLM config
 * (`config.reasoning`). Shared across OpenAI / Anthropic / Google manifests:
 * `show_reasoning` is the on/off, `effort` is the intensity. `mode` (Anthropic)
 * is preserved untouched by this quick control.
 */
export interface ReasoningValue {
  effort?: string
  show_reasoning?: boolean
  mode?: string
  [key: string]: unknown
}

interface EffortOption {
  value: string
  label: string
  helper?: string
}

/** Minimal structural view over the provider schema we consume here. */
interface SchemaConfigOption {
  key: string
  type?: string
  label?: string
  default?: unknown
  options?: Array<EffortOption | string>
  nested_options?: SchemaConfigOption[]
  applies_to_models?: string[]
  applies_to_capabilities?: string[]
}

interface ThinkingSchema {
  config_options?: SchemaConfigOption[]
  supported_models?: Array<{ id: string; supports?: string[] }>
}

interface ThinkingControlProps {
  /** Effective provider (upstream provider when the node uses the KAIT gateway). */
  provider?: string
  /** Effective model id (upstream model under the KAIT gateway). */
  model?: string
  authMode?: string | null
  reasoning?: ReasoningValue
  onChange: (next: ReasoningValue) => void
  /** Provider accent text-color class, e.g. `text-emerald-400`. */
  accentColorClass?: string
  compact?: boolean
  className?: string
}

const POPOVER_WIDTH = 224

function normalizeEffortOptions(raw: SchemaConfigOption['options']): EffortOption[] {
  return (raw || []).map((opt) =>
    typeof opt === 'string' ? { value: opt, label: opt } : opt,
  )
}

/**
 * ThinkingControl — a minimal reasoning-intensity chip for the LLM processor node.
 *
 * - Renders nothing unless the selected model actually supports reasoning
 *   (mirrors the processor editor's DynamicField model gating).
 * - Colour encodes on/off (accent when on, muted when off); the accent's depth
 *   encodes the effort level.
 * - Clicking opens a lightweight popover (no view switch) to pick the level or
 *   turn thinking off. Changes persist immediately via `onChange`.
 */
function ThinkingControl({
  provider,
  model,
  authMode,
  reasoning,
  onChange,
  accentColorClass = 'text-ide-accent',
  compact = false,
  className,
}: ThinkingControlProps) {
  const { t } = useTranslation()
  const [schema, setSchema] = useState<ThinkingSchema | null>(null)
  const [open, setOpen] = useState(false)
  const [coords, setCoords] = useState<{ top: number; left: number }>({ top: 0, left: 0 })
  const btnRef = useRef<HTMLButtonElement | null>(null)
  const popRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    let cancelled = false
    setSchema(null)
    setOpen(false)
    if (!provider) return
    loadProviderSchemaCached(provider, model || null, authMode || null)
      .then((result) => {
        if (!cancelled) setSchema(result as unknown as ThinkingSchema)
      })
      .catch(() => {
        if (!cancelled) setSchema(null)
      })
    return () => {
      cancelled = true
    }
  }, [provider, model, authMode])

  const { applicable, reasoningOption, effortOptions, effortDefault } = useMemo(() => {
    const supportedModels = schema?.supported_models || []
    const known = Boolean(model && supportedModels.some((m) => m.id === model))
    const unverified = Boolean(model) && !known
    const option = (schema?.config_options || []).find((opt) => opt.key === 'reasoning')

    let applies = Boolean(option)
    if (option?.applies_to_models) {
      if (!model) {
        applies = false
      } else if (!unverified && !option.applies_to_models.includes(model)) {
        applies = false
      }
    }
    if (applies && option?.applies_to_capabilities && !unverified) {
      const modelInfo = supportedModels.find((m) => m.id === model)
      const hasCapability = option.applies_to_capabilities.some((cap) =>
        modelInfo?.supports?.includes(cap),
      )
      if (!hasCapability) applies = false
    }

    const effortOpt = (option?.nested_options || []).find((opt) => opt.key === 'effort')
    const options = normalizeEffortOptions(effortOpt?.options)
    return {
      applicable: applies,
      reasoningOption: option || null,
      effortOptions: options,
      effortDefault: (effortOpt?.default as string) || options[0]?.value || '',
    }
  }, [schema, model])

  const supportsPersistent = effortOptions.some((option) => option.value === 'persistent')
  const selection = reasoningSelection(reasoning ?? {}, supportsPersistent)
  const isOn = (selection.enabled ?? selection.show_reasoning) !== false && selection.effort !== 'none'
  const currentEffort = (typeof selection.effort === 'string' && selection.effort) || effortDefault
  const rankIndex = Math.max(
    0,
    effortOptions.findIndex((opt) => opt.value === currentEffort),
  )
  const rankFraction = effortOptions.length > 1 ? rankIndex / (effortOptions.length - 1) : 1

  const closePopover = useCallback(() => setOpen(false), [])

  const togglePopover = useCallback((event: SyntheticEvent) => {
    event.stopPropagation()
    event.preventDefault()
    setOpen((prev) => {
      if (prev) return false
      const rect = btnRef.current?.getBoundingClientRect()
      if (rect) {
        let left = rect.left
        if (left + POPOVER_WIDTH > window.innerWidth - 8) {
          left = window.innerWidth - POPOVER_WIDTH - 8
        }
        const top = Math.max(8, Math.min(rect.bottom + 6, window.innerHeight - 384))
        setCoords({ top, left: Math.max(8, left) })
      }
      return true
    })
  }, [])

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node
      if (popRef.current?.contains(target) || btnRef.current?.contains(target)) return
      setOpen(false)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false)
    }
    // Close when the page/canvas scrolls under the anchored popover — but NOT
    // when the scroll originates inside the popover itself.
    const onScroll = (event: Event) => {
      const target = event.target as Node | null
      if (target && popRef.current?.contains(target)) return
      setOpen(false)
    }
    const onResize = () => setOpen(false)
    document.addEventListener('pointerdown', onPointerDown, true)
    document.addEventListener('keydown', onKeyDown)
    window.addEventListener('scroll', onScroll, true)
    window.addEventListener('resize', onResize)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true)
      document.removeEventListener('keydown', onKeyDown)
      window.removeEventListener('scroll', onScroll, true)
      window.removeEventListener('resize', onResize)
    }
  }, [open])

  const applyOff = useCallback(() => {
    onChange(updateReasoningSelection(reasoning ?? {}, 'show_reasoning', false, supportsPersistent))
    setOpen(false)
  }, [onChange, reasoning, supportsPersistent])

  const applyEffort = useCallback(
    (value: string) => {
      onChange(updateReasoningSelection(reasoning ?? {}, 'effort', value, supportsPersistent))
      setOpen(false)
    },
    [onChange, reasoning, supportsPersistent],
  )

  if (!applicable) return null

  const glyphSize = compact ? 12 : 13
  // On: accent hue whose depth tracks effort (kept opaque enough to never read
  // as disabled). Off: solid muted colour — "colour dead", not transparent.
  const chipStyle: CSSProperties = { opacity: isOn ? 0.72 + 0.28 * rankFraction : 1 }
  const headerLabel = reasoningOption?.label || t('nodeThinking.label')
  const activeEffortLabel = effortOptions.find((opt) => opt.value === currentEffort)?.label
  const chipTitle = isOn
    ? `${t('nodeThinking.label')}${activeEffortLabel ? ` · ${activeEffortLabel}` : ''}`
    : `${t('nodeThinking.label')} · ${t('nodeThinking.off')}`

  return (
    <>
      <button
        ref={btnRef}
        type="button"
        onClick={togglePopover}
        title={chipTitle}
        aria-label={chipTitle}
        aria-expanded={open}
        className={clsx(
          'nodrag nopan inline-flex items-center justify-center rounded p-0.5 transition-colors hover:bg-ide-hover',
          isOn ? accentColorClass : 'text-ide-muted',
          className,
        )}
        style={chipStyle}
      >
        <Brain size={glyphSize} />
      </button>

      {open &&
        createPortal(
          <div
            ref={popRef}
            style={{ position: 'fixed', top: coords.top, left: coords.left, width: POPOVER_WIDTH, zIndex: 1000,
              maxHeight: `calc(100dvh - ${coords.top + 8}px)`, overflowY: 'auto' }}
            className="nodrag nopan rounded-lg border border-ide-border bg-ide-elevated p-1 text-ide-text"
          >
            <div className="px-2 py-1.5 text-[10px] font-medium uppercase tracking-wide text-ide-muted">
              {headerLabel}
            </div>

            <button
              type="button"
              onClick={applyOff}
              className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left transition-colors hover:bg-ide-hover"
            >
              <Brain size={13} className="text-ide-muted" />
              <span className="flex-1 text-xs">{t('nodeThinking.off')}</span>
              {!isOn && <Check size={13} className="text-ide-accent" />}
            </button>

            {effortOptions.map((opt, index) => {
              const optFraction = effortOptions.length > 1 ? index / (effortOptions.length - 1) : 1
              const selected = isOn && currentEffort === opt.value
              return (
                <button
                  key={opt.value}
                  type="button"
                  onClick={() => applyEffort(opt.value)}
                  className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left transition-colors hover:bg-ide-hover"
                >
                  <Brain
                    size={13}
                    className={accentColorClass}
                    style={{ opacity: 0.6 + 0.4 * optFraction }}
                  />
                  <span className="min-w-0 flex-1">
                    <span className="block text-xs">{opt.label}</span>
                    {opt.helper && (
                      <span className="block truncate text-[10px] text-ide-muted">{opt.helper}</span>
                    )}
                  </span>
                  {selected && <Check size={13} className="flex-none text-ide-accent" />}
                </button>
              )
            })}
          </div>,
          document.body,
        )}
    </>
  )
}

export default memo(ThinkingControl)

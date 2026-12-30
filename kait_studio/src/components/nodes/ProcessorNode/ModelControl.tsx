import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type SyntheticEvent,
} from 'react'
import { createPortal } from 'react-dom'
import { Bot, Check } from 'lucide-react'
import clsx from 'clsx'
import { loadProviderSchemaCached } from '../../../resources/providerSchemaResource'
import { useTranslation } from '../../../locales'

interface SupportedModel {
  id: string
  display_name?: string
  description?: string
}

interface ModelSchema {
  supported_models?: SupportedModel[]
}

interface ModelControlProps {
  /** Effective provider (upstream provider when the node uses the KAIT gateway). */
  provider?: string
  /** Effective model id (upstream model under the KAIT gateway). */
  model?: string
  authMode?: string | null
  onSelect: (modelId: string) => void
  /** Provider accent text-color class, e.g. `text-emerald-400`. */
  accentColorClass?: string
  compact?: boolean
  className?: string
}

const POPOVER_WIDTH = 240

/**
 * ModelControl — quick model picker chip for the LLM processor node.
 *
 * Sibling of [ThinkingControl]: same chip + lightweight popover interaction.
 * Lists the provider manifest's supported models; picking one persists
 * immediately via `onSelect`. Renders nothing until the provider schema
 * resolves with at least one model.
 */
function ModelControl({
  provider,
  model,
  authMode,
  onSelect,
  accentColorClass = 'text-ide-accent',
  compact = false,
  className,
}: ModelControlProps) {
  const { t } = useTranslation()
  const [schema, setSchema] = useState<ModelSchema | null>(null)
  const [open, setOpen] = useState(false)
  const [coords, setCoords] = useState<{ top: number; left: number }>({ top: 0, left: 0 })
  const btnRef = useRef<HTMLButtonElement | null>(null)
  const popRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    let cancelled = false
    if (!provider) {
      setSchema(null)
      return
    }
    loadProviderSchemaCached(provider, model || null, authMode || null)
      .then((result) => {
        if (!cancelled) setSchema(result as unknown as ModelSchema)
      })
      .catch(() => {
        if (!cancelled) setSchema(null)
      })
    return () => {
      cancelled = true
    }
  }, [provider, model, authMode])

  const modelOptions = useMemo(() => {
    const supported = schema?.supported_models || []
    const options = supported.map((m) => ({
      id: m.id,
      label: m.display_name || m.id,
      helper: m.display_name && m.display_name !== m.id ? m.id : undefined,
    }))
    // Custom model (typed into the editor) — keep it selectable at the top.
    if (model && !supported.some((m) => m.id === model)) {
      options.unshift({ id: model, label: model, helper: t('nodeModel.custom') })
    }
    return options
  }, [schema, model, t])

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
        setCoords({ top: rect.bottom + 6, left: Math.max(8, left) })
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
    // when the scroll originates inside the popover's own scrollable list.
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

  const applyModel = useCallback(
    (value: string) => {
      if (value !== model) onSelect(value)
      closePopover()
    },
    [closePopover, model, onSelect],
  )

  if (modelOptions.length === 0) return null

  const glyphSize = compact ? 12 : 13
  const hasModel = Boolean(model)
  const currentLabel = modelOptions.find((opt) => opt.id === model)?.label
  const chipTitle = hasModel
    ? `${t('nodeModel.label')} · ${currentLabel || model}`
    : `${t('nodeModel.label')} · ${t('nodeModel.none')}`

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
          hasModel ? accentColorClass : 'text-ide-muted',
          className,
        )}
      >
        <Bot size={glyphSize} />
      </button>

      {open &&
        createPortal(
          <div
            ref={popRef}
            style={{ position: 'fixed', top: coords.top, left: coords.left, width: POPOVER_WIDTH, zIndex: 1000 }}
            className="nodrag nopan rounded-lg border border-ide-border bg-ide-elevated p-1 text-ide-text"
          >
            <div className="px-2 py-1.5 text-[10px] font-medium uppercase tracking-wide text-ide-muted">
              {t('nodeModel.label')}
            </div>

            <div className="max-h-[280px] overflow-y-auto">
              {modelOptions.map((opt) => {
                const selected = opt.id === model
                return (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => applyModel(opt.id)}
                    className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left transition-colors hover:bg-ide-hover"
                  >
                    <Bot
                      size={13}
                      className={clsx('flex-none', selected ? accentColorClass : 'text-ide-muted')}
                    />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-xs">{opt.label}</span>
                      {opt.helper && (
                        <span className="block truncate text-[10px] text-ide-muted">{opt.helper}</span>
                      )}
                    </span>
                    {selected && <Check size={13} className="flex-none text-ide-accent" />}
                  </button>
                )
              })}
            </div>
          </div>,
          document.body,
        )}
    </>
  )
}

export default memo(ModelControl)

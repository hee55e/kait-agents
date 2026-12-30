import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent } from 'react'
import {
  AlertCircle,
  Bot,
  Check,
  ChevronDown,
  Paperclip,
  Send,
  Sparkles,
  Square,
  X,
} from 'lucide-react'
import clsx from 'clsx'
import BlockRenderer, { type BlockData } from '../../../chat/BlockRenderer'
import { extractTextFromBlocks } from '../../../chat/utils/eventToBlocks'
import MarkdownRenderer from '../../../common/MarkdownRenderer'
import { AttachmentRowChips } from '../../../common/binding/AttachmentRowChips'
import apiClient from '../../../../api/client'
import { loadAIInstancesCached } from '../../../../resources/aiCatalogResource'
import { useBinding, type BoundAI } from '../../../../hooks/useBinding'
import useStore from '../../../../stores/useStore'
import { useOptionalBindingContext } from '../../../binding'
import type { BrowserRuntimeContext } from '../../../binding/browserContext'
import type {
  BrowserBindingInlineAttachment,
  BrowserBindingMode,
  BrowserBindingRequestDetail,
} from '../../../binding/events'
import {
  buildBrowserAttachmentRows,
  buildBrowserViewportContextEnvelope,
  resolveInitialAttachmentState,
  toAttachmentId,
  type BrowserAttachmentRow,
} from './contextAuthoring'

interface BrowserBindingBubbleProps {
  request: BrowserBindingRequestDetail | null
  viewportId: string
  currentUrl?: string
  resolveRuntimeContext?: () => Promise<BrowserRuntimeContext | null>
  resolveContextImage?: () => Promise<BrowserBindingInlineAttachment | null>
  onClose: () => void
  onApply: (payload: string, mode: 'replace' | 'append') => Promise<boolean>
}

interface AIInstance {
  ai_instance_id?: string
  ai_id?: string
  id?: string
  name?: string
}

const LIVE_CONTEXT_REFRESH_MS = 1200

function toBoundAI(ai: AIInstance): BoundAI | null {
  const id = ai.ai_instance_id || ai.ai_id || ai.id
  if (!id) return null
  return {
    ai_instance_id: id,
    name: ai.name || 'Unnamed AI',
  }
}

function toDisplayIntent(request: BrowserBindingRequestDetail | null): string {
  if (!request) return ''
  if (request.intent && request.intent.trim().length > 0) return request.intent
  if (request.action === 'fill') return request.focusElement?.value || ''
  return ''
}

function toMode(request: BrowserBindingRequestDetail | null): BrowserBindingMode {
  return request?.mode || 'ask'
}

function BrowserBindingBubble({
  request,
  viewportId,
  currentUrl,
  resolveRuntimeContext,
  resolveContextImage,
  onClose,
  onApply,
}: BrowserBindingBubbleProps) {
  const initialAttachmentState = useMemo(() => resolveInitialAttachmentState(request), [request])
  const bindingContext = useOptionalBindingContext()
  const boundAI = bindingContext?.boundAI ?? null
  const bindAI = bindingContext?.bindAI
  const unbindAI = bindingContext?.unbindAI
  const [intent, setIntent] = useState(() => toDisplayIntent(request))
  const [mode, setMode] = useState<BrowserBindingMode>(() => toMode(request))
  const [selectedAI, setSelectedAI] = useState<BoundAI | null>(() => boundAI || null)
  const [showAIDropdown, setShowAIDropdown] = useState(false)
  const [localAiInstances, setLocalAiInstances] = useState<AIInstance[]>([])
  const [attachments, setAttachments] = useState<BrowserBindingInlineAttachment[]>(
    () => initialAttachmentState.userAttachments
  )
  const [disabledAttachmentIds, setDisabledAttachmentIds] = useState<string[]>([])
  const [contextAttachment, setContextAttachment] = useState<BrowserBindingInlineAttachment | null>(
    () => initialAttachmentState.contextAttachment
  )
  const [contextImageEnabled, setContextImageEnabled] = useState<boolean>(
    () => initialAttachmentState.contextImageEnabled
  )
  const [bubbleFolded, setBubbleFolded] = useState(false)
  const [detailsCollapsed, setDetailsCollapsed] = useState(false)

  const inputRef = useRef<HTMLTextAreaElement>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const latestContextUrlRef = useRef('')
  const contextRefreshInFlightRef = useRef(false)

  const storeAiInstances = useStore((state) => (state as any).aiInstances || [])
  const aiInstances = useMemo<AIInstance[]>(() => {
    return storeAiInstances.length > 0 ? storeAiInstances : localAiInstances
  }, [storeAiInstances, localAiInstances])

  const {
    fill,
    fillWithAI,
    stop,
    reset,
    isLoading,
    bindingState,
  } = useBinding()

  const isOpen = Boolean(request)
  const resultPayload = bindingState.result?.payload || ''
  const hasResultPayload = resultPayload.trim().length > 0
  const fallbackBlockPayload = useMemo(() => extractTextFromBlocks(bindingState.blocks), [bindingState.blocks])
  const feedbackPreview = useMemo(() => {
    const source = hasResultPayload ? resultPayload : fallbackBlockPayload
    return source.replace(/\s+/g, ' ').trim().slice(0, 80)
  }, [hasResultPayload, resultPayload, fallbackBlockPayload])
  const hasFeedback = isLoading || bindingState.blocks.length > 0 || Boolean(bindingState.result || bindingState.error)
  const requestUrl = useMemo(() => {
    const state = (request?.state || {}) as Record<string, unknown>
    const stateUrl = typeof state.url === 'string' ? state.url.trim() : ''
    return stateUrl
  }, [request?.state])
  const currentPageUrl = useMemo(() => {
    const dynamicUrl = typeof currentUrl === 'string' ? currentUrl.trim() : ''
    if (dynamicUrl.length > 0) return dynamicUrl
    if (requestUrl.length > 0) return requestUrl
    return ''
  }, [currentUrl, requestUrl])

  useEffect(() => {
    if (!isOpen || storeAiInstances.length > 0) return
    loadAIInstancesCached()
      .then((instances: unknown) => {
        if (Array.isArray(instances)) {
          setLocalAiInstances(instances as AIInstance[])
        }
      })
      .catch((err: unknown) => {
        console.error('[BrowserBindingBubble] Failed to load AI instances:', err)
      })
  }, [isOpen, storeAiInstances.length])

  useEffect(() => {
    if (!isOpen) return
    reset()
    setAttachments(initialAttachmentState.userAttachments)
    setContextAttachment(initialAttachmentState.contextAttachment)
    setContextImageEnabled(initialAttachmentState.contextImageEnabled)
    setDisabledAttachmentIds([])
    requestAnimationFrame(() => inputRef.current?.focus())
  }, [isOpen, reset, initialAttachmentState])

  useEffect(() => {
    if (!inputRef.current) return
    inputRef.current.style.height = 'auto'
    inputRef.current.style.height = `${Math.min(inputRef.current.scrollHeight, 140)}px`
  }, [intent])

  useEffect(() => {
    if (!isOpen || mode !== 'ask' || !contextImageEnabled || !resolveContextImage) return
    const effectiveUrl = currentPageUrl || 'about:blank'
    const shouldRefresh = !contextAttachment || latestContextUrlRef.current !== effectiveUrl
    if (!shouldRefresh) return

    let cancelled = false
    void (async () => {
      try {
        const latestAttachment = await resolveContextImage()
        if (cancelled || !latestAttachment) return
        setContextAttachment(latestAttachment)
        latestContextUrlRef.current = effectiveUrl
      } catch {
        // Context image is optional; keep existing attachment on failures.
      }
    })()
    return () => {
      cancelled = true
    }
  }, [isOpen, mode, contextImageEnabled, resolveContextImage, currentPageUrl, contextAttachment])

  useEffect(() => {
    if (!isOpen || mode !== 'ask' || !contextImageEnabled || !resolveContextImage) return
    let cancelled = false
    const intervalId = window.setInterval(() => {
      if (contextRefreshInFlightRef.current) return
      contextRefreshInFlightRef.current = true
      void (async () => {
        try {
          const latestAttachment = await resolveContextImage()
          if (cancelled || !latestAttachment) return
          setContextAttachment((prev) => {
            if (
              prev &&
              prev.mime_type === latestAttachment.mime_type &&
              prev.content_base64 === latestAttachment.content_base64 &&
              prev.filename === latestAttachment.filename
            ) {
              return prev
            }
            return latestAttachment
          })
          latestContextUrlRef.current = currentPageUrl || 'about:blank'
        } catch {
          // Keep previous context attachment on periodic update failures.
        } finally {
          contextRefreshInFlightRef.current = false
        }
      })()
    }, LIVE_CONTEXT_REFRESH_MS)

    return () => {
      cancelled = true
      window.clearInterval(intervalId)
    }
  }, [isOpen, mode, contextImageEnabled, resolveContextImage, currentPageUrl])

  const effectiveSelectedAI = selectedAI ?? boundAI ?? null

  const handleSelectAI = useCallback((ai: BoundAI | null) => {
    setSelectedAI(ai)
    setShowAIDropdown(false)
    if (ai) {
      bindAI?.(ai)
    } else {
      unbindAI?.()
    }
  }, [bindAI, unbindAI])

  const handleFileSelect = useCallback(async (e: ChangeEvent<HTMLInputElement>) => {
    if (!e.target.files || e.target.files.length === 0) return

    const files = Array.from(e.target.files)
    const newAttachments: BrowserBindingInlineAttachment[] = []

    for (const file of files) {
      const base64 = await new Promise<string>((resolve) => {
        const reader = new FileReader()
        reader.onloadend = () => resolve(String(reader.result || ''))
        reader.readAsDataURL(file)
      })
      const contentBase64 = base64.split(',')[1]
      if (!contentBase64) continue
      newAttachments.push({
        type: 'inline_data',
        mime_type: file.type || 'application/octet-stream',
        content_base64: contentBase64,
        filename: file.name,
      })
    }

    if (newAttachments.length > 0) {
      setAttachments((prev) => [...prev, ...newAttachments])
      setMode('ask')
    }
    if (fileInputRef.current) fileInputRef.current.value = ''
  }, [])

  const handleRemoveAttachment = useCallback((attachmentId: string) => {
    setAttachments((prev) => prev.filter((attachment) => toAttachmentId(attachment) !== attachmentId))
    setDisabledAttachmentIds((prev) => prev.filter((id) => id !== attachmentId))
  }, [])

  const handleToggleAttachmentRow = useCallback((row: BrowserAttachmentRow) => {
    if (row.source_kind === 'viewport_context_image') {
      setContextImageEnabled((prev) => {
        const next = !prev
        if (next) {
          latestContextUrlRef.current = ''
        }
        return next
      })
      return
    }
    setDisabledAttachmentIds((prev) => {
      if (prev.includes(row.attachment_id)) {
        return prev.filter((id) => id !== row.attachment_id)
      }
      return [...prev, row.attachment_id]
    })
  }, [])

  const attachmentRows = useMemo(() => buildBrowserAttachmentRows({
    attachments,
    disabledAttachmentIds,
    mode,
    contextAttachment,
    contextImageEnabled,
    includeContextRow: Boolean(resolveContextImage) || Boolean(contextAttachment),
  }), [attachments, disabledAttachmentIds, mode, contextAttachment, contextImageEnabled, resolveContextImage])
  const enabledAttachmentRows = useMemo(
    () => attachmentRows.filter((row) => row.enabled),
    [attachmentRows]
  )

  const handleSubmit = useCallback(async (e?: React.FormEvent) => {
    e?.preventDefault()
    const hasEnabledAttachments = enabledAttachmentRows.length > 0
    if ((!intent.trim() && !hasEnabledAttachments) || isLoading || !request) return
    const draftIntent = intent
    const draftUserAttachments = attachments
    const draftDisabledAttachmentIds = disabledAttachmentIds

    let draftContextAttachment = mode === 'ask' && contextImageEnabled
      ? contextAttachment
      : null
    if (mode === 'ask' && contextImageEnabled && resolveContextImage) {
      try {
        const latestAttachment = await resolveContextImage()
        if (latestAttachment) {
          draftContextAttachment = latestAttachment
          setContextAttachment(latestAttachment)
          latestContextUrlRef.current = currentPageUrl || 'about:blank'
        }
      } catch {
        // Keep previous context attachment when live capture fails.
      }
    }

    const draftAttachmentRows = buildBrowserAttachmentRows({
      attachments: draftUserAttachments,
      disabledAttachmentIds: draftDisabledAttachmentIds,
      mode,
      contextAttachment: draftContextAttachment ?? contextAttachment,
      contextImageEnabled,
      includeContextRow: Boolean(resolveContextImage) || Boolean(contextAttachment) || Boolean(draftContextAttachment),
    })
    const runtimeContext = await resolveRuntimeContext?.()
    const {
      viewportContext,
      enabledAttachments: draftAttachments,
    } = buildBrowserViewportContextEnvelope({
      viewportId,
      mode,
      request,
      runtimeContext: runtimeContext || null,
      attachmentRows: draftAttachmentRows,
      contextAttachment: draftContextAttachment,
    })

    // Keep Browser Binding Bubble UX aligned with standard chat: clear draft right after submit.
    setIntent('')
    setAttachments([])

    const response = effectiveSelectedAI
      ? await fillWithAI(
        draftIntent,
        viewportId,
        'browser',
        effectiveSelectedAI,
        undefined,
        undefined,
        {},
        draftAttachments as any,
        viewportContext,
      )
      : await fill(
        draftIntent,
        viewportId,
        'browser',
        undefined,
        undefined,
        {},
        draftAttachments as any,
        viewportContext,
      )

    // Preserve user draft on failure only.
    if (!response) {
      setIntent(draftIntent)
      setAttachments(draftUserAttachments)
      setDisabledAttachmentIds(draftDisabledAttachmentIds)
      if (draftContextAttachment) {
        setContextAttachment(draftContextAttachment)
      }
    }

  }, [
    intent,
    attachments,
    disabledAttachmentIds,
    contextAttachment,
    contextImageEnabled,
    isLoading,
    request,
    mode,
    effectiveSelectedAI,
    fillWithAI,
    viewportId,
    fill,
    resolveRuntimeContext,
    resolveContextImage,
    currentPageUrl,
    enabledAttachmentRows,
  ])

  const handleApply = useCallback(async () => {
    const payload = bindingState.result?.payload
    if (!payload || mode === 'ask') return
    const ok = await onApply(payload, mode === 'append' ? 'append' : 'replace')
    if (ok) {
      onClose()
    }
  }, [bindingState.result?.payload, mode, onApply, onClose])

  const handleCopy = useCallback(async () => {
    const payload = bindingState.result?.payload
    if (!payload) return
    try {
      await navigator.clipboard.writeText(payload)
    } catch (err) {
      console.error('[BrowserBindingBubble] Failed to copy payload:', err)
    }
  }, [bindingState.result?.payload])

  const currentAiLabel = effectiveSelectedAI?.name || 'Auto'
  const totalAttachmentCount = attachmentRows.length
  const enabledAttachmentCount = enabledAttachmentRows.length
  const canSubmit = ((!intent.trim() && enabledAttachmentCount === 0) || isLoading) === false
  const showDetails = hasFeedback && !detailsCollapsed

  if (!isOpen || !request) return null

  return (
    <div className="absolute inset-0 pointer-events-none z-20">
      {hasFeedback && (
        <div className="absolute top-3 right-3 pointer-events-auto max-w-[360px]">
          <button
            type="button"
            onClick={() => setDetailsCollapsed((prev) => !prev)}
            className="viewport-binding-notification w-full"
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 min-w-0">
                {isLoading ? (
                  <Sparkles size={13} className="text-amber-300 animate-pulse flex-shrink-0" />
                ) : bindingState.error ? (
                  <AlertCircle size={13} className="text-red-300 flex-shrink-0" />
                ) : (
                  <Check size={13} className="text-emerald-300 flex-shrink-0" />
                )}
                <span className="text-xs text-ide-text truncate">
                  {isLoading
                    ? 'Binding AI generating...'
                    : bindingState.error
                      ? bindingState.error
                      : (feedbackPreview || 'Done')}
                </span>
              </div>
              <ChevronDown size={13} className={clsx('text-ide-muted transition-transform', showDetails && 'rotate-180')} />
            </div>
          </button>
        </div>
      )}

      <div className="absolute left-1/2 bottom-3 -translate-x-1/2 w-[min(820px,calc(100%-1.25rem))] pointer-events-auto">
        <div className="viewport-binding-bubble p-2.5">
          <div className="flex items-center gap-2">
            <div className="relative">
              <button
                type="button"
                onClick={() => setShowAIDropdown((prev) => !prev)}
                className="viewport-binding-ai-button"
              >
                <Bot size={13} />
                <span className="truncate max-w-[160px]">{currentAiLabel}</span>
                <ChevronDown size={12} className={clsx('transition-transform', showAIDropdown && 'rotate-180')} />
              </button>

              {showAIDropdown && (
                <div className="absolute left-0 bottom-full mb-2 w-[240px] max-h-[240px] overflow-y-auto bg-ide-sidebar border border-ide-border rounded-lg">
                  <button
                    type="button"
                    onClick={() => handleSelectAI(null)}
                    className={clsx(
                      'w-full px-3 py-2 text-left text-xs hover:bg-ide-hover flex items-center gap-2',
                      !effectiveSelectedAI ? 'text-ide-text' : 'text-ide-muted'
                    )}
                  >
                    <Bot size={12} />
                    <span className="truncate">Auto (Default)</span>
                  </button>
                  {aiInstances.map((ai) => {
                    const bound = toBoundAI(ai)
                    if (!bound) return null
                    const isSelected = effectiveSelectedAI?.ai_instance_id === bound.ai_instance_id
                    return (
                      <button
                        key={bound.ai_instance_id}
                        type="button"
                        onClick={() => handleSelectAI(bound)}
                        className={clsx(
                          'w-full px-3 py-2 text-left text-xs hover:bg-ide-hover flex items-center gap-2',
                          isSelected ? 'text-ide-text' : 'text-ide-muted'
                        )}
                      >
                        <Bot size={12} />
                        <span className="truncate">{bound.name || bound.ai_instance_id}</span>
                        {isSelected && <Check size={12} className="ml-auto" />}
                      </button>
                    )
                  })}
                </div>
              )}
            </div>

            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={() => setMode('ask')}
                className={clsx('viewport-binding-chip', mode === 'ask' && 'active')}
              >
                Ask
              </button>
              <button
                type="button"
                onClick={() => setMode('replace')}
                className={clsx('viewport-binding-chip', mode === 'replace' && 'active')}
              >
                Overwrite
              </button>
              <button
                type="button"
                onClick={() => setMode('append')}
                className={clsx('viewport-binding-chip', mode === 'append' && 'active')}
              >
                Append
              </button>
            </div>

            <div
              className="ml-auto max-w-[320px] min-w-0 px-2 py-1 rounded-md border border-ide-border text-[10px] text-ide-muted"
              title={currentPageUrl || 'about:blank'}
            >
              <span className="uppercase tracking-wide opacity-70 mr-1">URL</span>
              <span className="truncate inline-block align-bottom max-w-[250px]">
                {currentPageUrl || 'about:blank'}
              </span>
            </div>

            <button
              type="button"
              onClick={() => setBubbleFolded((prev) => !prev)}
              className="p-1 rounded-md text-ide-muted hover:text-ide-text hover:bg-ide-hover"
              title={bubbleFolded ? 'Expand' : 'Fold'}
            >
              <ChevronDown size={14} className={clsx('transition-transform', bubbleFolded && 'rotate-180')} />
            </button>

            <button
              type="button"
              onClick={onClose}
              className="p-1 rounded-md text-ide-muted hover:text-ide-text hover:bg-ide-hover"
              title="Close"
            >
              <X size={14} />
            </button>
          </div>

          {bubbleFolded && (
            <div className="mt-2 px-2 py-1.5 rounded-md border border-ide-border text-[11px] text-ide-muted flex items-center gap-2 min-w-0">
              <span className="text-ide-text uppercase tracking-wide">{mode}</span>
              {totalAttachmentCount > 0 && <span>attachments {enabledAttachmentCount}/{totalAttachmentCount} on</span>}
              {intent.trim().length > 0 && (
                <span className="truncate min-w-0">draft: {intent.trim()}</span>
              )}
            </div>
          )}

          {!bubbleFolded && (
            <AttachmentRowChips
              rows={attachmentRows}
              onToggle={(attachmentId) => {
                const row = attachmentRows.find((item) => item.attachment_id === attachmentId)
                if (row) handleToggleAttachmentRow(row)
              }}
              onRemove={handleRemoveAttachment}
            />
          )}

          {!bubbleFolded && showDetails && hasFeedback && (
            <div className="viewport-binding-response mt-2">
              {bindingState.error ? (
                <div className="flex items-center gap-2 text-red-300 text-xs">
                  <AlertCircle size={14} />
                  <span>{bindingState.error}</span>
                </div>
              ) : isLoading ? (
                <div className="space-y-2 max-h-[220px] overflow-auto">
                  {bindingState.blocks.length > 0 ? (
                    bindingState.blocks.map((block, index) => (
                      <BlockRenderer
                        key={`${block.type}-${index}`}
                        block={block as unknown as BlockData}
                        isLast={index === bindingState.blocks.length - 1}
                        isStreaming={true}
                      />
                    ))
                  ) : (
                    <div className="text-xs text-ide-muted flex items-center gap-2">
                      <Sparkles size={12} className="animate-pulse" />
                      <span>Thinking...</span>
                    </div>
                  )}
                </div>
              ) : hasResultPayload ? (
                <div className="space-y-2">
                  <div className="max-h-[220px] overflow-auto text-xs text-ide-text">
                    <MarkdownRenderer content={resultPayload} />
                  </div>
                  <div className="flex items-center gap-2 justify-end">
                    <button type="button" onClick={handleCopy} className="viewport-binding-action">
                      Copy
                    </button>
                    {mode !== 'ask' && (
                      <button type="button" onClick={handleApply} className="viewport-binding-action primary">
                        Apply
                      </button>
                    )}
                  </div>
                </div>
              ) : bindingState.blocks.length > 0 ? (
                <div className="space-y-2 max-h-[220px] overflow-auto">
                  {bindingState.blocks.map((block, index) => (
                    <BlockRenderer
                      key={`${block.type}-${index}`}
                      block={block as unknown as BlockData}
                      isLast={index === bindingState.blocks.length - 1}
                      isStreaming={false}
                    />
                  ))}
                </div>
              ) : null}
            </div>
          )}

          {!bubbleFolded && (
            <form onSubmit={handleSubmit} className="mt-2">
            <div className="flex items-end gap-2">
              <input
                ref={fileInputRef}
                type="file"
                multiple
                className="hidden"
                onChange={handleFileSelect}
              />
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                className="p-2 rounded-lg text-ide-muted hover:text-ide-text hover:bg-ide-hover"
                title="Attach"
                disabled={isLoading}
              >
                <Paperclip size={15} />
              </button>
              <textarea
                ref={inputRef}
                value={intent}
                onChange={(e) => setIntent(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault()
                    handleSubmit()
                  }
                }}
                placeholder={
                  mode === 'ask'
                    ? 'Ask about current page/selection...'
                    : 'Generate text for current input...'
                }
                className="viewport-binding-input flex-1"
                rows={1}
                disabled={isLoading}
              />
              <button
                type={isLoading ? 'button' : 'submit'}
                onClick={isLoading ? stop : undefined}
                disabled={!canSubmit && !isLoading}
                className={clsx('viewport-binding-send', (!canSubmit && !isLoading) && 'opacity-40 cursor-not-allowed')}
                title={isLoading ? 'Stop' : 'Run'}
              >
                {isLoading ? <Square size={12} fill="currentColor" /> : <Send size={13} />}
              </button>
            </div>
            </form>
          )}
        </div>
      </div>
    </div>
  )
}

export default BrowserBindingBubble

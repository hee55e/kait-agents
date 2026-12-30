import clsx from 'clsx'
import { ArrowUp, ChevronDown, Gauge, Image, Mic, MicOff, Paperclip, Plus, Square, Volume2 } from 'lucide-react'
import {
  memo,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type RefObject,
  type ClipboardEvent,
  type Dispatch,
  type CSSProperties,
  type KeyboardEvent,
  type SetStateAction,
} from 'react'
import { createPortal } from 'react-dom'
import type { SlashCommandDefinition } from './commands'
import { getSlashCommandRegistry } from './commands'
import { CHAT_INPUT_FOCUS_EVENT } from './utils/chatInputFocus'
import TokenGridIndicator from './TokenGridIndicator'
import type { TokenGridState } from './utils/tokenGrid'
import type { TokenSessionState } from './utils/tokenSession'
import {
  buildSlashCommandInput,
  extractSlashSearchQuery,
  filterSlashCommands,
  getNextSlashHighlightIndex,
} from './utils/slashPalette'
import { IconButton } from '../ui/Button'
import { Modal, ModalBody, ModalHeader } from '../ui/Modal'
import { useTranslation, type TranslationKey } from '../../locales'
import { isImeComposing } from '../../utils/ime'
import { useBufferedControlledInput } from './useBufferedControlledInput'
import type { Attachment } from './core/types'
import {
  clearTransientFilePickerIntent,
  markTransientFilePickerIntent,
} from './core/helpers/filePickerLifecycle'
import {
  appendLocalAttachmentsFromFiles,
  isAttachmentTransportMaterializationBlocking,
  isReferenceUploadBlocking,
  mergeAttachmentUpdate,
} from './core/helpers/localAttachments'
import ViewportAttachmentChip, {
  isAttachmentEnabled,
  isViewportContextAttachment,
} from './ViewportAttachmentChip'
import ComposerAttachmentStrip from './ComposerAttachmentStrip'
import {
  SessionApprovalModeControl,
  SessionModelEffortControls,
  useSessionExecutionController,
} from './SessionExecutionControls'
import { scheduleAfterNextPaint } from '../../utils/postPaintIdle'
import { startWorkspaceInteractionFastPath } from '../../utils/workspaceInteractionFastPath'
import { buildComposerTokenPreview, type ComposerTokenPreview } from './utils/composerTokenPreview'
import apiClient from '../../api/client'

/** Interrupt mode type */
export type InterruptMode = 'save' | 'cancel'

  /** Component props */
export interface ChatInputProps {
  input: string
  setInput: (value: string) => void
  inputScopeKey?: string
  sessionId?: string | null
  attachments: Attachment[]
  setAttachments: Dispatch<SetStateAction<Attachment[]>>
  liveViewportAttachment?: Attachment | null
  onToggleLiveViewportAttachment?: () => void
  canStop?: boolean
  interruptMode: InterruptMode
  toggleInterruptMode: () => void
  onSend: (text?: string) => void | Promise<void>
  onStop: () => void
  surfaceMode?: 'default' | 'panel' | 'full'
  // 음성 모드 props
  voiceMode?: boolean
  isListening?: boolean
  isProcessing?: boolean
  isSpeaking?: boolean
  isVoiceSupported?: boolean
  onToggleVoiceMode?: () => void
  onToggleListening?: () => void
  onStopAudio?: () => void
  onBeforeOpenAttachmentPicker?: (nextInput: string) => void | Promise<void>
  enableSlashCommands?: boolean
  currentAIId?: string | null
  /** Resolve a session id for a draft composer (first selection issues the seed). */
  ensureSessionId?: () => Promise<string | null>
  tokenGrid?: TokenGridState | null
  tokenSession?: TokenSessionState | null
}

const resolveTokenUsagePercent = (tokenGrid: TokenGridState | null | undefined): number | null => {
  if (!tokenGrid || tokenGrid.metric !== 'prompt_occupancy') return null
  const activeGrid = tokenGrid.iteration_grid || tokenGrid.turn_grid || tokenGrid.grid || null
  if (!activeGrid) return null
  if (typeof activeGrid.usage_percent === 'number' && Number.isFinite(activeGrid.usage_percent)) {
    return Math.max(0, activeGrid.usage_percent)
  }
  const used = typeof activeGrid.used_tokens === 'number' ? activeGrid.used_tokens : 0
  const capacity = typeof activeGrid.capacity_tokens === 'number' ? activeGrid.capacity_tokens : null
  if (!capacity || capacity <= 0) return null
  return Math.max(0, (used / capacity) * 100)
}

const formatTokenBadgeValue = (value: number | null | undefined): string => {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return '–'
  if (value >= 1_000_000) {
    const compact = value >= 10_000_000 ? (value / 1_000_000).toFixed(0) : (value / 1_000_000).toFixed(1)
    return `${compact.replace(/\.0$/, '')}M`
  }
  if (value >= 1_000) {
    const compact = value >= 10_000 ? (value / 1_000).toFixed(0) : (value / 1_000).toFixed(1)
    return `${compact.replace(/\.0$/, '')}k`
  }
  return `${Math.round(value)}`
}

const formatTokenExactValue = (value: number | null | undefined): string => {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return '–'
  return Math.round(value).toLocaleString()
}

const formatTokenPercent = (value: number | null | undefined): string => {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '–'
  return `${value.toFixed(value >= 10 ? 0 : 1)}%`
}

const TOKEN_POPOVER_SEGMENT_META: Record<string, { labelKey: TranslationKey; className: string }> = {
  context: { labelKey: 'chat.tokens.context', className: 'token-hover-segment-dot--context' },
  tools: { labelKey: 'chat.tokens.systemTools', className: 'token-hover-segment-dot--tools' },
  input: { labelKey: 'chat.tokens.messages', className: 'token-hover-segment-dot--input' },
  output: { labelKey: 'chat.tokens.output', className: 'token-hover-segment-dot--output' },
  cached: { labelKey: 'chat.tokens.cache', className: 'token-hover-segment-dot--cached' },
  reasoning: { labelKey: 'chat.tokens.reasoning', className: 'token-hover-segment-dot--reasoning' },
}

function resolveTokenSegmentMeta(key: string): { labelKey?: TranslationKey; className: string } {
  return TOKEN_POPOVER_SEGMENT_META[key] || { className: 'token-hover-segment-dot--other' }
}

function TokenCompactHoverCard({
  tokenGrid,
  tokenSession,
  composerPreview,
}: {
  tokenGrid: TokenGridState | null | undefined
  tokenSession: TokenSessionState | null | undefined
  composerPreview: ComposerTokenPreview
}) {
  const { t } = useTranslation()
  const runtimeGrid = tokenGrid?.iteration_grid || tokenGrid?.turn_grid || tokenGrid?.grid || null

  const hasPromptOccupancy = tokenGrid?.metric === 'prompt_occupancy'
  const promptAccountingLabel = hasPromptOccupancy
    ? (composerPreview.exactness === 'provider_measured'
      ? t('chat.tokens.providerMeasuredInput')
      : (tokenGrid?.prompt_accounting
        ? t('chat.tokens.estimatedContext')
        : t('chat.tokens.contextEstimateProvenanceUnavailable')))
    : null
  const usagePercent = composerPreview.usagePercent ?? resolveTokenUsagePercent(tokenGrid)
  const runtimeUsed = runtimeGrid?.used_tokens ?? null
  const capacity = composerPreview.capacityTokens ?? runtimeGrid?.capacity_tokens ?? null
  const remaining = composerPreview.remainingTokens ?? runtimeGrid?.remaining_tokens ?? null
  const sessionTotal = tokenSession?.totals?.total_tokens ?? null
  const displayUsed = tokenGrid
    ? (hasPromptOccupancy ? composerPreview.usedTokens : runtimeUsed ?? 0)
    : (composerPreview.hasDraft ? composerPreview.usedTokens : sessionTotal ?? 0)
  const denominator = capacity && capacity > 0
    ? capacity
    : Math.max(displayUsed, sessionTotal ?? 0, 1)
  const meterPercent = hasPromptOccupancy
    ? (usagePercent ?? (denominator > 0 ? (displayUsed / denominator) * 100 : null))
    : null
  const normalizedMeterPercent = Math.max(0, Math.min(meterPercent ?? 0, 100))
  const sessionRunTotal = tokenSession?.run_totals?.total_tokens ?? 0
  const contextLabel = tokenGrid
    ? (hasPromptOccupancy ? (promptAccountingLabel || t('chat.tokens.contextWindow')) : t('chat.tokens.turnProviderUsage'))
    : t('chat.tokens.sessionLedger')
  const contextMeta = tokenGrid
    ? (hasPromptOccupancy && capacity
      ? `${formatTokenBadgeValue(displayUsed)} / ${formatTokenBadgeValue(capacity)}`
      : t('chat.tokens.providerTokenCount', { count: formatTokenBadgeValue(displayUsed) }))
    : (composerPreview.hasDraft
      ? t('chat.tokens.draftTokenCount', { count: formatTokenBadgeValue(displayUsed) })
      : t('chat.tokens.totalTokenCount', { count: formatTokenBadgeValue(sessionTotal) }))
  const tokenTotals = tokenGrid?.totals || tokenSession?.totals || null
  const inputTokens = tokenTotals?.input_tokens ?? 0
  const cachedTokens = tokenTotals?.cached_tokens ?? 0
  const cacheRate = inputTokens > 0
    ? (cachedTokens / inputTokens) * 100
    : null
  const toolSegmentTokens = tokenGrid?.segments.find((segment) => segment.key === 'tools' && segment.tokens > 0)?.tokens ?? null
  const toolFootprintLabel = tokenGrid?.tool_context_trace
    ? t('chat.tokens.breakdownCaptured')
    : (toolSegmentTokens !== null ? t('chat.tokens.segmentEstimate') : t('chat.tokens.noToolPayload'))
  const rawSegments = tokenGrid
    ? tokenGrid.segments
    : [
      { key: 'input', tokens: tokenSession?.totals.input_tokens ?? 0 },
      { key: 'output', tokens: tokenSession?.totals.output_tokens ?? 0 },
      { key: 'cached', tokens: tokenSession?.totals.cached_tokens ?? 0 },
      { key: 'reasoning', tokens: tokenSession?.totals.reasoning_tokens ?? 0 },
    ]
  const segments = rawSegments
    .filter((segment) => segment.tokens > 0)
    .slice(0, 6)
    .map((segment) => {
      const meta = resolveTokenSegmentMeta(segment.key)
      const percent = denominator > 0 ? (segment.tokens / denominator) * 100 : 0
      return {
        key: segment.key,
        label: meta.labelKey ? t(meta.labelKey) : segment.key || t('chat.tokens.other'),
        className: meta.className,
        tokens: segment.tokens,
        percent: Math.max(0, Math.min(percent, 100)),
      }
    })

  return (
    <div className="token-hover-card" aria-label={t('chat.tokens.hoverSummary')}>
      <div className="token-hover-card__topline">
        <div className="min-w-0">
          <div className="token-hover-card__title">{contextLabel}</div>
          <div className="token-hover-card__meta" title={contextMeta}>{contextMeta}</div>
        </div>
        <span className="token-hover-card__badge">
          {composerPreview.hasDraft && hasPromptOccupancy
            ? t('chat.tokens.liveEstimate')
            : (tokenGrid ? (hasPromptOccupancy ? (promptAccountingLabel || t('chat.tokens.runtime')) : t('chat.tokens.usage')) : (composerPreview.hasDraft ? t('chat.tokens.draft') : t('chat.tokens.session')))}
        </span>
      </div>
      {composerPreview.hasDraft && (
        <div className="token-hover-card__draft" aria-label={t('chat.tokens.liveDraftEstimate')}>
          <span>{t('chat.tokens.draftAdded', { count: formatTokenExactValue(composerPreview.draftTokens) })}</span>
          <span>{t('chat.tokens.updatesWhileTyping')}</span>
        </div>
      )}


      <div className="token-hover-meter" aria-hidden="true">
        <span className="token-hover-meter__fill" style={{ width: `${normalizedMeterPercent}%` }} />
      </div>

      <div className="token-hover-card__headline">
        <span>{formatTokenExactValue(displayUsed)}</span>
        <span>{capacity ? t('chat.tokens.usedPercent', { percent: formatTokenPercent(meterPercent) }) : t('chat.tokens.tokens')}</span>
      </div>

      <div className="token-hover-rows" aria-label={t('chat.tokens.breakdown')}>
        {segments.map((segment) => (
          <div key={`${segment.key}-${segment.tokens}`} className="token-hover-row">
            <span className={`token-hover-segment-dot ${segment.className}`} aria-hidden="true" />
            <span className="token-hover-row__label">{segment.label}</span>
            <span className="token-hover-row__value">{formatTokenPercent(segment.percent)}</span>
          </div>
        ))}
      </div>

      <div className="token-hover-card__divider" />

      <div className="token-hover-kpis">
        <div className="token-hover-kpi">
          <span>{t('chat.tokens.cacheHitEstimate')}</span>
          <strong>{cacheRate === null ? '–' : formatTokenPercent(cacheRate)}</strong>
        </div>
        <div className="token-hover-kpi">
          <span>{tokenGrid ? (hasPromptOccupancy ? t('chat.tokens.remainingBudget') : t('chat.tokens.usageScope')) : t('chat.tokens.currentRun')}</span>
          <strong>{tokenGrid ? (hasPromptOccupancy ? formatTokenBadgeValue(remaining) : t('chat.tokens.currentTurn')) : formatTokenBadgeValue(sessionRunTotal)}</strong>
        </div>
        <div className="token-hover-kpi">
          <span>{t('chat.tokens.toolContext')}</span>
          <strong>{toolFootprintLabel}</strong>
        </div>
      </div>

      <div className="token-hover-card__hint">{t('chat.tokens.detailsHint')}</div>
    </div>
  )
}

interface TokenPopoverPosition {
  left: number
  top: number
  width: number
  placement: 'top' | 'bottom'
}

/**
 * 채팅 Input 영역 컴포넌트
 */
function ChatInput({
  input,
  setInput,
  inputScopeKey,
  sessionId = null,
  attachments,
  setAttachments,
  liveViewportAttachment = null,
  onToggleLiveViewportAttachment,
  canStop = false,
  interruptMode,
  toggleInterruptMode,
  onSend,
  onStop,
  surfaceMode = 'default',
  // 음성 모드 props
  voiceMode = false,
  isListening = false,
  isProcessing = false,
  isSpeaking = false,
  isVoiceSupported = true,
  onToggleVoiceMode,
  onToggleListening,
  onStopAudio,
  onBeforeOpenAttachmentPicker,
  enableSlashCommands = false,
  currentAIId = null,
  ensureSessionId,
  tokenGrid = null,
  tokenSession = null,
}: ChatInputProps) {
  const { t } = useTranslation()
  const executionController = useSessionExecutionController(sessionId, currentAIId, {
    ensureSessionId,
  })
  const showExecutionControls = Boolean(currentAIId)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const imageInputRef = useRef<HTMLInputElement>(null)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const composerShellRef = useRef<HTMLDivElement>(null)
  const tokenCompactTriggerRef = useRef<HTMLButtonElement>(null)
  const tokenPopoverCloseTimerRef = useRef<number | null>(null)
  const slashPaletteRef = useRef<HTMLDivElement>(null)
  const plusMenuRef = useRef<HTMLDivElement>(null)
  const plusTriggerRef = useRef<HTMLButtonElement>(null)
  const autosizeFrameRef = useRef<number | null>(null)
  const lastObservedComposerWidthRef = useRef<number | null>(null)
  const suppressNextBlurCommitRef = useRef(false)

  const [inputFocused, setInputFocused] = useState(false)
  const [plusMenuOpen, setPlusMenuOpen] = useState(false)
  const [slashPaletteDismissed, setSlashPaletteDismissed] = useState(false)
  const [highlightedSlashIndex, setHighlightedSlashIndex] = useState(0)
  const [tokenPopoverOpen, setTokenPopoverOpen] = useState(false)
  const [tokenPopoverPosition, setTokenPopoverPosition] = useState<TokenPopoverPosition | null>(null)
  const [tokenDetailsOpen, setTokenDetailsOpen] = useState(false)
  const [pendingSubmitText, setPendingSubmitText] = useState<string | null>(null)
  const submitDispatchLockRef = useRef(false)
  const pendingSubmitCancelRef = useRef<(() => void) | null>(null)
  const latestBufferedValueRef = useRef(input)
  const slashCommands = useMemo(() => getSlashCommandRegistry(), [])
  const {
    bufferedValue,
    setBufferedValue,
    clearBufferedValue,
    flushBufferedValue,
    cancelPendingCommit,
    beginComposition,
    endComposition,
  } = useBufferedControlledInput({
    value: input,
    onCommit: setInput,
    debounceMs: 30,
    scopeKey: inputScopeKey,
  })

  useEffect(() => {
    latestBufferedValueRef.current = bufferedValue
  }, [bufferedValue])

  const slashQuery = useMemo(
    () => (enableSlashCommands ? extractSlashSearchQuery(bufferedValue) : null),
    [bufferedValue, enableSlashCommands]
  )

  const filteredSlashCommands = useMemo(
    () => (slashQuery === null ? [] : filterSlashCommands(slashCommands, slashQuery)),
    [slashCommands, slashQuery]
  )

  const showSlashPalette = Boolean(
    enableSlashCommands &&
    inputFocused &&
    slashQuery !== null &&
    !slashPaletteDismissed &&
    filteredSlashCommands.length > 0
  )

  const focusTextarea = useCallback(() => {
    const target = textareaRef.current
    if (!target) return
    target.focus({ preventScroll: true })
    const cursor = target.value.length
    target.setSelectionRange(cursor, cursor)
  }, [])

  const scheduleTextareaFocus = useCallback((options?: { onlyIfNotFocused?: boolean }) => {
    const { onlyIfNotFocused = false } = options || {}
    requestAnimationFrame(() => {
      const target = textareaRef.current
      if (!target) return
      if (onlyIfNotFocused && target.ownerDocument?.activeElement === target) return
      focusTextarea()
    })
  }, [focusTextarea])

  const scheduleAutosize = useCallback(() => {
    if (autosizeFrameRef.current !== null) {
      cancelAnimationFrame(autosizeFrameRef.current)
    }

    autosizeFrameRef.current = requestAnimationFrame(() => {
      autosizeFrameRef.current = null
      const textarea = textareaRef.current
      if (!textarea) return

      textarea.style.height = 'auto'
      const nextHeight = Math.max(44, Math.min(textarea.scrollHeight, 200))
      const nextHeightPx = `${nextHeight}px`

      if (textarea.style.height !== nextHeightPx) {
        textarea.style.height = nextHeightPx
      }
    })
  }, [])

  useLayoutEffect(() => {
    scheduleAutosize()
  }, [
    attachments.length,
    bufferedValue,
    liveViewportAttachment,
    scheduleAutosize,
    showSlashPalette,
  ])

  useEffect(() => {
    if (typeof ResizeObserver === 'undefined') return
    const shell = composerShellRef.current
    if (!shell) return

    lastObservedComposerWidthRef.current = Math.round(shell.getBoundingClientRect().width)

    const observer = new ResizeObserver((entries) => {
      const entry = entries[0]
      const observedBox = Array.isArray(entry?.borderBoxSize)
        ? entry.borderBoxSize[0]
        : entry?.borderBoxSize
      const nextWidth = Math.round(
        (typeof observedBox?.inlineSize === 'number'
          ? observedBox.inlineSize
          : entry?.contentRect?.width)
          ?? shell.getBoundingClientRect().width
      )

      if (lastObservedComposerWidthRef.current === nextWidth) {
        return
      }

      lastObservedComposerWidthRef.current = nextWidth
      scheduleAutosize()
    })
    observer.observe(shell)
    return () => observer.disconnect()
  }, [scheduleAutosize])

  useEffect(() => {
    return () => {
      if (autosizeFrameRef.current !== null) {
        cancelAnimationFrame(autosizeFrameRef.current)
        autosizeFrameRef.current = null
      }
      lastObservedComposerWidthRef.current = null
      if (tokenPopoverCloseTimerRef.current !== null) {
        window.clearTimeout(tokenPopoverCloseTimerRef.current)
        tokenPopoverCloseTimerRef.current = null
      }
    }
  }, [])

  useEffect(() => {
    if (typeof window === 'undefined') return
    const onFocusRequested = () => focusTextarea()
    window.addEventListener(CHAT_INPUT_FOCUS_EVENT, onFocusRequested)
    return () => {
      window.removeEventListener(CHAT_INPUT_FOCUS_EVENT, onFocusRequested)
    }
  }, [focusTextarea])

  const handleChange = (e: ChangeEvent<HTMLTextAreaElement>) => {
    const val = e.target.value
    setSlashPaletteDismissed(false)
    setBufferedValue(val)
  }

  const suppressUpcomingBlurCommit = useCallback(() => {
    suppressNextBlurCommitRef.current = true
    window.setTimeout(() => {
      suppressNextBlurCommitRef.current = false
    }, 0)
  }, [])

  useEffect(() => {
    setHighlightedSlashIndex(0)
  }, [slashQuery])

  useEffect(() => {
    if (!showSlashPalette) return
    const activeOption = slashPaletteRef.current?.querySelector<HTMLElement>(
      `[data-slash-index="${highlightedSlashIndex}"]`
    )
    if (activeOption && typeof activeOption.scrollIntoView === 'function') {
      activeOption.scrollIntoView({ block: 'nearest' })
    }
  }, [highlightedSlashIndex, showSlashPalette])

  const applySlashCommandSelection = useCallback(
    (command: SlashCommandDefinition) => {
      const nextValue = buildSlashCommandInput(command)
      setSlashPaletteDismissed(false)
      setBufferedValue(nextValue, { commit: true })
      scheduleTextareaFocus({ onlyIfNotFocused: true })
    },
    [scheduleTextareaFocus, setBufferedValue]
  )

  const enabledAttachmentCount = useMemo(() => {
    const enabledUploads = attachments.filter(
      (attachment) => !isViewportContextAttachment(attachment) && isAttachmentEnabled(attachment)
    ).length
    const enabledLiveViewport = liveViewportAttachment && isAttachmentEnabled(liveViewportAttachment) ? 1 : 0
    return enabledUploads + enabledLiveViewport
  }, [attachments, liveViewportAttachment])

  useEffect(() => {
    return () => {
      if (pendingSubmitCancelRef.current) {
        pendingSubmitCancelRef.current()
        pendingSubmitCancelRef.current = null
      }
      submitDispatchLockRef.current = false
      setPendingSubmitText(null)
    }
  }, [])

  const submitCurrentInput = useCallback(() => {
    const hasSendableInput = bufferedValue.trim().length > 0 || enabledAttachmentCount > 0
    const hasBlockingAttachmentPreparation = attachments.some((attachment) => (
      !isViewportContextAttachment(attachment)
      && isAttachmentEnabled(attachment)
      && (
        isReferenceUploadBlocking(attachment)
        || isAttachmentTransportMaterializationBlocking(attachment)
      )
    ))
    if (
      !hasSendableInput ||
      hasBlockingAttachmentPreparation ||
      submitDispatchLockRef.current ||
      (pendingSubmitText !== null && bufferedValue === pendingSubmitText)
    ) return

    const textToSend = bufferedValue

    submitDispatchLockRef.current = true
    setPendingSubmitText(textToSend)
    cancelPendingCommit()

    pendingSubmitCancelRef.current?.()
    pendingSubmitCancelRef.current = scheduleAfterNextPaint(() => {
      pendingSubmitCancelRef.current = null
      void Promise.resolve()
        .then(() => onSend(textToSend))
        .then(() => {
          if (latestBufferedValueRef.current === textToSend) {
            clearBufferedValue()
            setInput('')
          }
        })
        .catch((error) => {
          console.error('[ChatInput] Failed to send message:', error)
        })
        .finally(() => {
          setPendingSubmitText((current) => (current === textToSend ? null : current))
        })
      queueMicrotask(() => {
        submitDispatchLockRef.current = false
      })
    })
  }, [attachments, bufferedValue, cancelPendingCommit, clearBufferedValue, enabledAttachmentCount, onSend, pendingSubmitText, setInput])

  // Attach file 핸들러
  const handleFileSelect = async (e: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || [])

    try {
      if (files.length === 0) return

      await appendLocalAttachmentsFromFiles({
        files,
        materializeForTransport: true,
        uploadToReference: (file) => apiClient.uploadConversationAttachment(file, {
          sessionId,
          temporary: true,
        }),
        appendAttachment: (attachment) => {
          setAttachments((prev) => [...prev, attachment])
        },
        updateAttachment: (attachment) => {
          setAttachments((prev) => mergeAttachmentUpdate(prev, attachment))
        },
      })
      scheduleTextareaFocus({ onlyIfNotFocused: true })
    } finally {
      clearTransientFilePickerIntent()
      e.target.value = '' // 같은 파일 다시 Select 가능하도록 Reset
    }
  }

  const openInputPicker = useCallback(async (inputRef: RefObject<HTMLInputElement | null>) => {
    if (!inputRef.current) return
    startWorkspaceInteractionFastPath()
    const nextInput = bufferedValue
    flushBufferedValue()
    if (nextInput !== input) {
      setInput(nextInput)
    }
    await Promise.resolve(onBeforeOpenAttachmentPicker?.(nextInput))
    startWorkspaceInteractionFastPath()
    markTransientFilePickerIntent()
    inputRef.current.click()
  }, [bufferedValue, flushBufferedValue, input, onBeforeOpenAttachmentPicker, setInput])

  const handlePlusMenuSelect = useCallback((inputRef: RefObject<HTMLInputElement | null>) => {
    setPlusMenuOpen(false)
    void openInputPicker(inputRef)
  }, [openInputPicker])

  const handlePlusMenuKeyDown = useCallback((event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault()
      setPlusMenuOpen(false)
      plusTriggerRef.current?.focus()
      return
    }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
    event.preventDefault()
    const items = Array.from(
      plusMenuRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]') || []
    )
    if (items.length === 0) return
    const activeIndex = items.findIndex((item) => item === document.activeElement)
    const delta = event.key === 'ArrowDown' ? 1 : -1
    const nextIndex = activeIndex < 0
      ? (delta > 0 ? 0 : items.length - 1)
      : (activeIndex + delta + items.length) % items.length
    items[nextIndex]?.focus()
  }, [])

  useEffect(() => {
    if (!plusMenuOpen) return
    const onDocumentPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null
      if (!target) return
      if (plusMenuRef.current?.contains(target)) return
      if (plusTriggerRef.current?.contains(target)) return
      setPlusMenuOpen(false)
    }
    document.addEventListener('pointerdown', onDocumentPointerDown, true)
    return () => document.removeEventListener('pointerdown', onDocumentPointerDown, true)
  }, [plusMenuOpen])

  useEffect(() => {
    if (!plusMenuOpen) return
    const frame = requestAnimationFrame(() => {
      plusMenuRef.current?.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus()
    })
    return () => cancelAnimationFrame(frame)
  }, [plusMenuOpen])

  // Attachment 제거
  const removeAttachment = (index: number) => {
    setAttachments((prev) => prev.filter((_, i) => i !== index))
    scheduleTextareaFocus({ onlyIfNotFocused: true })
  }

  // 이미지 붙여넣기 처리
  const handlePaste = async (e: ClipboardEvent<HTMLTextAreaElement>) => {
    const items = e.clipboardData?.items || []
    const imageFiles: File[] = []

    for (const item of items) {
      if (item.type.startsWith('image/')) {
        const file = item.getAsFile()
        if (file) imageFiles.push(file)
      }
    }

    if (imageFiles.length > 0) {
      e.preventDefault() // 이미지가 있으면 기본 붙여넣기 방지

      await appendLocalAttachmentsFromFiles({
        files: imageFiles,
        materializeForTransport: true,
        uploadToReference: (file) => apiClient.uploadConversationAttachment(file, {
          sessionId,
          temporary: true,
        }),
        appendAttachment: (attachment) => {
          setAttachments((prev) => [...prev, attachment])
        },
        updateAttachment: (attachment) => {
          setAttachments((prev) => mergeAttachmentUpdate(prev, attachment))
        },
      })
      scheduleTextareaFocus({ onlyIfNotFocused: true })
    }
  }

  // Enter 키 처리
  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    // IME 조합 중 Enter/Tab 처리로 입력이 깨지는 케이스를 런타임 편차까지 포함해 차단한다.
    if (isImeComposing(e)) return

    if (showSlashPalette) {
      if (e.key === 'ArrowDown') {
        e.preventDefault()
        setHighlightedSlashIndex((prev) =>
          getNextSlashHighlightIndex(prev, 'down', filteredSlashCommands.length)
        )
        return
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault()
        setHighlightedSlashIndex((prev) =>
          getNextSlashHighlightIndex(prev, 'up', filteredSlashCommands.length)
        )
        return
      }
      if ((e.key === 'Enter' && !e.shiftKey) || e.key === 'Tab') {
        e.preventDefault()
        const selected =
          filteredSlashCommands[highlightedSlashIndex] || filteredSlashCommands[0]
        const normalizedInput = bufferedValue.trim().toLowerCase()
        const exactNames = selected
          ? [
              `/${String(selected.name || '').trim().toLowerCase()}`,
              ...((Array.isArray(selected.aliases) ? selected.aliases : [])
                .map((alias) => `/${String(alias || '').trim().toLowerCase()}`)
                .filter(Boolean)),
            ]
          : []
        const isExactCommandInput = Boolean(
          e.key === 'Enter' &&
            !e.shiftKey &&
            selected &&
            exactNames.includes(normalizedInput)
        )

        if (isExactCommandInput) {
          submitCurrentInput()
          return
        }
        if (selected) {
          applySlashCommandSelection(selected)
        }
        return
      }
      if (e.key === 'Escape') {
        e.preventDefault()
        setSlashPaletteDismissed(true)
        return
      }
    }

    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      submitCurrentInput()
    }
  }

  // Send 버튼 핸들러 (마우스 클릭용)
  const handleSendClick = () => {
    submitCurrentInput()
  }

  const hasBlockingReferenceAttachment = attachments.some((attachment) => (
    !isViewportContextAttachment(attachment)
    && isAttachmentEnabled(attachment)
    && isReferenceUploadBlocking(attachment)
  ))
  const hasBlockingTransportMaterialization = attachments.some((attachment) => (
    !isViewportContextAttachment(attachment)
    && isAttachmentEnabled(attachment)
    && isAttachmentTransportMaterializationBlocking(attachment)
  ))
  const isCurrentInputPendingSubmit = pendingSubmitText !== null && bufferedValue === pendingSubmitText
  const canSend = !isCurrentInputPendingSubmit && !hasBlockingReferenceAttachment && !hasBlockingTransportMaterialization && (bufferedValue.trim().length > 0 || enabledAttachmentCount > 0)
  const isRunning = canStop || isProcessing
  const [synchronizedDraftPreview, setSynchronizedDraftPreview] = useState<{
    draftTokens: number
    exactness: 'tokenizer' | 'heuristic'
  } | null>(null)

  useEffect(() => {
    const aiId = typeof currentAIId === 'string' ? currentAIId.trim() : ''
    const enabledAttachments = attachments.filter((attachment) => isAttachmentEnabled(attachment))
    const hasDraftPayload = bufferedValue.length > 0 || enabledAttachments.length > 0 || Boolean(liveViewportAttachment && isAttachmentEnabled(liveViewportAttachment))
    if (!aiId || !hasDraftPayload) {
      setSynchronizedDraftPreview(null)
      return
    }

    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      const previewAttachments = [
        ...enabledAttachments.filter((attachment) => !isViewportContextAttachment(attachment)),
      ].map((attachment) => {
        const { local_file: _localFile, content_base64: _contentBase64, preview_url: _previewUrl, ...metadata } = attachment
        return metadata as Record<string, unknown>
      })
      const viewportSummaryAttachment = [
        ...enabledAttachments.filter((attachment) => isViewportContextAttachment(attachment)),
        ...(liveViewportAttachment && isAttachmentEnabled(liveViewportAttachment) ? [liveViewportAttachment] : []),
      ].find((attachment) => isViewportContextAttachment(attachment))
      const viewportSummary = viewportSummaryAttachment
        ? `Viewport context (${String(viewportSummaryAttachment.viewport_type || 'viewport')}): ${String(viewportSummaryAttachment.label || viewportSummaryAttachment.filename || 'active viewport')}`
        : null

      void apiClient.previewConversationTokens({
        ai_instance_id: aiId,
        user_message: bufferedValue,
        attachments: previewAttachments,
        viewport_summary: viewportSummary,
      }, controller.signal).then((preview) => {
        const next = {
          draftTokens: Math.max(0, Math.floor(preview.draft_tokens || 0)),
          exactness: preview.exactness,
        }
        setSynchronizedDraftPreview(next)
      }).catch((error) => {
        if (controller.signal.aborted) return
        console.debug('[ChatInput] Token preview sync unavailable; using local estimate.', error)
      })
    }, 180)

    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [attachments, bufferedValue, currentAIId, liveViewportAttachment])
  const visibleStripAttachments = useMemo(
    () => attachments
      .map((attachment, index) => ({ attachment, index }))
      .filter(({ attachment }) => !isViewportContextAttachment(attachment)),
    [attachments]
  )
  const composerTokenPreview = useMemo(
    () => buildComposerTokenPreview({
      input: bufferedValue,
      attachments,
      liveViewportAttachment,
      tokenGrid,
      synchronizedDraftTokens: synchronizedDraftPreview?.draftTokens ?? null,
      synchronizedExactness: synchronizedDraftPreview?.exactness ?? null,
    }),
    [attachments, bufferedValue, liveViewportAttachment, synchronizedDraftPreview, tokenGrid]
  )
  const tokenUsagePercent = composerTokenPreview.usagePercent ?? resolveTokenUsagePercent(tokenGrid)

  const tokenGridHasPromptOccupancy = tokenGrid?.metric === 'prompt_occupancy'
  const tokenPromptAccountingLabel = tokenGridHasPromptOccupancy
    ? (composerTokenPreview.exactness === 'provider_measured'
      ? t('chat.tokens.providerMeasuredInput')
      : (tokenGrid?.prompt_accounting
        ? t('chat.tokens.estimatedContext')
        : t('chat.tokens.contextEstimateProvenanceUnavailable')))
    : null
  const tokenRuntimeGrid = tokenGrid?.iteration_grid || tokenGrid?.turn_grid || tokenGrid?.grid || null
  const tokenSessionTotal = tokenSession?.totals?.total_tokens ?? null
  const tokenPrimaryUsed = tokenGrid
    ? (tokenGridHasPromptOccupancy ? composerTokenPreview.usedTokens : tokenRuntimeGrid?.used_tokens ?? 0)
    : (composerTokenPreview.hasDraft ? composerTokenPreview.usedTokens : tokenSessionTotal ?? 0)
  const tokenToolSegmentTokens = tokenGrid?.segments.find((segment) => segment.key === 'tools' && segment.tokens > 0)?.tokens ?? null
  const tokenToolFootprintStatus = tokenGrid?.tool_context_trace
    ? t('chat.tokens.footprintAvailable')
    : (tokenToolSegmentTokens !== null ? t('chat.tokens.breakdownUnavailable') : t('chat.tokens.noToolContext'))
  const tokenUsageLabel = tokenUsagePercent === null
    ? t('chat.tokens.count', { count: formatTokenBadgeValue(tokenPrimaryUsed) })
    : t('chat.tokens.contextPercent', { percent: tokenUsagePercent.toFixed(1) })
  const tokenUsageDisplayValue = tokenUsagePercent !== null
    ? `${Math.round(tokenUsagePercent)}`
    : formatTokenBadgeValue(tokenPrimaryUsed)
  const tokenUsageSurfaceLabel = tokenGrid
    ? (tokenGridHasPromptOccupancy
      ? (tokenPromptAccountingLabel || t('chat.tokens.runtimeContextTokens'))
      : t('chat.tokens.turnProviderUsage'))
    : (composerTokenPreview.hasDraft ? t('chat.tokens.liveDraftEstimate') : t('chat.tokens.sessionTokenLedger'))
  const tokenUsageTone = tokenUsagePercent === null
    ? 'neutral'
    : tokenUsagePercent >= 85
      ? 'danger'
      : tokenUsagePercent >= 65
        ? 'warn'
        : 'ok'
  const showTokenCompactIndicator = Boolean(tokenGrid || tokenSession || composerTokenPreview.hasDraft)
  const tokenUsageRingPercent = Math.max(0, Math.min(tokenUsagePercent ?? 0, 100))
  const tokenCompactPopoverId = useId()
  const tokenDetailsModalId = `${tokenCompactPopoverId}-modal`
  const tokenCompactPopoverStyle = tokenPopoverPosition
    ? ({
        left: `${tokenPopoverPosition.left}px`,
        top: `${tokenPopoverPosition.top}px`,
        width: `${tokenPopoverPosition.width}px`,
      } as CSSProperties)
    : undefined
  const updateTokenPopoverPosition = useCallback(() => {
    if (typeof window === 'undefined') return
    const trigger = tokenCompactTriggerRef.current
    if (!trigger) return
    const rect = trigger.getBoundingClientRect()
    const viewportWidth = window.innerWidth || document.documentElement.clientWidth || 0
    const viewportHeight = window.innerHeight || document.documentElement.clientHeight || 0
    const width = Math.min(360, Math.max(280, viewportWidth - 24))
    const left = Math.max(12, Math.min(rect.left + (rect.width / 2) - (width / 2), viewportWidth - width - 12))
    const topPreferred = rect.top - 12
    const placement: TokenPopoverPosition['placement'] = topPreferred > 260 ? 'top' : 'bottom'
    const top = placement === 'top'
      ? Math.max(12, topPreferred)
      : Math.min(rect.bottom + 12, Math.max(12, viewportHeight - 260))
    setTokenPopoverPosition({ left, top, width, placement })
  }, [])
  const openTokenPopover = useCallback(() => {
    if (tokenPopoverCloseTimerRef.current !== null) {
      window.clearTimeout(tokenPopoverCloseTimerRef.current)
      tokenPopoverCloseTimerRef.current = null
    }
    updateTokenPopoverPosition()
    setTokenPopoverOpen(true)
  }, [updateTokenPopoverPosition])
  const closeTokenPopover = useCallback(() => {
    if (tokenPopoverCloseTimerRef.current !== null) {
      window.clearTimeout(tokenPopoverCloseTimerRef.current)
    }
    tokenPopoverCloseTimerRef.current = window.setTimeout(() => {
      tokenPopoverCloseTimerRef.current = null
      setTokenPopoverOpen(false)
    }, 120)
  }, [])
  useEffect(() => {
    if (!tokenPopoverOpen) return
    updateTokenPopoverPosition()
    window.addEventListener('resize', updateTokenPopoverPosition)
    window.addEventListener('scroll', updateTokenPopoverPosition, true)
    return () => {
      window.removeEventListener('resize', updateTokenPopoverPosition)
      window.removeEventListener('scroll', updateTokenPopoverPosition, true)
    }
  }, [tokenPopoverOpen, updateTokenPopoverPosition])
  useEffect(() => {
    if (showTokenCompactIndicator) return
    setTokenPopoverOpen(false)
    setTokenDetailsOpen(false)
  }, [showTokenCompactIndicator])
  const isPanelSurface = surfaceMode === 'panel'
  const isFullSurface = surfaceMode === 'full'

  return (
    <div className={clsx(
      'chat-panel-input-root',
      isPanelSurface
        ? 'px-4 pb-4 pt-3'
        : isFullSurface
          ? 'w-full p-0'
          : 'p-4'
    )}>
      <div className="chat-panel-input-frame relative">
        {showSlashPalette && (
          <div
            ref={slashPaletteRef}
            className="chat-slash-palette"
            role="listbox"
            aria-label={t('chatInput.slashCommands')}
            onMouseDown={(event) => event.preventDefault()}
          >
            <div className="chat-slash-palette__header">
              <span>{t('chatInput.slashCommands')}</span>
              <span className="chat-slash-palette__hint">↑↓ select · Enter apply</span>
            </div>
            <div className="chat-slash-palette__list">
              {filteredSlashCommands.map((command, idx) => {
                const active = idx === highlightedSlashIndex
                const aliases = Array.isArray(command.aliases) && command.aliases.length > 0
                  ? command.aliases.map((alias) => `/${alias}`).join(', ')
                  : null
                return (
                  <button
                    key={command.name}
                    type="button"
                    role="option"
                    aria-selected={active}
                    data-slash-index={idx}
                    onMouseDown={(event) => {
                      event.preventDefault()
                      applySlashCommandSelection(command)
                    }}
                    className={clsx('chat-slash-option', active && 'chat-slash-option--active')}
                  >
                    <div className="chat-slash-option__top">
                      <span className="chat-slash-option__usage">{command.usage}</span>
                      <span className="chat-slash-option__summary">{command.summary}</span>
                    </div>
                    {aliases && (
                      <div className="chat-slash-option__aliases">
                        aliases: {aliases}
                      </div>
                    )}
                  </button>
                )
              })}
            </div>
          </div>
        )}
        {plusMenuOpen && (
          <div
            ref={plusMenuRef}
            className="chat-plus-menu"
            role="menu"
            aria-label={t('chatInput.addContent')}
            onKeyDown={handlePlusMenuKeyDown}
          >
            <button
              type="button"
              role="menuitem"
              className="chat-plus-menu__item"
              onClick={() => handlePlusMenuSelect(fileInputRef)}
            >
              <Paperclip size={15} aria-hidden="true" />
              <span>{t('chatInput.attachFile')}</span>
            </button>
            <button
              type="button"
              role="menuitem"
              className="chat-plus-menu__item"
              onClick={() => handlePlusMenuSelect(imageInputRef)}
            >
              <Image size={15} aria-hidden="true" />
              <span>{t('chatInput.attachImage')}</span>
            </button>
          </div>
        )}
        <div
          ref={composerShellRef}
          className={clsx(
            'chat-composer-shell relative rounded-3xl transition-[border-color,box-shadow,background-color]',
            isFullSurface ? 'chat-composer-shell--full' : 'chat-composer-shell--panel'
          )}
        >
          {(visibleStripAttachments.length > 0 || liveViewportAttachment) && (
            <ComposerAttachmentStrip
              items={visibleStripAttachments}
              liveViewportAttachment={liveViewportAttachment}
              onRemoveAttachment={removeAttachment}
              className="chat-input-attachment-strip--embedded"
            />
          )}

          {liveViewportAttachment ? (
            <div className="chat-composer-context-chips">
              <ViewportAttachmentChip
                attachment={liveViewportAttachment}
                onToggle={onToggleLiveViewportAttachment}
              />
            </div>
          ) : null}

          <textarea
            ref={textareaRef}
            value={bufferedValue}
            onChange={handleChange}
            onKeyDown={handleKeyDown}
            onPaste={handlePaste}
            onCompositionStart={beginComposition}
            onCompositionEnd={(event) => endComposition(event.currentTarget.value)}
            onFocus={() => setInputFocused(true)}
            onBlur={() => {
              setInputFocused(false)
              if (suppressNextBlurCommitRef.current) {
                suppressNextBlurCommitRef.current = false
                return
              }
              flushBufferedValue()
            }}
            placeholder={enableSlashCommands ? t('chatInput.placeholderSlashHint') : t('chatInput.placeholder')}
            rows={1}
            className="chat-composer-input-element chat-composer-textarea w-full px-4 py-3 text-sm text-ide-text placeholder-ide-muted resize-none max-h-[144px] overflow-y-auto"
            style={{
              minHeight: '44px',
            }}
          />
          <div
            className="chat-input-toolbar flex items-center gap-2.5 px-3 pb-2.5"
            onPointerDownCapture={suppressUpcomingBlurCommit}
          >
            <div className="chat-input-toolbar-left flex shrink-0 items-center gap-1">
            {/* Attach pickers — hidden inputs stay mounted so picker refs survive menu open/close */}
            <input
              ref={fileInputRef}
              type="file"
              multiple
              className="hidden"
              onChange={handleFileSelect}
            />
            <input
              ref={imageInputRef}
              type="file"
              multiple
              accept="image/*"
              className="hidden"
              onChange={handleFileSelect}
            />
            <IconButton
              ref={plusTriggerRef}
              icon={<Plus size={16} />}
              size="sm"
              active={plusMenuOpen}
              onClick={() => setPlusMenuOpen((open) => !open)}
              title={t('chatInput.addContent')}
              aria-haspopup="menu"
              aria-expanded={plusMenuOpen}
            />
            {showExecutionControls ? <SessionApprovalModeControl controller={executionController} /> : null}
          </div>
          {showTokenCompactIndicator && tokenPopoverOpen && tokenCompactPopoverStyle && typeof document !== 'undefined' && createPortal(
            <div
              id={tokenCompactPopoverId}
              className={clsx(
                'chat-token-compact-popover chat-token-compact-popover--portal',
                tokenPopoverPosition?.placement === 'bottom' && 'chat-token-compact-popover--below'
              )}
              role="dialog"
              aria-label={t('chat.tokens.usageSummary')}
              style={tokenCompactPopoverStyle}
              onPointerEnter={openTokenPopover}
              onPointerLeave={closeTokenPopover}
            >
              <TokenCompactHoverCard
                tokenGrid={tokenGrid}
                tokenSession={tokenSession}
                composerPreview={composerTokenPreview}
              />
            </div>,
            document.body
          )}

          {showTokenCompactIndicator && (
            <Modal
              open={tokenDetailsOpen}
              onClose={() => setTokenDetailsOpen(false)}
              size="2xl"
              blur
              className="chat-token-details-modal"
              aria-label={t('chat.tokens.usageDetails')}
              aria-describedby={tokenDetailsModalId}
            >
              <ModalHeader
                title={t('chat.tokens.usageDetails')}
                subtitle={t('chat.tokens.detailsSubtitle')}
                icon={<Gauge size={20} />}
                onClose={() => setTokenDetailsOpen(false)}
              />
              <ModalBody id={tokenDetailsModalId} className="chat-token-details-modal__body">
                <div className="token-details-summary mb-3 grid gap-2 text-xs text-ide-muted sm:grid-cols-3">
                  <div className="token-details-summary-card rounded-lg border border-ide-border/70 px-3 py-2">
                    <div className="token-details-summary-card__label uppercase tracking-[0.16em]">
                      {tokenGrid
                        ? (tokenGridHasPromptOccupancy ? (tokenPromptAccountingLabel || t('chat.tokens.runtime')) : t('chat.tokens.turnUsage'))
                        : t('chat.tokens.draft')}
                    </div>
                    <div className="mt-1 text-sm font-semibold text-ide-text">
                      {tokenRuntimeGrid || composerTokenPreview.hasDraft
                        ? t('chat.tokens.count', { count: formatTokenBadgeValue(tokenPrimaryUsed) })
                        : t('chat.tokens.noData')}
                    </div>
                    {composerTokenPreview.hasDraft && (
                      <div className="mt-0.5 text-[10px] text-ide-muted">
                        {tokenGridHasPromptOccupancy
                          ? t('chat.tokens.runtimeAndDraft', { runtime: formatTokenBadgeValue(composerTokenPreview.baseTokens), draft: formatTokenBadgeValue(composerTokenPreview.draftTokens) })
                          : t('chat.tokens.draftTrackedSeparately', { count: formatTokenBadgeValue(composerTokenPreview.draftTokens) })}
                      </div>
                    )}
                  </div>
                  <div className="token-details-summary-card rounded-lg border border-ide-border/70 px-3 py-2">
                    <div className="token-details-summary-card__label uppercase tracking-[0.16em]">{t('chat.tokens.session')}</div>
                    <div className="mt-1 text-sm font-semibold text-ide-text">
                      {tokenSessionTotal ? t('chat.tokens.count', { count: formatTokenBadgeValue(tokenSessionTotal) }) : t('chat.tokens.noSessionLedger')}
                    </div>
                  </div>
                  <div className="token-details-summary-card rounded-lg border border-ide-border/70 px-3 py-2">
                    <div className="token-details-summary-card__label uppercase tracking-[0.16em]">{t('chat.tokens.tools')}</div>
                    <div className="mt-1 text-sm font-semibold text-ide-text" title={tokenToolSegmentTokens !== null && !tokenGrid?.tool_context_trace ? t('chat.tokens.fallbackToolsHint') : undefined}>
                      {tokenToolFootprintStatus}
                    </div>
                  </div>
                </div>
                {tokenGrid || tokenSession ? (
                  <TokenGridIndicator
                    tokenGrid={tokenGrid}
                    tokenSession={tokenSession}
                    defaultCollapsed={false}
                    className="chat-token-details-grid"
                  />
                ) : (
                  <div className="rounded-xl border border-ide-border bg-ide-panel px-3 py-3 text-xs text-ide-muted">
                    Draft estimate updates from the current text and enabled attachments. Runtime occupancy will replace it when the provider emits the next token snapshot.
                  </div>
                )}
              </ModalBody>
            </Modal>
          )}

          <div className="chat-input-toolbar-right flex min-w-0 flex-1 items-center gap-1 justify-end">
            {showExecutionControls ? (
              <SessionModelEffortControls controller={executionController} />
            ) : null}
            {showTokenCompactIndicator && (
              <div
                className={clsx('chat-token-compact-group min-w-0', `chat-token-compact-group--${tokenUsageTone}`)}
                onPointerEnter={openTokenPopover}
                onPointerLeave={closeTokenPopover}
                onFocus={openTokenPopover}
                onBlur={closeTokenPopover}
              >
                <button
                  ref={tokenCompactTriggerRef}
                  type="button"
                  className="chat-token-compact-trigger"
                  title={`${tokenUsageSurfaceLabel} · ${tokenUsageLabel}`}
                  aria-label={`${tokenUsageSurfaceLabel}. ${tokenUsageLabel}. Show token usage details.`}
                  aria-haspopup="dialog"
                  aria-controls={tokenPopoverOpen ? tokenCompactPopoverId : tokenDetailsModalId}
                  aria-expanded={tokenDetailsOpen || tokenPopoverOpen}
                  onPointerEnter={openTokenPopover}
                  onPointerLeave={closeTokenPopover}
                  onFocus={openTokenPopover}
                  onBlur={closeTokenPopover}
                  onClick={() => {
                    if (tokenPopoverCloseTimerRef.current !== null) {
                      window.clearTimeout(tokenPopoverCloseTimerRef.current)
                      tokenPopoverCloseTimerRef.current = null
                    }
                    setTokenPopoverOpen(false)
                    setTokenDetailsOpen(true)
                  }}
                  style={{ ['--token-ring-percent' as string]: `${tokenUsageRingPercent}%` }}
                >
                  <span className="chat-token-compact-trigger__value">{tokenUsageDisplayValue}</span>
                  {tokenUsagePercent !== null && (
                    <span className="chat-token-compact-trigger__unit" aria-hidden="true">%</span>
                  )}
                </button>
              </div>
            )}

            {/* 음성 모드 토글 */}
            {onToggleVoiceMode && (
              <IconButton
                onClick={onToggleVoiceMode}
                icon={voiceMode ? <Volume2 size={16} /> : <Mic size={16} />}
                size="sm"
                className={clsx(
                  'chat-toolbar-voice-toggle',
                  voiceMode && 'text-ide-accent',
                  !isVoiceSupported && !voiceMode && 'text-amber-400 hover:text-amber-300'
                )}
                title={
                  !isVoiceSupported && !voiceMode
                    ? t('voicePanel.status.microphoneUnsupported')
                    : voiceMode
                      ? t('chatInput.turnOffVoiceMode')
                      : t('chatInput.turnOnVoiceMode')
                }
              />
            )}

            {/* Stop voice playback */}
            {isSpeaking && onStopAudio && (
              <IconButton
                onClick={onStopAudio}
                icon={<Volume2 size={16} />}
                size="sm"
                className="text-ide-error animate-pulse"
                title={t('chatInput.stopVoicePlayback')}
              />
            )}

            {/* 응답 중단 — 아이콘 스플릿. 모드는 캐럿이 전환하고 툴팁·aria-label이 알린다 */}
            {(canStop || isProcessing) && (
              <div className={clsx('chat-stop-split', interruptMode === 'cancel' && 'chat-stop-split--cancel')}>
                <button
                  type="button"
                  onClick={onStop}
                  className="chat-stop-split__main"
                  title={interruptMode === 'save' ? t('chatInput.stopResponseSave') : t('chatInput.cancelResponse')}
                  aria-label={interruptMode === 'save' ? t('chatInput.stopResponseSave') : t('chatInput.cancelResponse')}
                >
                  <Square size={11} fill="currentColor" aria-hidden="true" />
                </button>
                <button
                  type="button"
                  onClick={toggleInterruptMode}
                  className="chat-stop-split__caret"
                  title={t('chatInput.toggleStopMode')}
                  aria-label={t('chatInput.toggleStopMode')}
                >
                  <ChevronDown size={12} aria-hidden="true" />
                </button>
              </div>
            )}

            {/* 녹음/Send 버튼 */}
            {isListening ? (
              <button
                onClick={onToggleListening}
                className="p-2 rounded-lg bg-[var(--control-danger-bg)] text-[var(--control-danger-fg)] hover:bg-[var(--control-danger-bg-hover)] transition-all animate-pulse"
                title={t('chatInput.stopRecording')}
              >
                <MicOff size={16} />
              </button>
            ) : voiceMode && onToggleListening && isVoiceSupported ? (
              <button
                onClick={onToggleListening}
                className="p-2 rounded-lg bg-ide-accent text-ide-bg transition-all"
                title={
                  isSpeaking || isProcessing
                    ? t('voicePanel.actions.interruptAndSpeak')
                    : t('chatInput.startRecording')
                }
              >
                <Mic size={16} />
              </button>
            ) : (!isRunning || canSend) ? (
              <button
                type="button"
                onClick={handleSendClick}
                disabled={!canSend}
                className={clsx(
                  'chat-send-button',
                  canSend ? 'chat-send-button--ready text-ide-bg' : 'chat-send-button--disabled text-ide-muted'
                )}
                title={t('chat.send')}
              >
                <ArrowUp size={16} className="chat-send-button__icon" />
              </button>
            ) : null}
            </div>
          </div>

          {showTokenCompactIndicator && (tokenUsageTone === 'warn' || tokenUsageTone === 'danger') && (
            <span
              className={clsx('chat-composer-capline', `chat-composer-capline--${tokenUsageTone}`)}
              style={{ ['--capline-percent' as string]: `${tokenUsageRingPercent}%` }}
              aria-hidden="true"
            />
          )}
        </div>
      </div>
    </div>
  )
}

// memo로 감싸서 불필요한 리렌더링 방지
export default memo(ChatInput)

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { ChangeEvent, ClipboardEvent, KeyboardEvent, UIEvent } from 'react'
import { getActiveLineRange } from './liveMarkdownActiveRange'
import {
  applyMarkdownCompletion,
  buildLiveMarkdownAutocompleteState,
} from './liveMarkdownAutocomplete'
import { createLiveMarkdownFrameScheduler } from './liveMarkdownFrameScheduler'
import { MARKDOWN_LIVE_HISTORY_LIMIT, pushMarkdownHistorySnapshot } from './liveMarkdownHistory'
import { htmlToMarkdown, normalizeMarkdownPasteText } from './liveMarkdownPaste'
import { createLiveMarkdownPointerHandlers } from './liveMarkdownPointerHandlers'
import type { LiveMarkdownOverlayPointerSelection } from './liveMarkdownPointerSelectionState'
import { buildMarkdownLivePreviewLines } from './liveMarkdownProjection'
import {
  applyMarkdownWrap,
  continueMarkdownStructure,
  handleMarkdownBackspace,
  handleMarkdownBracketKey,
  insertMarkdownText,
} from './liveMarkdownSourceTransforms'
import type {
  AutocompleteItem,
  AutocompleteState,
  LiveMarkdownEditorProps,
  LiveMarkdownViewportInsets,
  MarkdownHistorySnapshot,
  MarkdownHistoryState,
  MarkdownTextEditResult,
} from './liveMarkdownTypes'
import type { LiveMarkdownOverlayScrollMapping } from './liveMarkdownScrollGeometry'

export function useLiveMarkdownEditor({
  value,
  onChange,
  minHeight,
  documents,
  tags,
  onToggleMarkdownMode,
  overlayScrollMappingRef,
}: Pick<LiveMarkdownEditorProps, 'value' | 'onChange' | 'minHeight' | 'documents' | 'tags' | 'onToggleMarkdownMode'> & {
  overlayScrollMappingRef?: React.MutableRefObject<LiveMarkdownOverlayScrollMapping>
}) {
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const overlayInnerRef = useRef<HTMLDivElement>(null)
  const pendingSelectionRef = useRef<{ from: number; to: number } | null>(null)
  const overlayPointerSelectionRef = useRef<LiveMarkdownOverlayPointerSelection | null>(null)
  const composingRef = useRef(false)
  const latestScrollRef = useRef({ left: 0, top: 0 })
  const frameSchedulerRef = useRef<ReturnType<typeof createLiveMarkdownFrameScheduler> | null>(null)
  const historyRef = useRef<MarkdownHistoryState>({
    entries: [{ selection: { from: 0, to: 0 }, value }],
    index: 0,
  })
  const [selection, setSelection] = useState({ from: 0, to: 0 })
  const [isFocused, setIsFocused] = useState(false)
  const [isComposing, setIsComposing] = useState(false)
  const [compositionDraft, setCompositionDraft] = useState<string | null>(null)
  const [viewportInsets, setViewportInsets] = useState<LiveMarkdownViewportInsets>({ right: 0, bottom: 0 })
  const [autocomplete, setAutocomplete] = useState<AutocompleteState | null>(null)
  const [selectedAutocompleteIndex, setSelectedAutocompleteIndex] = useState(0)
  const editorValue = compositionDraft ?? value
  const useInteractionTextLayer = isComposing
  const liveRenderMode = useInteractionTextLayer ? 'interaction' : 'overlay'

  const activeLineRange = useMemo(
    () => getActiveLineRange(editorValue, selection.from, selection.to),
    [editorValue, selection.from, selection.to]
  )
  const previewLines = useMemo(
    () => buildMarkdownLivePreviewLines(
      editorValue,
      activeLineRange,
      selection.from === selection.to ? selection.from : null,
      selection.from === selection.to ? null : selection,
    ),
    [editorValue, activeLineRange, selection.from, selection.to]
  )

  // `nextScrollTopPx` is supplied when the geometry pass re-scrolled the
  // textarea to cancel a mapping change: the programmatic scroll event is
  // asynchronous, so the value is handed over directly to keep the transform
  // and its scroll source in one frame. The frame scheduler passes no argument.
  const applyOverlayScrollTransform = useCallback((nextScrollTopPx?: number) => {
    const overlayInner = overlayInnerRef.current
    if (!overlayInner) return
    if (typeof nextScrollTopPx === 'number' && Number.isFinite(nextScrollTopPx)) {
      latestScrollRef.current = { left: latestScrollRef.current.left, top: nextScrollTopPx }
    }
    const { left, top } = latestScrollRef.current
    // The overlay can be taller than the textarea source (reading-measure wrap,
    // markers, rendered blocks); the measured scale maps the textarea's scroll
    // range onto the overlay's so its true bottom stays reachable.
    const scale = overlayScrollMappingRef?.current.scale ?? 1
    overlayInner.style.transform = `translate(${-left}px, ${-(top * scale)}px)`
  }, [overlayScrollMappingRef])

  useEffect(() => {
    frameSchedulerRef.current = createLiveMarkdownFrameScheduler(applyOverlayScrollTransform)
    return () => {
      frameSchedulerRef.current?.cancel()
      frameSchedulerRef.current = null
    }
  }, [applyOverlayScrollTransform])

  const scheduleOverlayScrollSync = useCallback(() => {
    frameSchedulerRef.current?.schedule()
  }, [])

  const syncViewportInsets = useCallback(() => {
    const textarea = textareaRef.current
    if (!textarea) return

    latestScrollRef.current = {
      left: textarea.scrollLeft,
      top: textarea.scrollTop,
    }
    applyOverlayScrollTransform()

    const textareaStyle = window.getComputedStyle(textarea)
    const borderX = (Number.parseFloat(textareaStyle.borderLeftWidth) || 0) + (Number.parseFloat(textareaStyle.borderRightWidth) || 0)
    const borderY = (Number.parseFloat(textareaStyle.borderTopWidth) || 0) + (Number.parseFloat(textareaStyle.borderBottomWidth) || 0)

    const nextInsets = {
      right: Math.max(0, Math.round(textarea.offsetWidth - textarea.clientWidth - borderX)),
      bottom: Math.max(0, Math.round(textarea.offsetHeight - textarea.clientHeight - borderY)),
    }

    setViewportInsets((current) => (
      current.right === nextInsets.right && current.bottom === nextInsets.bottom
        ? current
        : nextInsets
    ))
  }, [applyOverlayScrollTransform])

  const viewportResizeSchedulerRef = useRef<ReturnType<typeof createLiveMarkdownFrameScheduler> | null>(null)
  useEffect(() => {
    viewportResizeSchedulerRef.current = createLiveMarkdownFrameScheduler(syncViewportInsets)
    return () => {
      viewportResizeSchedulerRef.current?.cancel()
      viewportResizeSchedulerRef.current = null
    }
  }, [syncViewportInsets])

  const scheduleViewportInsetsSync = useCallback(() => {
    viewportResizeSchedulerRef.current?.schedule()
  }, [])

  const syncSelectionFromTextarea = useCallback(() => {
    const textarea = textareaRef.current
    if (!textarea) return
    if (overlayPointerSelectionRef.current?.active) return
    setSelection({
      from: textarea.selectionStart,
      to: textarea.selectionEnd,
    })
  }, [])

  const pushHistorySnapshot = useCallback((snapshot: MarkdownHistorySnapshot) => {
    pushMarkdownHistorySnapshot(historyRef.current, snapshot, MARKDOWN_LIVE_HISTORY_LIMIT)
  }, [])

  const resetHistory = useCallback((nextValue: string, nextSelection: { from: number; to: number }) => {
    historyRef.current = {
      entries: [{ selection: nextSelection, value: nextValue }],
      index: 0,
    }
  }, [])

  const restoreHistorySnapshot = useCallback((snapshot: MarkdownHistorySnapshot) => {
    pendingSelectionRef.current = snapshot.selection
    setSelection(snapshot.selection)
    onChange?.(snapshot.value)
  }, [onChange])

  const applyTextEdit = useCallback((next: MarkdownTextEditResult) => {
    const nextSelection = { from: next.selectionFrom, to: next.selectionTo }
    setSelection(nextSelection)
    pushHistorySnapshot({ selection: nextSelection, value: next.value })

    if (next.value === value) {
      // React bails out of an identical controlled value, so the `value`-keyed
      // layout effect below never runs. Arming pendingSelectionRef here would
      // leave it loaded until some unrelated later edit fires that effect and
      // yanks the caret back to this stale position.
      textareaRef.current?.setSelectionRange(nextSelection.from, nextSelection.to)
      return
    }

    pendingSelectionRef.current = nextSelection
    onChange?.(next.value)
  }, [onChange, pushHistorySnapshot, value])

  const selectAutocompleteItem = useCallback((item: AutocompleteItem) => {
    if (!autocomplete) return
    applyTextEdit(applyMarkdownCompletion(value, autocomplete.match, item.name))
    setAutocomplete(null)
  }, [applyTextEdit, autocomplete, value])

  const syncAutocomplete = useCallback(() => {
    if (!isFocused || composingRef.current || selection.from !== selection.to) {
      setAutocomplete(null)
      return
    }
    const nextAutocomplete = buildLiveMarkdownAutocompleteState(editorValue, selection.from, textareaRef.current, documents, tags)
    setAutocomplete(nextAutocomplete)
  }, [documents, editorValue, isFocused, selection.from, selection.to, tags])

  useLayoutEffect(() => {
    if (composingRef.current) return
    const pendingSelection = pendingSelectionRef.current
    const textarea = textareaRef.current
    if (!pendingSelection || !textarea) return
    pendingSelectionRef.current = null
    textarea.focus()
    textarea.setSelectionRange(pendingSelection.from, pendingSelection.to)
    syncSelectionFromTextarea()
  }, [value, syncSelectionFromTextarea])

  useEffect(() => {
    if (!isComposing && compositionDraft !== null && compositionDraft === value) {
      setCompositionDraft(null)
    }
  }, [compositionDraft, isComposing, value])

  useEffect(() => {
    const history = historyRef.current
    const currentEntry = history.entries[history.index]
    if (currentEntry?.value === value) {
      return
    }

    const safeSelection = {
      from: Math.min(selection.from, value.length),
      to: Math.min(selection.to, value.length),
    }
    resetHistory(value, safeSelection)
  }, [resetHistory, selection.from, selection.to, value])

  useEffect(() => {
    syncAutocomplete()
  }, [syncAutocomplete])

  useLayoutEffect(() => {
    syncViewportInsets()
  }, [editorValue, minHeight, syncViewportInsets])

  useEffect(() => {
    const textarea = textareaRef.current
    if (!textarea || typeof ResizeObserver === 'undefined') return

    const observer = new ResizeObserver(() => {
      scheduleViewportInsetsSync()
    })
    observer.observe(textarea)

    return () => {
      observer.disconnect()
    }
  }, [scheduleViewportInsetsSync])

  useEffect(() => {
    if (typeof window === 'undefined') return

    const handleResize = () => {
      scheduleViewportInsetsSync()
    }

    window.addEventListener('resize', handleResize)
    return () => {
      window.removeEventListener('resize', handleResize)
    }
  }, [scheduleViewportInsetsSync])

  useEffect(() => {
    setSelectedAutocompleteIndex(0)
  }, [autocomplete?.match.from, autocomplete?.match.to, autocomplete?.type])

  const focus = useCallback(() => {
    textareaRef.current?.focus()
  }, [])

  const insertMarkdown = useCallback((prefix: string, suffix: string = '') => {
    const textarea = textareaRef.current
    if (!textarea) return
    const next = applyMarkdownWrap(value, textarea.selectionStart, textarea.selectionEnd, prefix, suffix)
    applyTextEdit(next)
  }, [applyTextEdit, value])

  const handleChange = useCallback((event: ChangeEvent<HTMLTextAreaElement>) => {
    const nextSelection = {
      from: event.target.selectionStart,
      to: event.target.selectionEnd,
    }
    const nextValue = event.target.value
    setSelection(nextSelection)

    if (composingRef.current) {
      setCompositionDraft(nextValue)
      return
    }

    pushHistorySnapshot({
      selection: nextSelection,
      value: nextValue,
    })
    onChange?.(nextValue)
  }, [onChange, pushHistorySnapshot])

  const handleKeyDown = useCallback((event: KeyboardEvent<HTMLTextAreaElement>) => {
    const textarea = textareaRef.current
    if (!textarea) return
    const modifierPressed = event.ctrlKey || event.metaKey
    const lowerKey = event.key.toLowerCase()

    if (modifierPressed && lowerKey === 'z') {
      event.preventDefault()
      const history = historyRef.current
      if (event.shiftKey) {
        if (history.index >= history.entries.length - 1) return
        history.index += 1
        restoreHistorySnapshot(history.entries[history.index])
        return
      }
      if (history.index <= 0) return
      history.index -= 1
      restoreHistorySnapshot(history.entries[history.index])
      return
    }

    if (modifierPressed && lowerKey === 'y') {
      event.preventDefault()
      const history = historyRef.current
      if (history.index >= history.entries.length - 1) return
      history.index += 1
      restoreHistorySnapshot(history.entries[history.index])
      return
    }

    if (modifierPressed && lowerKey === 'e') {
      event.preventDefault()
      onToggleMarkdownMode?.()
      return
    }

    if (modifierPressed && lowerKey === 'b') {
      event.preventDefault()
      applyTextEdit(applyMarkdownWrap(value, textarea.selectionStart, textarea.selectionEnd, '**', '**'))
      return
    }

    if (modifierPressed && lowerKey === 'i') {
      event.preventDefault()
      applyTextEdit(applyMarkdownWrap(value, textarea.selectionStart, textarea.selectionEnd, '*', '*'))
      return
    }

    if (autocomplete && autocomplete.items.length > 0) {
      if (event.key === 'ArrowDown') {
        event.preventDefault()
        setSelectedAutocompleteIndex((prev) => (prev + 1) % autocomplete.items.length)
        return
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault()
        setSelectedAutocompleteIndex((prev) => (prev - 1 + autocomplete.items.length) % autocomplete.items.length)
        return
      }
      if (event.key === 'Enter' || event.key === 'Tab') {
        event.preventDefault()
        selectAutocompleteItem(autocomplete.items[selectedAutocompleteIndex])
        return
      }
      if (event.key === 'Escape') {
        event.preventDefault()
        setAutocomplete(null)
        return
      }
    }

    if (composingRef.current || event.altKey || modifierPressed) {
      return
    }

    if (event.key === '[' || event.key === '(') {
      event.preventDefault()
      applyTextEdit(handleMarkdownBracketKey(value, textarea.selectionStart, textarea.selectionEnd, event.key))
      return
    }

    if (event.key === 'Backspace') {
      const next = handleMarkdownBackspace(value, textarea.selectionStart, textarea.selectionEnd)
      if (next) {
        event.preventDefault()
        applyTextEdit(next)
      }
      return
    }

    if (event.key === 'Enter') {
      const next = continueMarkdownStructure(value, textarea.selectionStart, textarea.selectionEnd)
      if (next) {
        event.preventDefault()
        applyTextEdit(next)
      }
    }
  }, [applyTextEdit, autocomplete, onToggleMarkdownMode, restoreHistorySnapshot, selectAutocompleteItem, selectedAutocompleteIndex, value])

  const handlePaste = useCallback((event: ClipboardEvent<HTMLTextAreaElement>) => {
    const htmlPayload = event.clipboardData?.getData('text/html') || ''
    const plainTextPayload = event.clipboardData?.getData('text/plain') || ''
    const markdown = htmlPayload
      ? htmlToMarkdown(htmlPayload)
      : normalizeMarkdownPasteText(plainTextPayload)
    if (!markdown) return
    const textarea = textareaRef.current
    if (!textarea) return
    event.preventDefault()
    applyTextEdit(insertMarkdownText(value, textarea.selectionStart, textarea.selectionEnd, markdown))
  }, [applyTextEdit, value])

  const handleScroll = useCallback((event: UIEvent<HTMLTextAreaElement>) => {
    latestScrollRef.current = {
      left: event.currentTarget.scrollLeft,
      top: event.currentTarget.scrollTop,
    }
    scheduleOverlayScrollSync()
  }, [scheduleOverlayScrollSync])

  const commitOverlayPointerSelection = useCallback((anchor: number, focusOffset: number) => {
    const textarea = textareaRef.current
    const nextSelection = {
      from: Math.min(anchor, focusOffset),
      to: Math.max(anchor, focusOffset),
    }
    const selectionDirection = anchor === focusOffset
      ? 'none'
      : focusOffset < anchor
        ? 'backward'
        : 'forward'

    setIsFocused(true)
    setSelection(nextSelection)
    if (textarea) {
      textarea.focus()
      textarea.setSelectionRange(nextSelection.from, nextSelection.to, selectionDirection)
    }
  }, [])

  const { handlePointerDown, handlePointerMove, handlePointerUp } = useMemo(() => createLiveMarkdownPointerHandlers({
    editorValue,
    overlayInnerRef,
    overlayPointerSelectionRef,
    previewLines,
    textareaRef,
    useInteractionTextLayer,
    commitOverlayPointerSelection,
  }), [editorValue, previewLines, useInteractionTextLayer, commitOverlayPointerSelection])

  const handleBlur = useCallback(() => {
    setIsFocused(false)
    setIsComposing(false)
    setAutocomplete(null)
  }, [])

  const handleCompositionEnd = useCallback(() => {
    const textarea = textareaRef.current
    const nextValue = textarea?.value ?? compositionDraft ?? value
    composingRef.current = false
    setIsComposing(false)
    setSelection({
      from: textarea?.selectionStart ?? selection.from,
      to: textarea?.selectionEnd ?? selection.to,
    })
    pushHistorySnapshot({
      selection: {
        from: textarea?.selectionStart ?? selection.from,
        to: textarea?.selectionEnd ?? selection.to,
      },
      value: nextValue,
    })
    onChange?.(nextValue)
    syncSelectionFromTextarea()
    syncAutocomplete()
  }, [compositionDraft, onChange, pushHistorySnapshot, selection.from, selection.to, syncAutocomplete, syncSelectionFromTextarea, value])

  const handleCompositionStart = useCallback(() => {
    composingRef.current = true
    setIsComposing(true)
    setCompositionDraft(textareaRef.current?.value ?? value)
  }, [value])

  const handleFocus = useCallback(() => {
    setIsFocused(true)
    syncSelectionFromTextarea()
  }, [syncSelectionFromTextarea])

  return {
    applyOverlayScrollTransform,
    autocomplete,
    editorValue,
    focus,
    handleBlur,
    handleChange,
    handleCompositionEnd,
    handleCompositionStart,
    handleFocus,
    handleKeyDown,
    handlePaste,
    handlePointerDown,
    handlePointerMove,
    handlePointerUp,
    handleScroll,
    insertMarkdown,
    isFocused,
    liveRenderMode,
    overlayInnerRef,
    previewLines,
    scheduleOverlayScrollSync,
    selectAutocompleteItem,
    selectedAutocompleteIndex,
    setSelectedAutocompleteIndex,
    syncSelectionFromTextarea,
    textareaRef,
    useInteractionTextLayer,
    viewportInsets,
  }
}

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import clsx from 'clsx'
import { AlertCircle, Check, ChevronDown, Send, Sparkles, Square } from 'lucide-react'

import { AttachmentRowChips } from '../../common/binding/AttachmentRowChips'
import { useBinding } from '../../../hooks/useBinding'
import {
  applyGeneratedTextToFileContent,
  buildFileAttachmentRows,
  buildFileViewportContextEnvelope,
  getLanguageFromPath,
  type FileContextTarget,
  type FileEditorRuntimeSnapshot,
} from './fileContextAuthoring'

interface FileBindingBarProps {
  ownerKey: string
  selectedFile: FileContextTarget
  content: string
  savedContent: string | null
  isDirty: boolean
  runtime: FileEditorRuntimeSnapshot
  editable?: boolean
  presentation?: 'bar' | 'external'
  expanded?: boolean
  onExpandedChange?: (expanded: boolean) => void
  onStatusChange?: (status: 'idle' | 'loading' | 'error' | 'ready') => void
  onApplyGeneratedText: (nextContent: string) => void
}

type FileBindingMode = 'ask' | 'replace' | 'append'

export function FileBindingBar({
  ownerKey,
  selectedFile,
  content,
  savedContent,
  isDirty,
  runtime,
  editable = true,
  presentation = 'bar',
  expanded,
  onExpandedChange,
  onStatusChange,
  onApplyGeneratedText,
}: FileBindingBarProps) {
  const [intent, setIntent] = useState('')
  const [mode, setMode] = useState<FileBindingMode>('ask')
  const [disabledAttachmentIds, setDisabledAttachmentIds] = useState<string[]>([])
  const [collapsed, setCollapsed] = useState(true)
  const [detailsCollapsed, setDetailsCollapsed] = useState(true)
  const previousFilePathRef = useRef(selectedFile.path)

  const bindingOwnerPathRef = useRef<string | null>(selectedFile.path)

  const isExpanded = expanded ?? !collapsed
  const setExpanded = useCallback((nextExpanded: boolean) => {
    if (onExpandedChange) {
      onExpandedChange(nextExpanded)
      return
    }
    setCollapsed(!nextExpanded)
  }, [onExpandedChange])

  const { fill, stop, reset, isLoading, bindingState } = useBinding()

  useEffect(() => {
    if (previousFilePathRef.current === selectedFile.path) return
    previousFilePathRef.current = selectedFile.path
    bindingOwnerPathRef.current = null
    setIntent('')
    setMode('ask')
    setDisabledAttachmentIds([])
    setCollapsed(true)
    setDetailsCollapsed(true)
    onStatusChange?.('idle')
    reset()
  }, [onStatusChange, reset, selectedFile.path])

  const snapshotAttachmentId = useMemo(
    () => `file-snapshot:${selectedFile.path}`,
    [selectedFile.path]
  )
  const selectionAttachmentId = useMemo(() => {
    const selectedText = runtime.selectedText.trim()
    if (!selectedText) return null
    return `file-selection:${selectedFile.path}:${runtime.selectionStartLine}:${runtime.selectionStartColumn}:${runtime.selectionEndLine}:${runtime.selectionEndColumn}`
  }, [
    runtime.selectedText,
    runtime.selectionStartColumn,
    runtime.selectionStartLine,
    runtime.selectionEndColumn,
    runtime.selectionEndLine,
    selectedFile.path,
  ])
  const enabledSnapshot = !disabledAttachmentIds.includes(snapshotAttachmentId)
  const enabledSelection = Boolean(selectionAttachmentId && !disabledAttachmentIds.includes(selectionAttachmentId))
  const enabledAttachmentCount = (enabledSnapshot ? 1 : 0) + (enabledSelection ? 1 : 0)

  const enabledAttachmentSummary = useMemo(() => {
    const labels: string[] = []
    if (enabledSnapshot) labels.push('snapshot')
    if (enabledSelection) labels.push('selection')
    return labels.length > 0 ? labels.join(' + ') : 'live sources off'
  }, [enabledSelection, enabledSnapshot])

  const hasSelection = enabledSelection

  const attachmentRows = useMemo(() => {
    if (!isExpanded) return []
    return buildFileAttachmentRows({
      selectedFile,
      content,
      savedContent,
      runtime,
      isDirty,
      disabledAttachmentIds,
    })
  }, [isExpanded, selectedFile, content, savedContent, runtime, isDirty, disabledAttachmentIds])

  const collapsedSummary = useMemo(() => {
    const parts = [enabledAttachmentSummary]
    if (!editable) parts.push('read-only')
    if (mode !== 'ask') parts.push(mode)
    if (isDirty) parts.push('unsaved')
    return parts.join(' · ')
  }, [editable, enabledAttachmentSummary, isDirty, mode])

  const bindingStateBelongsToSelectedFile = bindingOwnerPathRef.current === selectedFile.path
  const visibleIsLoading = bindingStateBelongsToSelectedFile && isLoading
  const visibleError = bindingStateBelongsToSelectedFile ? bindingState.error : null
  const canSubmit = ((!intent.trim() && enabledAttachmentCount === 0) || visibleIsLoading) === false
  const resultPayload = bindingStateBelongsToSelectedFile ? bindingState.result?.payload || '' : ''
  const hasResultPayload = resultPayload.trim().length > 0
  const externalStatus = visibleIsLoading ? 'loading' : visibleError ? 'error' : hasResultPayload ? 'ready' : 'idle'
  const language = useMemo(() => getLanguageFromPath(selectedFile.path), [selectedFile.path])
  const showDetails = (visibleIsLoading || Boolean(visibleError) || hasResultPayload) && !detailsCollapsed

  useEffect(() => {
    onStatusChange?.(externalStatus)
  }, [externalStatus, onStatusChange])

  const statusLabel = useMemo(() => {
    if (visibleIsLoading) return 'Generating…'
    if (visibleError) return 'Error'
    if (hasResultPayload) return mode === 'ask' ? 'Response ready' : 'Draft ready'
    return null
  }, [hasResultPayload, mode, visibleError, visibleIsLoading])

  const statusClassName = useMemo(() => {
    if (visibleIsLoading) {
      return 'border-amber-500/20 bg-amber-500/10 text-amber-200'
    }
    if (visibleError) {
      return 'border-red-500/20 bg-red-500/10 text-red-200'
    }
    if (hasResultPayload) {
      return 'border-emerald-500/20 bg-emerald-500/10 text-emerald-200'
    }
    return ''
  }, [hasResultPayload, visibleError, visibleIsLoading])

  const handleToggleAttachmentRow = useCallback((attachmentId: string) => {
    setDisabledAttachmentIds((prev) => {
      if (prev.includes(attachmentId)) {
        return prev.filter((id) => id !== attachmentId)
      }
      return [...prev, attachmentId]
    })
  }, [])

  const handleSubmit = useCallback(async (e?: React.FormEvent) => {
    e?.preventDefault()
    if (!canSubmit) return

    const draftIntent = intent
    const draftMode = mode
    const draftDisabledIds = disabledAttachmentIds
    const draftRows = buildFileAttachmentRows({
      selectedFile,
      content,
      savedContent,
      runtime,
      isDirty,
      disabledAttachmentIds: draftDisabledIds,
    })

    const {
      viewportContext,
      enabledAttachments,
    } = buildFileViewportContextEnvelope({
      ownerKey,
      selectedFile,
      content,
      savedContent,
      runtime,
      isDirty,
      mode: draftMode,
      attachmentRows: draftRows,
    })

    setIntent('')
    setDetailsCollapsed(true)

    bindingOwnerPathRef.current = selectedFile.path

    const response = await fill(
      draftIntent,
      viewportContext.viewport.viewport_id || viewportContext.viewport.session_id,
      'file',
      undefined,
      undefined,
      {},
      enabledAttachments as any,
      viewportContext,
    )

    if (!response) {
      setIntent(draftIntent)
    }
  }, [
    canSubmit,
    content,
    disabledAttachmentIds,
    fill,
    intent,
    isDirty,
    mode,
    runtime,
    savedContent,
    selectedFile,
    ownerKey,
  ])

  const handleApply = useCallback(() => {
    const payload = bindingState.result?.payload
    if (!editable || !payload || mode === 'ask') return
    const nextContent = applyGeneratedTextToFileContent({
      content,
      generatedText: payload,
      runtime,
      mode,
    })
    onApplyGeneratedText(nextContent)
  }, [bindingState.result?.payload, content, editable, mode, onApplyGeneratedText, runtime])

  return (
    <div className={clsx(
      presentation === 'external'
        ? (isExpanded ? 'border-b border-ide-border' : 'hidden')
        : 'border-t border-ide-border'
    )}>
      {presentation === 'bar' && (
        <button
          type="button"
          onClick={() => setExpanded(!isExpanded)}
          aria-expanded={isExpanded}
          aria-controls={`file-binding-panel-${ownerKey}`}
          aria-label="Toggle File AI panel"
          className="flex w-full items-center gap-3 px-3 py-2 text-left transition-colors"
          title={selectedFile.path}
        >
          <Sparkles size={14} className="flex-shrink-0 text-ide-accent" />
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <span className="text-xs font-semibold text-ide-text">File AI</span>
              {statusLabel ? (
                <span className={clsx('inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-medium', statusClassName)}>
                  {statusLabel}
                </span>
              ) : null}
            </div>
            <div className="mt-0.5 truncate text-[11px] text-ide-muted">
              {collapsedSummary}
            </div>
          </div>
          <ChevronDown size={14} className={clsx('flex-shrink-0 text-ide-muted transition-transform', isExpanded && 'rotate-180')} />
        </button>
      )}

      {isExpanded && (
        <div
          id={`file-binding-panel-${ownerKey}`}
          className={clsx('px-3 pb-3', presentation === 'bar' && 'border-t border-ide-border/70')}
        >
          <div className="pt-2">
            <div className="truncate text-[11px] text-ide-muted" title={selectedFile.path}>
              {selectedFile.path}
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-ide-muted">
              <span>{language}</span>
              <span>cursor {runtime.cursorLine}:{runtime.cursorColumn}</span>
              {hasSelection && <span>selection on</span>}
              {!editable && <span>read-only preview</span>}
              {isDirty && <span className="text-yellow-300">unsaved</span>}
            </div>
          </div>

          <AttachmentRowChips
            rows={attachmentRows}
            onToggle={handleToggleAttachmentRow}
          />

          <div className="mt-2 flex items-center gap-1">
            <button type="button" onClick={() => setMode('ask')} className={clsx('viewport-binding-chip', mode === 'ask' && 'active')}>
              Ask
            </button>
            {editable && (
              <>
                <button type="button" onClick={() => setMode('replace')} className={clsx('viewport-binding-chip', mode === 'replace' && 'active')}>
                  Replace
                </button>
                <button type="button" onClick={() => setMode('append')} className={clsx('viewport-binding-chip', mode === 'append' && 'active')}>
                  Append
                </button>
              </>
            )}
          </div>

          <form onSubmit={handleSubmit} className="mt-2 flex items-end gap-2">
            <textarea
              value={intent}
              onChange={(e) => setIntent(e.target.value)}
              rows={1}
              placeholder={mode === 'ask' || !editable ? 'Ask about the current file...' : 'Generate text for this file...'}
              className="viewport-binding-input flex-1"
              disabled={visibleIsLoading}
            />
            <button
              type={visibleIsLoading ? 'button' : 'submit'}
              onClick={visibleIsLoading ? stop : undefined}
              disabled={!canSubmit && !visibleIsLoading}
              className={clsx('viewport-binding-send', (!canSubmit && !isLoading) && 'opacity-40 cursor-not-allowed')}
              title={visibleIsLoading ? 'Stop' : 'Run'}
            >
              {visibleIsLoading ? <Square size={12} fill="currentColor" /> : <Send size={13} />}
            </button>
          </form>

          {(visibleIsLoading || visibleError || hasResultPayload) && (
            <div className="viewport-binding-response mt-2">
              <button
                type="button"
                onClick={() => setDetailsCollapsed((prev) => !prev)}
                aria-expanded={showDetails}
                aria-label="Toggle File AI result details"
                className="viewport-binding-notification w-full"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-2">
                    {visibleIsLoading ? (
                      <Sparkles size={13} className="text-amber-300 animate-pulse flex-shrink-0" />
                    ) : visibleError ? (
                      <AlertCircle size={13} className="text-red-300 flex-shrink-0" />
                    ) : (
                      <Check size={13} className="text-emerald-300 flex-shrink-0" />
                    )}
                    <span className="truncate text-xs text-ide-text">
                      {visibleIsLoading ? 'File AI generating...' : visibleError || (hasResultPayload ? resultPayload.slice(0, 80) : 'Done')}
                    </span>
                  </div>
                  <ChevronDown size={13} className={clsx('text-ide-muted transition-transform', showDetails && 'rotate-180')} />
                </div>
              </button>

              {showDetails && (
                <div className="mt-2 space-y-2 text-xs text-ide-text">
                  {visibleError ? (
                    <div className="flex items-center gap-2 text-red-300">
                      <AlertCircle size={14} />
                      <span>{visibleError}</span>
                    </div>
                  ) : hasResultPayload ? (
                    <>
                      <pre className="max-h-[220px] overflow-auto whitespace-pre-wrap rounded-md border border-ide-border p-2">{resultPayload}</pre>
                      {mode !== 'ask' && editable && (
                        <div className="flex justify-end gap-2">
                          <button type="button" onClick={handleApply} className="viewport-binding-action primary">
                            Apply to editor
                          </button>
                          <button type="button" onClick={() => reset()} className="viewport-binding-action">
                            Clear
                          </button>
                        </div>
                      )}
                    </>
                  ) : (
                    <div className="flex items-center gap-2 text-xs text-ide-muted">
                      <Sparkles size={12} className="animate-pulse" />
                      <span>Thinking...</span>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

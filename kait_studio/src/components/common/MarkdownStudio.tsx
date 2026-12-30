import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type KeyboardEvent,
} from 'react'
import clsx from 'clsx'
import DocumentEditor from './document-editor/DocumentEditor'
import CorpusMarkdownPreview from '../context_filters/widgets/CorpusMarkdownPreview'
import useMediaQuery from '../../hooks/useMediaQuery'
import MarkdownCustomProfileModal from './MarkdownCustomProfileModal'
import MarkdownStudioToolbar from './MarkdownStudioToolbar'
import {
  applyMarkdownWrap,
  getMarkdownLiveCompletionMatch,
  htmlToMarkdown,
  markdownToLiveHtml,
  normalizeMarkdownPasteText,
  type MarkdownStudioDocument,
  type MarkdownTextEditResult,
} from './markdown/markdownLiveEditing'
import {
  applyMarkdownCompletion,
  buildLiveMarkdownAutocompleteState,
  LiveMarkdownAutocompletePopup,
  LiveMarkdownEditor,
  type AutocompleteItem,
  type AutocompleteState,
  type LiveMarkdownEditorHandle,
} from './markdown/live'
import {
  ensureMarkdownCustomProfileStyle,
  getMarkdownCustomProfileScopeClass,
} from './markdown/markdownCustomProfiles'
import { ensureMarkdownThemeContractStyle } from './markdown/markdownThemeContract'
import { useMarkdownCustomProfileStore } from '../../stores/markdownCustomProfileStore'

export type { MarkdownStudioDocument }
export {
  applyMarkdownWrap, getMarkdownLiveCompletionMatch, htmlToMarkdown,
  markdownToLiveHtml, normalizeMarkdownPasteText,
}
export { MARKDOWN_LIVE_HISTORY_LIMIT, pushMarkdownHistorySnapshot } from './markdown/live'

export interface MarkdownStudioProps {
  editorEngine?: 'legacy' | 'document'
  documentId?: string
  allowCustomProfileManager?: boolean
  value?: string
  onChange?: (value: string) => void
  documents?: MarkdownStudioDocument[]
  tags?: string[]
  placeholder?: string
  onLinkClick?: (link: string) => void
  onTagClick?: (tag: string) => void
  initialMode?: MarkdownStudioMode
  allowPreviewQuickEdit?: boolean
  allowCompactPreviewBlankTapToEdit?: boolean
  onCompactPreviewBlankTap?: () => void
  autoFocusOnMount?: boolean
  compactModeBehavior?: 'preserve' | 'edit-preview-only'
  surfaceVariant?: 'default' | 'embedded'
  className?: string
  minHeight?: number
}

export type MarkdownStudioMode = 'edit' | 'preview' | 'split' | 'live'

const MARKDOWN_STUDIO_COMPACT_QUERY = '(max-width: 900px)'
const MARKDOWN_STUDIO_FORMAT_TOOLBAR_COLLAPSE_WIDTH_PX = 760
const MARKDOWN_STUDIO_FORMAT_TOOLBAR_COLLAPSE_WITH_STYLE_WIDTH_PX = 920

function MarkdownStudioLegacy({
  allowCustomProfileManager = true,
  value = '',
  onChange,
  documents = [],
  tags = [],
  placeholder = 'Write in Markdown... link other docs with [[Document Name]]\nCategorize with #tags',
  onLinkClick,
  onTagClick,
  initialMode = 'edit',
  allowPreviewQuickEdit = false,
  allowCompactPreviewBlankTapToEdit = false,
  onCompactPreviewBlankTap,
  autoFocusOnMount = false,
  compactModeBehavior = 'preserve',
  surfaceVariant = 'default',
  className,
  minHeight = 200,
}: MarkdownStudioProps) {
  const [mode, setMode] = useState<MarkdownStudioMode>(initialMode)
  const isCompactLayout = useMediaQuery(MARKDOWN_STUDIO_COMPACT_QUERY)
  const [autocomplete, setAutocomplete] = useState<AutocompleteState | null>(null)
  const [customProfileModalOpen, setCustomProfileModalOpen] = useState(false)
  const [selectedAutocompleteIndex, setSelectedAutocompleteIndex] = useState(0)
  const [studioWidth, setStudioWidth] = useState<number | null>(null)
  const studioRootRef = useRef<HTMLDivElement | null>(null)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const liveEditorRef = useRef<LiveMarkdownEditorHandle | null>(null)
  const pendingEditSelectionRef = useRef<{ from: number; to: number } | null>(null)
  const lastAutoFocusedModeRef = useRef<MarkdownStudioMode | null>(null)
  const activeProfileId = useMarkdownCustomProfileStore((state) => state.activeProfileId)
  const profiles = useMarkdownCustomProfileStore((state) => state.profiles)
  const activeProfile = useMemo(
    () => profiles.find((profile) => profile.id === activeProfileId) ?? null,
    [activeProfileId, profiles]
  )

  useEffect(() => {
    setMode(initialMode)
  }, [initialMode])

  const isEditPreviewOnlyCompact = isCompactLayout && compactModeBehavior === 'edit-preview-only'
  const effectiveMode: MarkdownStudioMode = isEditPreviewOnlyCompact && (mode === 'live' || mode === 'split')
    ? 'edit'
    : mode

  useEffect(() => {
    if (!isEditPreviewOnlyCompact) return
    if (mode === 'live' || mode === 'split') {
      setMode('edit')
    }
  }, [isEditPreviewOnlyCompact, mode])

  useEffect(() => {
    ensureMarkdownThemeContractStyle()
  }, [])

  useEffect(() => {
    ensureMarkdownCustomProfileStyle(activeProfile)
  }, [activeProfile])

  useLayoutEffect(() => {
    const root = studioRootRef.current
    if (!root || typeof ResizeObserver === 'undefined') return

    const updateWidth = () => {
      const nextWidth = Math.round(root.getBoundingClientRect().width)
      setStudioWidth((previous) => (previous === nextWidth ? previous : nextWidth))
    }

    updateWidth()
    const observer = new ResizeObserver(() => {
      updateWidth()
    })
    observer.observe(root)
    return () => observer.disconnect()
  }, [])

  useLayoutEffect(() => {
    const pendingSelection = pendingEditSelectionRef.current
    const textarea = textareaRef.current
    if (!pendingSelection || !textarea) return
    pendingEditSelectionRef.current = null
    textarea.focus()
    textarea.setSelectionRange(pendingSelection.from, pendingSelection.to)
  }, [value])

  const focusTextareaAtEnd = useCallback(() => {
    const textarea = textareaRef.current
    if (!textarea) return
    const cursor = textarea.value.length
    textarea.focus()
    textarea.setSelectionRange(cursor, cursor)
  }, [])

  const activateEditMode = useCallback((targetMode: MarkdownStudioMode = 'edit') => {
    const normalizedTargetMode = isEditPreviewOnlyCompact && (targetMode === 'live' || targetMode === 'split')
      ? 'edit'
      : targetMode

    setAutocomplete(null)
    setMode(normalizedTargetMode)
    requestAnimationFrame(() => {
      if (normalizedTargetMode === 'live') {
        liveEditorRef.current?.focus()
        return
      }
      focusTextareaAtEnd()
    })
  }, [focusTextareaAtEnd, isEditPreviewOnlyCompact])

  useEffect(() => {
    if (!autoFocusOnMount) {
      lastAutoFocusedModeRef.current = null
      return
    }
    if (effectiveMode !== 'edit' && effectiveMode !== 'live') return
    if (lastAutoFocusedModeRef.current === effectiveMode) return

    lastAutoFocusedModeRef.current = effectiveMode
    requestAnimationFrame(() => {
      if (effectiveMode === 'live') {
        liveEditorRef.current?.focus()
        return
      }
      focusTextareaAtEnd()
    })
  }, [autoFocusOnMount, effectiveMode, focusTextareaAtEnd])

  const syncEditAutocomplete = useCallback((nextValue: string, cursorPos: number) => {
    setAutocomplete(buildLiveMarkdownAutocompleteState(nextValue, cursorPos, textareaRef.current, documents, tags))
  }, [documents, tags])

  const applyEditTextareaResult = useCallback((next: MarkdownTextEditResult) => {
    pendingEditSelectionRef.current = {
      from: next.selectionFrom,
      to: next.selectionTo,
    }
    setAutocomplete(null)
    onChange?.(next.value)
  }, [onChange])

  const handleEditChange = useCallback((event: ChangeEvent<HTMLTextAreaElement>) => {
    const nextValue = event.target.value
    onChange?.(nextValue)
    syncEditAutocomplete(nextValue, event.target.selectionStart)
  }, [onChange, syncEditAutocomplete])

  const handleAutocompleteSelect = useCallback((item: AutocompleteItem) => {
    const textarea = textareaRef.current
    if (!autocomplete || !textarea) return
    applyEditTextareaResult(applyMarkdownCompletion(value, autocomplete.match, item.name))
  }, [applyEditTextareaResult, autocomplete, value])

  const handleEditKeyDown = useCallback((event: KeyboardEvent<HTMLTextAreaElement>) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'e') {
      event.preventDefault()
      activateEditMode(mode === 'edit' ? 'live' : 'edit')
      return
    }

    if (!autocomplete || autocomplete.items.length === 0) return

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
      handleAutocompleteSelect(autocomplete.items[selectedAutocompleteIndex])
      return
    }
    if (event.key === 'Escape') {
      event.preventDefault()
      setAutocomplete(null)
    }
  }, [activateEditMode, autocomplete, handleAutocompleteSelect, mode, selectedAutocompleteIndex])

  const handlePreviewKeyDown = useCallback((event: KeyboardEvent<HTMLDivElement>) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'e') {
      event.preventDefault()
      activateEditMode('live')
      return
    }
    if (event.key === 'Enter') {
      event.preventDefault()
      activateEditMode('live')
    }
  }, [activateEditMode])

  const insertMarkdown = useCallback((prefix: string, suffix: string = '') => {
    if (effectiveMode === 'live') {
      liveEditorRef.current?.insertMarkdown(prefix, suffix)
      return
    }

    const textarea = textareaRef.current
    if (!textarea) return
    const next = applyMarkdownWrap(value, textarea.selectionStart, textarea.selectionEnd, prefix, suffix)
    applyEditTextareaResult(next)
  }, [applyEditTextareaResult, effectiveMode, value])

  const splitStacksOnCompact = effectiveMode === 'split' && isCompactLayout
  const isEmbeddedSurface = surfaceVariant === 'embedded'
  const denseDesktopToolbar = !isCompactLayout && !allowCustomProfileManager
  const desktopFormatToolbarCollapseWidth = allowCustomProfileManager
    ? MARKDOWN_STUDIO_FORMAT_TOOLBAR_COLLAPSE_WITH_STYLE_WIDTH_PX
    : MARKDOWN_STUDIO_FORMAT_TOOLBAR_COLLAPSE_WIDTH_PX
  const collapseDesktopFormatToolbar = !isCompactLayout && typeof studioWidth === 'number' && studioWidth > 0 && studioWidth < desktopFormatToolbarCollapseWidth

  return (
    <div
      ref={studioRootRef}
      data-markdown-studio-root="true"
      data-markdown-studio-surface={surfaceVariant}
      data-desktop-format-collapsed={collapseDesktopFormatToolbar ? 'true' : 'false'}
      className={clsx(
        'flex h-full min-h-0 flex-1 flex-col overflow-hidden',
        !isEmbeddedSurface && 'rounded-[22px] bg-gradient-to-b shadow-[0_18px_40px_rgba(15,23,42,0.07)]',
        className
      )}
    >
      <MarkdownStudioToolbar
        isCompactLayout={isCompactLayout}
        denseDesktopToolbar={denseDesktopToolbar}
        isEmbeddedSurface={isEmbeddedSurface}
        collapseDesktopFormatToolbar={collapseDesktopFormatToolbar}
        effectiveMode={effectiveMode}
        allowCustomProfileManager={allowCustomProfileManager}
        activeProfile={activeProfile}
        activateEditMode={activateEditMode}
        insertMarkdown={insertMarkdown}
        setCustomProfileModalOpen={setCustomProfileModalOpen}
      />

      <div
        className={clsx(
          'flex flex-1 min-h-0',
          effectiveMode === 'split' && (splitStacksOnCompact ? 'flex-col divide-y divide-ide-border/40' : 'divide-x divide-ide-border/40')
        )}
        style={{ minHeight }}
      >
        {effectiveMode === 'live' && (
          <div className={clsx(
            'relative box-border flex h-full min-h-0 flex-1 overflow-hidden',
            denseDesktopToolbar ? 'px-3 pb-3 pt-2.5 sm:px-4 sm:pb-4' : 'px-4 pb-4 pt-3 sm:px-5 sm:pb-5',
            'corpus-live-editor-frame'
          )} style={{ minHeight }}>
            <LiveMarkdownEditor
              ref={liveEditorRef}
              value={value}
              onChange={onChange}
              placeholder={placeholder}
              minHeight={minHeight}
              documents={documents}
              tags={tags}
              onToggleMarkdownMode={() => activateEditMode('edit')}
            />
          </div>
        )}

        {(effectiveMode === 'edit' || effectiveMode === 'split') && (
          <div
            className="relative min-h-0 flex-1"
            data-markdown-studio-editor-pane="true"
          >
            <textarea
              ref={textareaRef}
              value={value}
              onChange={handleEditChange}
              onKeyDown={handleEditKeyDown}
              placeholder={placeholder}
              className={clsx(
                'h-full w-full resize-none bg-transparent',
                denseDesktopToolbar ? 'px-3 py-3 sm:px-4 sm:py-4' : 'px-4 py-4 sm:px-5 sm:py-5',
                'font-mono text-sm text-ide-text',
                'focus:outline-none'
              )}
              style={{ minHeight }}
            />

            {autocomplete && (
              <LiveMarkdownAutocompletePopup
                items={autocomplete.items}
                selectedIndex={selectedAutocompleteIndex}
                onSelect={handleAutocompleteSelect}
                type={autocomplete.type}
                position={autocomplete.position}
              />
            )}
          </div>
        )}

        {(effectiveMode === 'preview' || effectiveMode === 'split') && (
          <div
            className={clsx(
              'relative min-h-0 flex-1 overflow-auto',
              denseDesktopToolbar ? 'px-3 py-3 sm:px-4 sm:py-4' : 'px-4 py-4 sm:px-5 sm:py-5',
              effectiveMode === 'split' && ''
            )}
            style={{ minHeight }}
            tabIndex={effectiveMode === 'preview' ? 0 : -1}
            data-markdown-preview-pane={effectiveMode === 'preview' ? 'true' : 'false'}
            onKeyDown={handlePreviewKeyDown}
            onClick={(event) => {
              if (!isCompactLayout || effectiveMode !== 'preview') return
              if (event.target !== event.currentTarget) return
              if (onCompactPreviewBlankTap) {
                onCompactPreviewBlankTap()
                return
              }
              if (!allowCompactPreviewBlankTapToEdit) return
              activateEditMode('edit')
            }}
            onDoubleClick={() => {
              if (allowPreviewQuickEdit && effectiveMode === 'preview') {
                activateEditMode('edit')
              }
            }}
          >
            {allowPreviewQuickEdit && effectiveMode === 'preview' && (
              <button
                type="button"
                onClick={() => activateEditMode('edit')}
                className="absolute right-2 top-2 rounded-md border border-ide-border px-2 py-1 text-[11px] text-ide-muted transition-colors hover:border-ide-accent/40 hover:text-ide-text"
                title="Quick edit (double-click or Ctrl/Cmd+E)"
              >
                Quick Edit
              </button>
            )}
            <CorpusMarkdownPreview
              content={value}
              emptyText={placeholder}
              showLinkCards={false}
              onWikiLinkClick={onLinkClick}
              onTagClick={onTagClick}
              className={clsx(
                'min-h-full',
                isCompactLayout && '!rounded-none !border-0 !bg-transparent !shadow-none !px-0 !py-0'
              )}
            />
          </div>
        )}
      </div>

      {allowCustomProfileManager && (
        <MarkdownCustomProfileModal
          open={customProfileModalOpen}
          onClose={() => setCustomProfileModalOpen(false)}
        />
      )}
    </div>
  )
}

function MarkdownStudio(props: MarkdownStudioProps) {
  if (props.editorEngine === 'document') return <DocumentEditor
    value={props.value ?? ''} onChange={props.onChange} documentId={props.documentId}
    documents={props.documents} tags={props.tags} placeholder={props.placeholder}
    onLinkClick={props.onLinkClick} autoFocus={props.autoFocusOnMount} readOnly={props.initialMode === 'preview'}
  />
  return <MarkdownStudioLegacy {...props} />
}
export default MarkdownStudio

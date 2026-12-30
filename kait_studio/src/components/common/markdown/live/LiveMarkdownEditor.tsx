import { forwardRef, useImperativeHandle, useRef, type CSSProperties } from 'react'
import LiveMarkdownAutocompletePopup from './LiveMarkdownAutocompletePopup'
import LiveMarkdownOverlay from './LiveMarkdownOverlay'
import LiveMarkdownTextarea from './LiveMarkdownTextarea'
import { useLiveMarkdownEditor } from './useLiveMarkdownEditor'
import type { LiveMarkdownEditorHandle, LiveMarkdownEditorProps } from './liveMarkdownTypes'
import type { LiveMarkdownOverlayScrollMapping } from './liveMarkdownScrollGeometry'
import { useLiveMarkdownScrollEndGeometry } from './useLiveMarkdownScrollEndGeometry'

const LiveMarkdownEditor = forwardRef<LiveMarkdownEditorHandle, LiveMarkdownEditorProps>(function LiveMarkdownEditor({
  value,
  onChange,
  placeholder,
  minHeight,
  documents,
  tags,
  onToggleMarkdownMode,
}, ref) {
  const editorRootRef = useRef<HTMLDivElement>(null)
  const overlayScrollMappingRef = useRef<LiveMarkdownOverlayScrollMapping>({ scale: 1 })
  const editor = useLiveMarkdownEditor({
    documents,
    minHeight,
    onChange,
    onToggleMarkdownMode,
    overlayScrollMappingRef,
    tags,
    value,
  })

  const scrollEndPaddingPx = useLiveMarkdownScrollEndGeometry({
    editorRootRef,
    editorValue: editor.editorValue,
    minHeight,
    onOverlayScrollMappingChange: editor.applyOverlayScrollTransform,
    overlayInnerRef: editor.overlayInnerRef,
    overlayScrollMappingRef,
    previewLines: editor.previewLines,
    textareaRef: editor.textareaRef,
  })

  const editorRootStyle = {
    minHeight,
    '--md-live-scroll-end-padding': `${scrollEndPaddingPx}px`,
  } as CSSProperties

  useImperativeHandle(ref, () => ({
    focus: editor.focus,
    insertMarkdown: editor.insertMarkdown,
  }), [editor.focus, editor.insertMarkdown])

  return (
    <div
      ref={editorRootRef}
      className="markdown-live-root markdown-live-editor relative h-full min-h-0 flex-1 overflow-hidden rounded-[18px]"
      data-live-render-mode={editor.liveRenderMode}
      style={editorRootStyle}
    >
      <LiveMarkdownOverlay
        hidden={editor.useInteractionTextLayer}
        innerRef={editor.overlayInnerRef}
        minHeight={minHeight}
        scrollEndPaddingPx={scrollEndPaddingPx}
        placeholder={placeholder}
        previewLines={editor.previewLines}
        showPlaceholder={!editor.isFocused && !editor.editorValue.trim()}
        viewportInsets={editor.viewportInsets}
      />

      <LiveMarkdownTextarea
        editorValue={editor.editorValue}
        isFocused={editor.isFocused}
        minHeight={minHeight}
        onBlur={editor.handleBlur}
        onChange={editor.handleChange}
        onCompositionEnd={editor.handleCompositionEnd}
        onCompositionStart={editor.handleCompositionStart}
        onFocus={editor.handleFocus}
        onKeyDown={editor.handleKeyDown}
        onPaste={editor.handlePaste}
        onPointerDown={editor.handlePointerDown}
        onPointerMove={editor.handlePointerMove}
        onPointerUp={editor.handlePointerUp}
        onScroll={editor.handleScroll}
        onSelect={editor.syncSelectionFromTextarea}
        placeholder={placeholder}
        scrollEndPaddingPx={scrollEndPaddingPx}
        textareaRef={editor.textareaRef}
        useInteractionTextLayer={editor.useInteractionTextLayer}
      />

      {editor.autocomplete && (
        <LiveMarkdownAutocompletePopup
          items={editor.autocomplete.items}
          selectedIndex={editor.selectedAutocompleteIndex}
          onSelect={editor.selectAutocompleteItem}
          type={editor.autocomplete.type}
          position={editor.autocomplete.position}
        />
      )}
    </div>
  )
})

export default LiveMarkdownEditor

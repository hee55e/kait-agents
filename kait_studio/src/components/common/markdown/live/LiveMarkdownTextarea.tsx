import type { CSSProperties } from 'react'
import type { ClipboardEvent, KeyboardEvent, PointerEvent } from 'react'
import {
  buildLiveEditorPaddingStyle,
  buildLiveEditorSharedStyle,
} from './liveMarkdownMetrics'

const LIVE_EDITOR_SHARED_TEXT_STYLE = buildLiveEditorSharedStyle()

interface LiveMarkdownTextareaProps {
  editorValue: string
  minHeight: number
  isFocused: boolean
  scrollEndPaddingPx: number
  onBlur: () => void
  onChange: React.ChangeEventHandler<HTMLTextAreaElement>
  onCompositionEnd: React.CompositionEventHandler<HTMLTextAreaElement>
  onCompositionStart: React.CompositionEventHandler<HTMLTextAreaElement>
  onFocus: () => void
  onKeyDown: (event: KeyboardEvent<HTMLTextAreaElement>) => void
  onPaste: (event: ClipboardEvent<HTMLTextAreaElement>) => void
  onPointerDown: (event: PointerEvent<HTMLTextAreaElement>) => void
  onPointerMove: (event: PointerEvent<HTMLTextAreaElement>) => void
  onPointerUp: (event: PointerEvent<HTMLTextAreaElement>) => void
  onScroll: React.UIEventHandler<HTMLTextAreaElement>
  onSelect: () => void
  placeholder?: string
  textareaRef: React.RefObject<HTMLTextAreaElement | null>
  useInteractionTextLayer: boolean
}

function LiveMarkdownTextarea({
  editorValue,
  minHeight,
  isFocused,
  scrollEndPaddingPx,
  onBlur,
  onChange,
  onCompositionEnd,
  onCompositionStart,
  onFocus,
  onKeyDown,
  onPaste,
  onPointerDown,
  onPointerMove,
  onPointerUp,
  onScroll,
  onSelect,
  placeholder,
  textareaRef,
  useInteractionTextLayer,
}: LiveMarkdownTextareaProps) {
  const liveEditorContentPaddingStyle = buildLiveEditorPaddingStyle(scrollEndPaddingPx) as CSSProperties

  return (
    <textarea
      ref={textareaRef}
      aria-label="Markdown Live Editor"
      data-live-text-visibility={useInteractionTextLayer ? 'visible' : 'transparent'}
      spellCheck={false}
      autoCorrect="off"
      autoCapitalize="off"
      value={editorValue}
      placeholder={isFocused ? '' : placeholder}
      onBlur={onBlur}
      onChange={onChange}
      onCompositionEnd={onCompositionEnd}
      onCompositionStart={onCompositionStart}
      onFocus={onFocus}
      onKeyDown={onKeyDown}
      onPaste={onPaste}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onScroll={onScroll}
      onSelect={onSelect}
      className={`relative z-10 block h-full min-h-full w-full resize-none overflow-auto bg-transparent whitespace-pre-wrap break-words text-ide-text focus:outline-none ${useInteractionTextLayer ? 'selection:bg-ide-accent/25' : 'selection:bg-transparent selection:text-transparent'}`}
      style={{
        ...LIVE_EDITOR_SHARED_TEXT_STYLE,
        ...liveEditorContentPaddingStyle,
        boxSizing: 'border-box',
        border: 0,
        boxShadow: 'none',
        outline: 0,
        minHeight,
        color: useInteractionTextLayer ? undefined : 'transparent',
        WebkitTextFillColor: useInteractionTextLayer ? undefined : 'transparent',
        caretColor: useInteractionTextLayer ? 'var(--accent-primary)' : 'transparent',
        scrollbarGutter: 'stable',
        textDecorationColor: useInteractionTextLayer ? undefined : 'transparent',
      }}
    />
  )
}

export default LiveMarkdownTextarea

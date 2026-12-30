export interface MarkdownStudioDocument {
  id?: string
  name: string
  tags?: string[]
}

export interface MarkdownWrapResult {
  value: string
  selectionFrom: number
  selectionTo: number
}

export interface MarkdownTextEditResult {
  value: string
  selectionFrom: number
  selectionTo: number
}

export interface MarkdownLiveCompletionMatch {
  type: 'wikilink' | 'hashtag'
  from: number
  to: number
  items: AutocompleteItem[]
}

export type MarkdownLivePreviewLineKind =
  | 'paragraph'
  | 'heading'
  | 'task'
  | 'bullet'
  | 'ordered'
  | 'blockquote'
  | 'code'
  | 'code-fence'
  | 'rule'
  | 'math'
  | 'empty'
  | 'table-header'
  | 'table-separator'
  | 'table-row'
  | 'frontmatter'
  | 'footnote-definition'
  | 'reference-definition'
  | 'callout'
  | 'html'

export interface MarkdownLivePreviewLine {
  active: boolean
  depth?: number
  html: string
  kind: MarkdownLivePreviewLineKind
  lineMetric?: LiveMarkdownLineMetric
  selectionRange?: LiveMarkdownLineSelectionRange
}

export interface LiveMarkdownLineSelectionRange {
  endColumn: number
  fullLine: boolean
  startColumn: number
}

export interface LiveMarkdownSelectionRange {
  from: number
  to: number
}

export interface LiveMarkdownLineMetric {
  caretHeightPx: number
  cssClassName?: string
  fontSizePx: number
  lineHeightPx: number
  minHeightPx: number
}

export interface ActiveLineRange {
  start: number
  end: number
}

export interface AutocompleteItem {
  id?: string
  name: string
}

export interface AutocompleteState {
  items: AutocompleteItem[]
  match: MarkdownLiveCompletionMatch
  position: { left: number; top: number }
  type: 'wikilink' | 'hashtag'
}

export interface MarkdownHistorySnapshot {
  selection: { from: number; to: number }
  value: string
}

export interface MarkdownHistoryState {
  entries: MarkdownHistorySnapshot[]
  index: number
}

export interface LiveMarkdownEditorProps {
  value: string
  onChange?: (value: string) => void
  placeholder?: string
  minHeight: number
  documents: MarkdownStudioDocument[]
  tags: string[]
  onToggleMarkdownMode?: () => void
}

export interface LiveMarkdownEditorHandle {
  focus: () => void
  insertMarkdown: (prefix: string, suffix?: string) => void
}

export interface LiveMarkdownViewportInsets {
  right: number
  bottom: number
}

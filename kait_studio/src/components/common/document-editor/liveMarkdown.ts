import { createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import CorpusMarkdownPreview from '../../context_filters/widgets/CorpusMarkdownPreview'
import { Range, StateEffect, StateField, EditorState } from '@codemirror/state'
import { Decoration, EditorView, WidgetType } from '@codemirror/view'
import { syntaxTree } from '@codemirror/language'

class PreviewWidget extends WidgetType {
  private root?: Root
  private observer?: ResizeObserver
  constructor(readonly markdown: string, readonly position: number) { super() }
  eq(other: PreviewWidget) { return other.markdown === this.markdown && other.position === this.position }
  toDOM(view: EditorView) {
    const dom = document.createElement('div')
    dom.className = 'de-block-preview'
    dom.setAttribute('aria-label', 'Rendered block. Click to edit source')
    dom.addEventListener('mousedown', event => {
      if (view.state.readOnly) return
      if ((event.target as HTMLElement).closest('a,button,input')) return
      event.preventDefault(); view.focus()
      view.dispatch({ selection: { anchor: this.position }, effects: editorFocus.of(true) })
    })
    this.root = createRoot(dom)
    if (typeof ResizeObserver !== 'undefined') {
      this.observer = new ResizeObserver(() => view.requestMeasure())
      this.observer.observe(dom)
    }
    queueMicrotask(() => this.root?.render(createElement(CorpusMarkdownPreview, { content: this.markdown, showLinkCards: false, className: 'de-preview-content' })))
    return dom
  }
  destroy() { this.observer?.disconnect(); const root = this.root; this.root = undefined; queueMicrotask(() => root?.unmount()) }
  ignoreEvent() { return true }
}

class TaskWidget extends WidgetType {
  constructor(readonly checked: boolean, readonly position: number) { super() }
  eq(other: TaskWidget) { return other.checked === this.checked && other.position === this.position }
  toDOM(view: EditorView) {
    const input = document.createElement('input')
    input.type = 'checkbox'; input.checked = this.checked; input.disabled = view.state.readOnly
    input.setAttribute('aria-label', 'Toggle task')
    input.addEventListener('change', () => view.dispatch({ changes: { from: this.position, to: this.position + 3, insert: input.checked ? '[x]' : '[ ]' }, userEvent: 'input' }))
    return input
  }
  ignoreEvent() { return true }
}

export const editorFocus = StateEffect.define<boolean>()
const focused = StateField.define({ create: () => false, update(value, tr) { for (const effect of tr.effects) if (effect.is(editorFocus)) return effect.value; return value } })

// Decorations never serialize HTML back into Markdown. Unknown constructs stay source.
export function liveDecorations(state: EditorState) {
  const ranges: Range<Decoration>[] = []
  const selection = state.selection
  for (let number = 1; number <= state.doc.lines; number++) {
    const line = state.doc.line(number)
    if (!line.text && !state.selection.ranges.some(r => r.from <= line.to && r.to >= line.from)) {
      ranges.push(Decoration.line({ class: 'de-blank-line' }).range(line.from))
    }
  }
  const active = (from: number, to: number) => state.field(focused, false) === true && selection.ranges.some(r => {
    const start = state.doc.lineAt(r.from).from, end = state.doc.lineAt(r.to).to
    return from <= end && to >= start
  })
  syntaxTree(state).iterate({ enter(node) {
    const { name, from, to } = node
    if (node.node.parent?.name === 'Document' && active(from, to)) {
      ranges.push(Decoration.line({ class: 'de-selected-block' }).range(state.doc.lineAt(from).from))
    }
    const raw = state.doc.sliceString(from, to)
    const complex = /^(Table|FencedCode|CodeBlock|HTMLBlock|HorizontalRule)$/.test(name)
      || (name === 'Paragraph' && (/^!\[/.test(raw) || /^\$\$/.test(raw)))
      || (name === 'Blockquote' && /^>\s*\[!/.test(raw))
    if (complex && !active(from, to)) {
      ranges.push(Decoration.replace({ widget: new PreviewWidget(raw, from), block: true }).range(from, to))
      return false
    }
    if (name === 'ListMark' && !active(from, to) && /^[-+*]$/.test(raw)) ranges.push(Decoration.mark({ class: 'de-list-bullet' }).range(from, to))
    if (/^(FencedCode|CodeBlock|HTMLBlock)$/.test(name)) {
      for (let pos = state.doc.lineAt(from).from; pos <= to;) {
        const line = state.doc.lineAt(pos)
        ranges.push(Decoration.line({ class: name === 'HTMLBlock' ? 'de-html' : 'de-code-block' }).range(line.from))
        if (line.to >= to || line.number === state.doc.lines) break
        pos = line.to + 1
      }
      return false
    }
    if (/^ATXHeading[1-6]$/.test(name)) ranges.push(Decoration.line({ class: `de-h${name.slice(-1)}` }).range(state.doc.lineAt(from).from))
    if (name === 'Blockquote') ranges.push(Decoration.line({ class: 'de-quote' }).range(state.doc.lineAt(from).from))
    const marks: Record<string, string> = { StrongEmphasis: 'de-strong', Emphasis: 'de-em', InlineCode: 'de-inline-code', Strikethrough: 'de-strike', Link: 'de-link' }
    if (marks[name]) ranges.push(Decoration.mark({ class: marks[name] }).range(from, to))
    if (!active(from, to)) {
      if (/^(HeaderMark|EmphasisMark|CodeMark|StrikethroughMark|QuoteMark|LinkMark)$/.test(name)) ranges.push(Decoration.replace({}).range(from, to))
      if (name === 'URL' && node.node.parent?.name === 'Link') ranges.push(Decoration.replace({}).range(from, to))
      if (name === 'TaskMarker') ranges.push(Decoration.replace({ widget: new TaskWidget(state.doc.sliceString(from, to).toLowerCase() === '[x]', from) }).range(from, to))
    }
    return undefined
  } })
  return Decoration.set(ranges, true)
}
const decorations = StateField.define({
  create: liveDecorations,
  update(value, tr) { return tr.docChanged || tr.selection || tr.effects.some(e => e.is(editorFocus)) ? liveDecorations(tr.state) : value },
  provide: field => EditorView.decorations.from(field),
})

export const liveMarkdown = [focused, decorations]

export function blockRange(state: EditorState) {
  const pos = state.selection.main.head
  let node = syntaxTree(state).resolveInner(pos, -1)
  while (node.parent && node.parent.name !== 'Document') node = node.parent
  return node.name === 'Document' ? { from: state.doc.lineAt(pos).from, to: state.doc.lineAt(pos).to } : { from: state.doc.lineAt(node.from).from, to: state.doc.lineAt(node.to).to }
}
export function moveBlock(view: EditorView, direction: -1 | 1) {
  if (view.state.readOnly) return false
  const state = view.state, blocks: { from: number; to: number }[] = []
  const cursor = syntaxTree(state).cursor()
  if (cursor.firstChild()) do { blocks.push({ from: cursor.from, to: cursor.to }) } while (cursor.nextSibling())
  const position = state.selection.main.head
  const index = blocks.findIndex(b => position >= b.from && position <= b.to)
  const otherIndex = index + direction
  if (index < 0 || otherIndex < 0 || otherIndex >= blocks.length) return false
  const left = blocks[Math.min(index, otherIndex)], right = blocks[Math.max(index, otherIndex)]
  const a = state.doc.sliceString(left.from, left.to), gap = state.doc.sliceString(left.to, right.from), b = state.doc.sliceString(right.from, right.to)
  const selected = blocks[index]
  const offset = position - selected.from
  const anchor = direction === -1 ? left.from + offset : left.from + b.length + gap.length + offset
  view.dispatch({ changes: { from: left.from, to: right.to, insert: b + gap + a }, selection: { anchor }, userEvent: 'move' })
  view.focus(); return true
}

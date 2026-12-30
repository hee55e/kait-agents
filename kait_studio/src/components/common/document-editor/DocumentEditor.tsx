import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { ArrowDown, ArrowUp, Bold, ChevronDown, Code, CopyPlus, Ellipsis, Eye, Italic, Plus } from 'lucide-react'
import { Compartment, EditorState, EditorSelection, Text, Transaction } from '@codemirror/state'
import { EditorView, drawSelection, keymap, placeholder as editorPlaceholder } from '@codemirror/view'
import { defaultKeymap, history, historyKeymap } from '@codemirror/commands'
import { markdown, markdownKeymap } from '@codemirror/lang-markdown'
import { GFM } from '@lezer/markdown'
import { autocompletion, completionKeymap, type CompletionContext } from '@codemirror/autocomplete'
import { editorFocus, liveMarkdown, blockRange, moveBlock } from './liveMarkdown'
import './DocumentEditor.css'

export interface DocumentEditorProps {
  value: string
  onChange?: (value: string) => void
  documentId?: string
  placeholder?: string
  documents?: { id?: string; name: string }[]
  tags?: string[]
  onLinkClick?: (link: string) => void
  autoFocus?: boolean
  readOnly?: boolean
}
export const blockCommands = [
  { label: 'Heading 1', insert: '# ' }, { label: 'Heading 2', insert: '## ' },
  { label: 'Heading 3', insert: '### ' }, { label: 'Bullet list', insert: '- ' },
  { label: 'Numbered list', insert: '1. ' }, { label: 'Task list', insert: '- [ ] ' },
  { label: 'Quote', insert: '> ' }, { label: 'Code block', insert: '```\n\n```' },
  { label: 'Table', insert: '| Column | Column |\n| --- | --- |\n|  |  |' },
  { label: 'Divider', insert: '---\n' },
]
export function wrapSelection(view: EditorView, prefix: string, suffix = prefix) {
  if (view.state.readOnly) return false
  view.dispatch(view.state.changeByRange(range => ({
    changes: [{ from: range.from, insert: prefix }, { from: range.to, insert: suffix }],
    range: EditorSelection.range(range.from + prefix.length, range.to + prefix.length),
  })))
  view.focus(); return true
}
function BlockActions({ onMove, onDuplicate }: {
  onMove: (direction: -1 | 1) => void
  onDuplicate: () => void
}) {
  const id = useId()
  const trigger = useRef<HTMLButtonElement>(null)
  const panel = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(false)
  const position = () => {
    const anchor = trigger.current?.getBoundingClientRect()
    const menu = panel.current
    if (!anchor || !menu) return
    const viewport = document.documentElement
    const gutter = 8
    const gap = 5
    const width = Math.min(190, viewport.clientWidth - gutter * 2)
    const below = viewport.clientHeight - anchor.bottom - gap - gutter
    const above = anchor.top - gap - gutter
    const opensUp = below < 124 && above > below
    menu.style.width = `${width}px`
    menu.style.left = `${Math.max(gutter, Math.min(anchor.left, viewport.clientWidth - width - gutter))}px`
    menu.style.maxHeight = `${Math.max(0, opensUp ? above : below)}px`
    menu.style.top = opensUp ? 'auto' : `${anchor.bottom + gap}px`
    menu.style.bottom = opensUp ? `${viewport.clientHeight - anchor.top + gap}px` : 'auto'
  }
  useEffect(() => {
    if (!open) return
    window.addEventListener('resize', position)
    window.addEventListener('scroll', position, true)
    return () => {
      window.removeEventListener('resize', position)
      window.removeEventListener('scroll', position, true)
    }
  }, [open])
  const run = (action: () => void) => {
    panel.current?.hidePopover()
    action()
  }
  return <>
    <button ref={trigger} type="button" className="de-control" popoverTarget={id} aria-controls={id} aria-expanded={open} aria-label="Block actions" title="Block actions">
      <Ellipsis size={15} aria-hidden="true" /><span className="de-control-label">Block actions</span>
    </button>
    <div
      ref={panel} id={id} popover="auto" className="de-action-panel" role="group" aria-label="Block actions"
      onBeforeToggle={event => { if (event.newState === 'open') position() }}
      onToggle={event => {
        const next = event.newState === 'open'
        setOpen(next)
        if (next) panel.current?.querySelector('button')?.focus({ preventScroll: true })
      }}
    >
      <button type="button" onClick={() => run(() => onMove(-1))}><ArrowUp size={15} aria-hidden="true" />Move block up</button>
      <button type="button" onClick={() => run(() => onMove(1))}><ArrowDown size={15} aria-hidden="true" />Move block down</button>
      <button type="button" onClick={() => run(onDuplicate)}><CopyPlus size={15} aria-hidden="true" />Duplicate block</button>
    </div>
  </>
}

export default function DocumentEditor({ value, onChange, documentId = 'document', placeholder = 'Write a document…', documents = [], tags = [], onLinkClick, autoFocus, readOnly = false }: DocumentEditorProps) {
  const mount = useRef<HTMLDivElement>(null), viewRef = useRef<EditorView | null>(null)
  const latest = useRef({ onChange, documents, tags, onLinkClick }); latest.current = { onChange, documents, tags, onLinkClick }
  const [source, setSource] = useState(false)
  const [pendingExternal, setPendingExternal] = useState<string | null>(null)
  const composingExternal = useRef<string | null>(null)
  const showDeferredExternal = () => {
    const deferred = composingExternal.current
    if (deferred !== null) { composingExternal.current = null; setPendingExternal(deferred) }
  }
  const historyMode = useRef(new Compartment())
  const lineEnding = useRef(new Compartment())
  const editability = useRef(new Compartment())
  const mode = useRef(new Compartment())
  const latestValue = useRef(value); latestValue.current = value
  const lastEmitted = useRef(value)
  const toggle = useRef(() => {}); toggle.current = () => setSource(current => !current)
  useLayoutEffect(() => {
    if (!mount.current) return
    const initialValue = latestValue.current
    lastEmitted.current = initialValue
    // CRLF is a document property, not an HTML serialization side effect.
    const separator = initialValue.includes('\r\n') ? '\r\n' : '\n'
    const complete = (context: CompletionContext) => {
      const slash = context.matchBefore(/\/[^\s/]*$/)
      if (slash && /^\s*$/.test(context.state.doc.sliceString(context.state.doc.lineAt(slash.from).from, slash.from))) return {
        from: slash.from, options: blockCommands.map(c => ({ label: c.label, apply: c.insert, type: 'keyword' })),
      }
      const wiki = context.matchBefore(/\[\[[^\]\n]*$/)
      if (wiki) return { from: wiki.from, options: latest.current.documents.map(d => ({ label: d.name, apply: `[[${d.name}]]`, type: 'text' })) }
      const tag = context.matchBefore(/#[\w\uAC00-\uD7A3-]*$/)
      return tag ? { from: tag.from, options: latest.current.tags.map(t => ({ label: t, apply: `#${t}`, type: 'text' })) } : null
    }
    const view = new EditorView({ parent: mount.current, state: EditorState.create({ doc: initialValue, extensions: [
      lineEnding.current.of(EditorState.lineSeparator.of(separator)),
      editability.current.of([EditorState.readOnly.of(readOnly), EditorView.editable.of(!readOnly)]), historyMode.current.of(history()), drawSelection(), EditorView.lineWrapping,
      markdown({ extensions: GFM }), mode.current.of(liveMarkdown),
      editorPlaceholder(placeholder),
      EditorView.contentAttributes.of({ 'aria-label': 'Document editor', spellcheck: 'true', role: 'textbox', 'aria-multiline': 'true' }),
      autocompletion({ override: [complete] }),
      keymap.of([
        { key: 'Mod-b', run: v => wrapSelection(v, '**') },
        { key: 'Mod-i', run: v => wrapSelection(v, '*') },
        { key: 'Mod-Shift-c', run: v => wrapSelection(v, '`') },
        { key: 'Mod-e', run: () => { toggle.current(); return true } },
        { key: 'Alt-ArrowUp', run: v => moveBlock(v, -1) },
        { key: 'Alt-ArrowDown', run: v => moveBlock(v, 1) },
        ...completionKeymap, ...markdownKeymap, ...defaultKeymap, ...historyKeymap,
      ]),
      EditorView.domEventHandlers({
        focus(_event, v) { v.dispatch({ effects: editorFocus.of(true) }); return false },
        blur(_event, v) { v.dispatch({ effects: editorFocus.of(false) }); return false },
        compositionend() {
          // Give the input observer its final composition transaction before exposing conflict.
          setTimeout(showDeferredExternal, 0)
          return false
        },
        click(event, v) {
        if (!(event.ctrlKey || event.metaKey)) return false
        const pos = v.posAtCoords({ x: event.clientX, y: event.clientY })
        if (pos === null) return false
        const line = v.state.doc.lineAt(pos)
        for (const match of line.text.matchAll(/\[\[([^\]]+)\]\]/g)) {
          if (pos >= line.from + match.index! && pos <= line.from + match.index! + match[0].length) { latest.current.onLinkClick?.(match[1]); return true }
        }
        return false
      } }),
      EditorView.updateListener.of(update => {
        if (update.docChanged && !update.transactions.some(t => t.annotation(Transaction.addToHistory) === false)) {
          const text = update.state.sliceDoc(); lastEmitted.current = text; latest.current.onChange?.(text)
        }
      }),
    ] }) })
    viewRef.current = view
    if (autoFocus) view.focus()
    return () => { view.destroy(); viewRef.current = null }
  }, [documentId])
  useEffect(() => {
    const view = viewRef.current
    if (!view || value === lastEmitted.current || value === view.state.sliceDoc()) return
    if (view.composing) { composingExternal.current = value; setPendingExternal(value); return } // Resolve explicitly after IME, never discard its final input.
    lastEmitted.current = value
    view.dispatch({ effects: lineEnding.current.reconfigure(EditorState.lineSeparator.of(value.includes('\r\n') ? '\r\n' : '\n')) })
    // External replacement invalidates prior undo, which must not resurrect AI-stale content.
    const start = view.state.doc.toString(), end = value.replace(/\r\n/g, '\n')
    let from = 0; while (from < start.length && from < end.length && start[from] === end[from]) from++
    let oldTo = start.length, newTo = end.length
    while (oldTo > from && newTo > from && start[oldTo - 1] === end[newTo - 1]) { oldTo--; newTo-- }
    view.dispatch({ effects: historyMode.current.reconfigure([]) })
    view.dispatch({ changes: { from, to: oldTo, insert: Text.of(end.slice(from, newTo).split('\n')) }, annotations: Transaction.addToHistory.of(false) })
    view.dispatch({ effects: historyMode.current.reconfigure(history()) })
  }, [value])
  useEffect(() => {
    const view = viewRef.current
    if (!view) return
    const anchor = view.state.selection.main.head
    view.dispatch({ effects: mode.current.reconfigure(source ? [] : liveMarkdown) })
    // Reflow is asynchronous (widgets/fonts/wrapping). Re-anchor the selection,
    // not the old pixel scrollTop, after the new layout has been measured.
    let second = 0
    const first = requestAnimationFrame(() => {
      view.requestMeasure()
      second = requestAnimationFrame(() => {
        if (viewRef.current === view) view.dispatch({ effects: EditorView.scrollIntoView(anchor, { y: 'nearest' }) })
      })
    })
    return () => { cancelAnimationFrame(first); cancelAnimationFrame(second) }
  }, [source, documentId])
  useEffect(() => { viewRef.current?.dispatch({ effects: editability.current.reconfigure([EditorState.readOnly.of(readOnly), EditorView.editable.of(!readOnly)]) }) }, [readOnly, documentId])
  const act = (fn: (view: EditorView) => unknown) => { if (!readOnly && viewRef.current && !viewRef.current.composing) fn(viewRef.current) }
  const insertBlock = (insert: string) => act(view => {
    const line = view.state.doc.lineAt(view.state.selection.main.head)
    view.dispatch({ changes: { from: line.from, to: line.from, insert }, selection: { anchor: line.from + insert.length }, userEvent: 'input' }); view.focus()
  })
  const duplicateBlock = () => act(view => {
    const range = blockRange(view.state)
    const text = view.state.doc.sliceString(range.from, range.to)
    view.dispatch({ changes: { from: range.to, insert: '\n\n' + text }, userEvent: 'input' })
    view.focus()
  })
  return <div className="document-editor" data-source={source} data-read-only={readOnly}>
    {pendingExternal !== null && <div role="alert" className="document-editor-hint">The document changed during composition. Your input is preserved.
      <button type="button" onClick={() => { latest.current.onChange?.(viewRef.current?.state.sliceDoc() ?? value); setPendingExternal(null) }}>Keep my input</button>
      <button type="button" onClick={() => { const v = viewRef.current; if (v) { v.dispatch({ effects: lineEnding.current.reconfigure(EditorState.lineSeparator.of(pendingExternal.includes('\r\n') ? '\r\n' : '\n')) }); v.dispatch({ effects: historyMode.current.reconfigure([]) }); v.dispatch({ changes: { from: 0, to: v.state.doc.length, insert: Text.of(pendingExternal.replace(/\r\n/g, '\n').split('\n')) }, annotations: Transaction.addToHistory.of(false) }); v.dispatch({ effects: historyMode.current.reconfigure(history()) }); lastEmitted.current = pendingExternal; latest.current.onChange?.(pendingExternal) }; setPendingExternal(null) }}>Use external version</button>
    </div>}
    <div className="document-editor-toolbar" role="group" aria-label="Document formatting">
      {!readOnly && <>
        <div className="de-format-group" onMouseDown={event => event.preventDefault()}>
          <button type="button" className="de-control de-icon-control" aria-label="Bold" title="Bold (Ctrl/Cmd+B)" onClick={() => act(v => wrapSelection(v, '**'))}><Bold size={15} aria-hidden="true" /></button>
          <button type="button" className="de-control de-icon-control" aria-label="Italic" title="Italic (Ctrl/Cmd+I)" onClick={() => act(v => wrapSelection(v, '*'))}><Italic size={15} aria-hidden="true" /></button>
          <button type="button" className="de-control de-icon-control" aria-label="Inline code" title="Inline code (Ctrl/Cmd+Shift+C)" onClick={() => act(v => wrapSelection(v, '`'))}><Code size={15} aria-hidden="true" /></button>
        </div>
        <div className="de-insert-control">
          <span className="de-control" aria-hidden="true"><Plus size={14} /><span className="de-control-label">Block</span><ChevronDown size={12} /></span>
          <select aria-label="Insert block" title="Insert block" value="" onChange={event => insertBlock(event.target.value)}>
            <option value="" disabled>Insert block</option>{blockCommands.map(command => <option key={command.label} value={command.insert}>{command.label}</option>)}
          </select>
        </div>
        <BlockActions onMove={direction => act(view => { moveBlock(view, direction); view.focus() })} onDuplicate={duplicateBlock} />
      </>}
      <button type="button" className="de-control de-mode" aria-label={source ? 'Live Preview' : 'Markdown source'} aria-pressed={source} title="Toggle Markdown source (Ctrl/Cmd+E)" onClick={() => setSource(!source)}>
        {source ? <Eye size={15} aria-hidden="true" /> : <Code size={15} aria-hidden="true" />}
        <span className="de-control-label">{source ? 'Live preview' : 'Markdown source'}</span>
      </button>
    </div>
    <div ref={mount} className="document-editor-mount" />
    <div className="document-editor-hint">/ blocks | [[ documents | Ctrl/Cmd+B bold | Alt+Up/Down move block</div>
  </div>
}

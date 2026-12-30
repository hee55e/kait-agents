import { useCallback, useMemo, useRef, useState, type ChangeEvent } from 'react'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'
import type { Edge, Node } from '@xyflow/react'
import useStore from '../../../stores/useStore'
import type { AwaitDependency, EdgeData, NodeData, NodeMeta } from '../../../stores/graphStore'
import {
  buildExpressionContextMaps,
  buildLLMExpressionCatalog,
  getCatalogChipClassName,
  type ExpressionCatalogCategory,
  type ExpressionCatalogItem,
} from '../../../features/expression/catalog'
import ExpressionRenderer from './ExpressionRenderer'

interface ExpressionTemplateEditorProps {
  nodeId: string
  value?: string
  onChange: (value: string) => void
  rows?: number
  placeholder?: string
  className?: string
  title?: string
}

interface StoreSlice {
  nodes: Node<NodeData>[]
  edges: Edge<EdgeData>[]
  nodeMetaMap: Record<string, NodeMeta>
  awaitDependencyMap: Record<string, AwaitDependency[]>
}

function ExpressionTemplateEditor({
  nodeId,
  value,
  onChange,
  rows = 4,
  placeholder = 'Example: daeum Analyze: ${input}',
  className,
  title = 'Dynamic Expression Catalog',
}: ExpressionTemplateEditorProps) {
  const { nodes, edges, nodeMetaMap, awaitDependencyMap } = useStore((state) => ({
    nodes: (state as unknown as StoreSlice).nodes,
    edges: (state as unknown as StoreSlice).edges,
    nodeMetaMap: (state as unknown as StoreSlice).nodeMetaMap,
    awaitDependencyMap: (state as unknown as StoreSlice).awaitDependencyMap,
  }), shallow)

  const [query, setQuery] = useState('')
  const [editorMode, setEditorMode] = useState<'render' | 'raw'>('render')
  const textareaRef = useRef<HTMLTextAreaElement | null>(null)
  const normalizedValue = typeof value === 'string' ? value : ''

  const catalog = useMemo(() => buildLLMExpressionCatalog({
    targetNodeId: nodeId,
    nodes,
    edges,
    nodeMetaMap,
    awaitDependencyMap,
  }), [nodeId, nodes, edges, nodeMetaMap, awaitDependencyMap])

  const filteredCatalog = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return catalog
    return catalog.filter((item) =>
      item.pattern.toLowerCase().includes(q) ||
      item.description.toLowerCase().includes(q) ||
      (item.display || '').toLowerCase().includes(q)
    )
  }, [catalog, query])

  const groupedCatalog = useMemo(() => {
    const groups: Array<{ key: ExpressionCatalogCategory; label: string; items: ExpressionCatalogItem[] }> = [
      { key: 'core', label: 'Core', items: [] },
      { key: 'await', label: 'Await Dependencies', items: [] },
      { key: 'node', label: 'Node References', items: [] },
    ]
    filteredCatalog.forEach((item) => {
      const group = groups.find((entry) => entry.key === item.category)
      if (!group) return
      group.items.push(item)
    })
    return groups.filter((group) => group.items.length > 0)
  }, [filteredCatalog])

  const { nodeLabelMap, nodeTypeMap, awaitLabelMap } = useMemo(
    () => buildExpressionContextMaps({
      targetNodeId: nodeId,
      nodes,
      nodeMetaMap,
      awaitDependencyMap,
    }),
    [nodeId, nodes, nodeMetaMap, awaitDependencyMap]
  )

  const insertExpression = useCallback((expression: string) => {
    const textarea = textareaRef.current
    const fallbackCursor = normalizedValue.length
    const start = textarea?.selectionStart ?? fallbackCursor
    const end = textarea?.selectionEnd ?? fallbackCursor
    const nextValue = `${normalizedValue.slice(0, start)}${expression}${normalizedValue.slice(end)}`
    onChange(nextValue)

    requestAnimationFrame(() => {
      if (!textarea) return
      const cursor = start + expression.length
      textarea.focus()
      textarea.setSelectionRange(cursor, cursor)
    })
  }, [normalizedValue, onChange])

  return (
    <div className={clsx('space-y-2', className)}>
      <div className="flex items-center justify-between">
        <span className="text-[11px] font-semibold uppercase tracking-wider">
          Template View
        </span>
        <div className="inline-flex items-center rounded-md border border-ide-border p-0.5">
          <button
            type="button"
            onClick={() => setEditorMode('render')}
            className={clsx(
              'px-2 py-0.5 text-[11px] rounded transition-colors',
              editorMode === 'render' ? 'bg-ide-accent text-white' : 'hover:text-ide-text'
            )}
          >
            Label render
          </button>
          <button
            type="button"
            onClick={() => setEditorMode('raw')}
            className={clsx(
              'px-2 py-0.5 text-[11px] rounded transition-colors',
              editorMode === 'raw' ? 'bg-ide-accent text-white' : 'hover:text-ide-text'
            )}
          >
            Raw (ID)
          </button>
        </div>
      </div>

      {editorMode === 'raw' ? (
        <textarea
          ref={textareaRef}
          value={normalizedValue}
          onChange={(e: ChangeEvent<HTMLTextAreaElement>) => onChange(e.target.value)}
          rows={rows}
          placeholder={placeholder}
          className="input resize-y min-h-[100px] font-mono text-sm leading-relaxed"
        />
      ) : (
        <div className="rounded-lg border border-ide-border p-2.5">
          <ExpressionRenderer
            template={normalizedValue}
            nodeLabelMap={nodeLabelMap}
            nodeTypeMap={nodeTypeMap}
            awaitLabelMap={awaitLabelMap}
          />
        </div>
      )}

      <div className="space-y-2">
        <div className="flex items-center justify-between">
          <span className="text-[11px] font-semibold uppercase tracking-wider">
            {title}
          </span>
          <span className="text-[11px]">Insert at cursor position on click</span>
        </div>
        <input
          type="text"
          value={query}
          onChange={(e: ChangeEvent<HTMLInputElement>) => setQuery(e.target.value)}
          placeholder="Search expressions (${await.node_id}, ${node_id.field})"
          className="input h-8 text-xs font-mono"
        />
        <div className="max-h-44 overflow-y-auto rounded-lg border border-ide-border p-2 space-y-2">
          {groupedCatalog.length === 0 && (
            <p className="text-xs px-1 py-0.5">No search results found.</p>
          )}
          {groupedCatalog.map((group) => (
            <div key={group.key} className="space-y-1">
              <p className="text-[10px] uppercase tracking-wider px-1">
                {group.label}
              </p>
              <div className="flex flex-wrap gap-1.5">
                {group.items.map((item) => (
                  <button
                    key={item.pattern}
                    type="button"
                    onMouseDown={(event) => {
                      event.preventDefault()
                      insertExpression(item.pattern)
                    }}
                    className={clsx(
                      'px-1.5 py-0.5 text-xs rounded transition-colors font-mono',
                      getCatalogChipClassName(item)
                    )}
                    title={`${item.description}\nExpression: ${item.pattern}`}
                  >
                    {item.display || item.pattern}
                  </button>
                ))}
              </div>
            </div>
          ))}
        </div>
      </div>

      {editorMode === 'raw' && (
        <div className="rounded-lg border border-ide-border p-2.5 space-y-1.5">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-wider">
              Expression Render Preview
            </span>
            <span className="text-[11px]">Label/type-based visualization</span>
          </div>
          <ExpressionRenderer
            template={normalizedValue}
            nodeLabelMap={nodeLabelMap}
            nodeTypeMap={nodeTypeMap}
            awaitLabelMap={awaitLabelMap}
          />
        </div>
      )}
    </div>
  )
}

export default ExpressionTemplateEditor

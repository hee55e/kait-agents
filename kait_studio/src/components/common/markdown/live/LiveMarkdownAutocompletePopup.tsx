import clsx from 'clsx'
import { FileText, Hash } from 'lucide-react'
import type { AutocompleteItem } from './liveMarkdownTypes'

interface LiveMarkdownAutocompletePopupProps {
  items: AutocompleteItem[]
  onSelect: (item: AutocompleteItem) => void
  position: { left: number; top: number }
  selectedIndex: number
  type: 'wikilink' | 'hashtag'
}

function LiveMarkdownAutocompletePopup({ items, selectedIndex, onSelect, type, position }: LiveMarkdownAutocompletePopupProps) {
  if (items.length === 0) return null

  return (
    <div
      className="absolute z-50 min-w-[220px] max-w-[320px] overflow-hidden rounded-lg border border-ide-border bg-ide-panel"
      style={{ left: position.left, top: position.top }}
    >
      <div className="border-b border-ide-border px-3 py-1.5 text-[11px] uppercase tracking-[0.08em] text-ide-muted">
        {type === 'wikilink' ? 'Document link' : 'Tag'}
      </div>
      <div className="max-h-56 overflow-y-auto py-1">
        {items.map((item, index) => (
          <button
            key={item.id || item.name}
            type="button"
            className={clsx(
              'flex w-full items-center gap-2 px-3 py-1.5 text-left text-sm transition-colors',
              index === selectedIndex
                ? 'text-ide-accent'
                : 'text-ide-text'
            )}
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => onSelect(item)}
          >
            {type === 'wikilink' ? (
              <FileText size={14} className="shrink-0 text-ide-muted" />
            ) : (
              <Hash size={14} className="shrink-0 text-ide-muted" />
            )}
            <span className="truncate">{item.name}</span>
          </button>
        ))}
      </div>
    </div>
  )
}

export default LiveMarkdownAutocompletePopup

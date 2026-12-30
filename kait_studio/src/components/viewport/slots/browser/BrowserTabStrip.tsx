import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { File, Globe2, Plus, X } from 'lucide-react'
import type { RetainedBrowserTab } from './useRetainedBrowserTabs'
import './BrowserTabStrip.css'

interface BrowserTabStripProps {
  tabs: readonly RetainedBrowserTab[]
  activeSlotId: string
  backgroundActivitySlotId: string | null
  onSelect: (slotId: string) => Promise<unknown>
  onClose: (slotId: string) => Promise<unknown>
  onNew: () => Promise<unknown>
}

function tabLabel(tab: RetainedBrowserTab): string {
  const title = tab.title.trim()
  if (title && title !== 'about:blank' && title !== 'New tab') return title
  if (!tab.src || tab.src === 'about:blank') return 'New tab'
  try { return new URL(tab.src).hostname || 'Untitled tab' } catch { return 'Untitled tab' }
}

/** Presentation only: retained guests, target generations and selection stay in the hook. */
export default function BrowserTabStrip({ tabs, activeSlotId, backgroundActivitySlotId, onSelect, onClose, onNew }: BrowserTabStripProps) {
  const trackRef = useRef<HTMLDivElement>(null)
  const tabRefs = useRef(new Map<string, HTMLButtonElement>())
  const newRef = useRef<HTMLButtonElement>(null)
  const [focusedId, setFocusedId] = useState(activeSlotId)
  const [creating, setCreating] = useState(false)
  const rovingId = tabs.some(tab => tab.slotId === focusedId) ? focusedId
    : tabs.some(tab => tab.slotId === activeSlotId) ? activeSlotId : tabs[0]?.slotId

  // Scroll only this strip, never the surrounding pane/document. Background AI work
  // must neither steal focus nor keep scrolling the human's tab rail.
  const reveal = (id: string) => {
    const track = trackRef.current
    const item = tabRefs.current.get(id)?.parentElement
    if (!track || !item) return
    const bounds = track.getBoundingClientRect()
    const tabBounds = item.getBoundingClientRect()
    if (tabBounds.left < bounds.left) track.scrollLeft -= bounds.left - tabBounds.left
    else if (tabBounds.right > bounds.right) track.scrollLeft += tabBounds.right - bounds.right
  }
  useEffect(() => {
    reveal(activeSlotId)
    // A programmatic selection changes the re-entry tab, not keyboard focus.
    if (!trackRef.current?.contains(document.activeElement)) setFocusedId(activeSlotId)
  }, [activeSlotId])

  const focusTab = (id: string) => {
    setFocusedId(id)
    tabRefs.current.get(id)?.focus({ preventScroll: true })
    reveal(id)
  }
  const close = async (id: string, source: HTMLElement) => {
    const index = tabs.findIndex(tab => tab.slotId === id)
    const neighbour = tabs[index + 1] || tabs[index - 1]
    const ownedFocus = source === document.activeElement
    await onClose(id)
    // The hook deliberately does NOT select a neighbour on close. Restore only
    // keyboard focus after the removed control unmounts; never transfer AI control.
    requestAnimationFrame(() => {
      if (ownedFocus && !source.isConnected && (document.activeElement === document.body || document.activeElement === null)) {
        if (neighbour && tabRefs.current.has(neighbour.slotId)) focusTab(neighbour.slotId)
        else newRef.current?.focus()
      }
    })
  }
  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    let next: number | undefined
    if (event.key === 'ArrowRight') next = (index + 1) % tabs.length
    if (event.key === 'ArrowLeft') next = (index - 1 + tabs.length) % tabs.length
    if (event.key === 'Home') next = 0
    if (event.key === 'End') next = tabs.length - 1
    if (next !== undefined) { event.preventDefault(); focusTab(tabs[next].slotId) }
    if (event.key === 'Delete') { event.preventDefault(); void close(tabs[index].slotId, event.currentTarget) }
    // Manual activation: native Enter/Space click selects. Arrow browsing is safe
    // while another actor works and while desktop selection awaits acknowledgement.
  }
  const create = async () => {
    if (creating || tabs.length >= 16) return
    setCreating(true)
    try { await onNew() } finally { setCreating(false) }
  }

  return (
    <div className="browser-tab-strip" data-testid="browser-tab-strip">
      <div ref={trackRef} role="tablist" aria-label="Browser tabs" aria-orientation="horizontal" className="browser-tab-strip__track">
        {tabs.map((tab, index) => {
          const selected = activeSlotId === tab.slotId
          const label = tabLabel(tab)
          const blank = label === 'New tab' && (!tab.src || tab.src === 'about:blank')
          const aiActive = backgroundActivitySlotId === tab.slotId && !selected
          return (
            <div key={tab.slotId} role="presentation" className="browser-tab-strip__item" data-selected={selected}>
              <button
                ref={node => { if (node) tabRefs.current.set(tab.slotId, node); else tabRefs.current.delete(tab.slotId) }}
                type="button" role="tab" aria-selected={selected} aria-label={label}
                tabIndex={rovingId === tab.slotId ? 0 : -1}
                title={aiActive ? `${label} — AI is working in this tab` : label}
                className="browser-tab-strip__tab"
                onFocus={() => { setFocusedId(tab.slotId); reveal(tab.slotId) }}
                onKeyDown={event => onKeyDown(event, index)}
                onClick={() => { void onSelect(tab.slotId) }}
              >
                <span className="browser-tab-strip__icon" aria-hidden="true">
                  {blank ? <File size={14} strokeWidth={1.7} /> : <Globe2 size={14} strokeWidth={1.7} />}
                  {aiActive && <span data-testid="browser-tab-ai-activity" title="AI is working in this tab" className="browser-tab-strip__activity" />}
                </span>
                <span className="browser-tab-strip__title">{label}</span>
                {aiActive && <span className="sr-only">AI is working in this tab</span>}
              </button>
              <button type="button" className="browser-tab-strip__close" aria-label={`Close ${label}`} title={`Close ${label}`}
                tabIndex={rovingId === tab.slotId ? 0 : -1}
                onClick={event => { event.stopPropagation(); void close(tab.slotId, event.currentTarget) }}>
                <X size={12} strokeWidth={1.8} aria-hidden="true" />
              </button>
            </div>
          )
        })}
      </div>
      <button ref={newRef} type="button" aria-label="New browser tab" className="browser-tab-strip__new"
        title={tabs.length >= 16 ? 'Tab limit reached (16)' : 'New browser tab'}
        disabled={tabs.length >= 16 || creating} aria-busy={creating || undefined} onClick={() => { void create() }}>
        <Plus size={16} strokeWidth={1.8} aria-hidden="true" />
      </button>
    </div>
  )
}

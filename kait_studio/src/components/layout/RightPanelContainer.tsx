import React, {
  useState,
  useEffect,
  useRef,
  useCallback,
  ReactNode,
  useMemo,
  memo
} from 'react'
import { ChevronLeft, ChevronRight, MoreHorizontal, X } from 'lucide-react'
import Resizer from '../shell/Resizer'
import { useTranslation } from '../../locales'

interface PanelDefinition {
  id: string
  icon: React.ElementType
  title: string
  content: ReactNode
  isOpen: boolean
  onClose?: () => void
}

interface RightPanelContainerProps {
  panels: PanelDefinition[]
  width: number
  onResizeDelta: (delta: number) => void
  expandToFill?: boolean
  onResizeSessionStart?: () => void
  onResizeSessionEnd?: () => void
  interactionLocked?: boolean
  onTabTearOff?: (panelId: string, anchor: { x: number; y: number }) => void
  containerClassName?: string
}

export const RightPanelContainer = memo(function RightPanelContainer({
  panels,
  width,
  onResizeDelta,
  expandToFill = false,
  onResizeSessionStart,
  onResizeSessionEnd,
  interactionLocked = false,
  onTabTearOff,
  containerClassName = '',
}: RightPanelContainerProps) {
  const { t } = useTranslation()
  const openPanels = useMemo(() => panels.filter((p) => p.isOpen), [panels])

  const panelContentById = useMemo(() => {
    const map = new Map<string, ReactNode>()
    openPanels.forEach((panel) => {
      if (React.isValidElement(panel.content)) {
        const element = panel.content as React.ReactElement<any>
        if (panel.onClose && element.props?.onClose !== panel.onClose) {
          map.set(panel.id, React.cloneElement(element, { onClose: panel.onClose }))
        } else {
          map.set(panel.id, element)
        }
      } else {
        map.set(panel.id, panel.content)
      }
    })
    return map
  }, [openPanels])

  const [activeTabId, setActiveTabId] = useState<string | null>(null)
  const [hasOverflow, setHasOverflow] = useState(false)
  const [canScrollLeft, setCanScrollLeft] = useState(false)
  const [canScrollRight, setCanScrollRight] = useState(false)
  const [hiddenTabIds, setHiddenTabIds] = useState<string[]>([])
  const [showHiddenMenu, setShowHiddenMenu] = useState(false)

  const tabsViewportRef = useRef<HTMLDivElement | null>(null)
  const hiddenMenuRef = useRef<HTMLDivElement | null>(null)
  const tabButtonRefs = useRef<Record<string, HTMLButtonElement | null>>({})
  const panelRef = useRef<HTMLDivElement | null>(null)
  const isResizingRef = useRef(false)
  const suppressTabClickRef = useRef<string | null>(null)
  const pendingCloseFocusRef = useRef<{ closedId: string; nextId?: string } | null>(null)
  const openPanelIds = useMemo(() => openPanels.map((panel) => panel.id), [openPanels])
  const TAB_TEAR_OFF_THRESHOLD = 16

  const isResizeInteractionActive = useCallback((): boolean => {
    const panel = panelRef.current
    if (!panel) return false
    return Boolean(panel.closest('[data-resizing="true"], [data-layout-resizing="true"]'))
  }, [])

  const areSameIds = (a: string[], b: string[]): boolean => {
    if (a.length !== b.length) return false
    for (let i = 0; i < a.length; i += 1) {
      if (a[i] !== b[i]) return false
    }
    return true
  }

  const syncOverflowState = useCallback(() => {
    if (isResizeInteractionActive() || isResizingRef.current) return
    const viewport = tabsViewportRef.current
    if (!viewport) return

    const overflow = viewport.scrollWidth - viewport.clientWidth > 1
    const left = viewport.scrollLeft > 1
    const right = viewport.scrollLeft + viewport.clientWidth < viewport.scrollWidth - 1

    setHasOverflow((prev) => (prev === overflow ? prev : overflow))
    setCanScrollLeft((prev) => (prev === left ? prev : left))
    setCanScrollRight((prev) => (prev === right ? prev : right))

    if (!overflow) {
      setHiddenTabIds((prev) => (prev.length > 0 ? [] : prev))
      return
    }

    const viewportLeft = viewport.scrollLeft
    const viewportRight = viewportLeft + viewport.clientWidth
    const nextHidden: string[] = []

    openPanelIds.forEach((panelId) => {
      const node = tabButtonRefs.current[panelId]?.parentElement
      if (!node) return
      const nodeLeft = node.offsetLeft
      const nodeRight = nodeLeft + node.offsetWidth
      const fullyVisible = nodeLeft >= viewportLeft + 1 && nodeRight <= viewportRight - 1
      if (!fullyVisible) nextHidden.push(panelId)
    })

    setHiddenTabIds((prev) => (areSameIds(prev, nextHidden) ? prev : nextHidden))
  }, [openPanelIds, isResizeInteractionActive])

  useEffect(() => {
    const validIds = new Set(openPanelIds)
    Object.keys(tabButtonRefs.current).forEach((id) => {
      if (!validIds.has(id)) {
        delete tabButtonRefs.current[id]
      }
    })
  }, [openPanelIds])

  useEffect(() => {
    const viewport = tabsViewportRef.current
    if (!viewport) return

    let rafId = 0
    const scheduleSync = () => {
      if (isResizeInteractionActive() || isResizingRef.current) return
      cancelAnimationFrame(rafId)
      rafId = requestAnimationFrame(() => {
        rafId = 0
        syncOverflowState()
      })
    }

    scheduleSync()
    viewport.addEventListener('scroll', scheduleSync, { passive: true })
    const observer = new ResizeObserver(scheduleSync)
    observer.observe(viewport)
    window.addEventListener('resize', scheduleSync)

    return () => {
      cancelAnimationFrame(rafId)
      viewport.removeEventListener('scroll', scheduleSync)
      observer.disconnect()
      window.removeEventListener('resize', scheduleSync)
    }
  }, [syncOverflowState, isResizeInteractionActive])

  useEffect(() => {
    if (isResizeInteractionActive()) return
    const rafId = requestAnimationFrame(syncOverflowState)
    return () => cancelAnimationFrame(rafId)
  }, [syncOverflowState, isResizeInteractionActive])

  const activePanel = useMemo(() => {
    if (openPanels.length === 0) return null
    if (activeTabId) {
      const selected = openPanels.find((panel) => panel.id === activeTabId)
      if (selected) return selected
    }
    return openPanels[openPanels.length - 1]
  }, [activeTabId, openPanels])

  const resolvedActiveTabId = activePanel?.id ?? null

  useEffect(() => {
    if (!resolvedActiveTabId) return
    const activeNode = tabButtonRefs.current[resolvedActiveTabId]
    if (!activeNode) return
    activeNode.scrollIntoView({ inline: 'nearest', block: 'nearest', behavior: 'auto' })
    const rafId = requestAnimationFrame(syncOverflowState)
    return () => cancelAnimationFrame(rafId)
  }, [resolvedActiveTabId, syncOverflowState])

  useEffect(() => {
    if (!showHiddenMenu) return
    const onMouseDown = (event: MouseEvent) => {
      const target = event.target as Node | null
      if (hiddenMenuRef.current && target && !hiddenMenuRef.current.contains(target)) {
        setShowHiddenMenu(false)
      }
    }
    window.addEventListener('mousedown', onMouseDown)
    return () => window.removeEventListener('mousedown', onMouseDown)
  }, [showHiddenMenu])

  useEffect(() => {
    const pending = pendingCloseFocusRef.current
    if (!pending || openPanelIds.includes(pending.closedId)) return
    pendingCloseFocusRef.current = null
    const next = pending.nextId ? tabButtonRefs.current[pending.nextId] : null
    ;(next ?? panelRef.current)?.focus()
  }, [openPanelIds])

  const scrollTabs = useCallback((direction: 'left' | 'right') => {
    const viewport = tabsViewportRef.current
    if (!viewport) return
    const amount = Math.max(160, Math.floor(viewport.clientWidth * 0.7))
    viewport.scrollBy({
      left: direction === 'left' ? -amount : amount,
      behavior: 'auto'
    })
  }, [])

  const handleHeaderWheel = useCallback(
    (event: React.WheelEvent<HTMLDivElement>) => {
      const viewport = tabsViewportRef.current
      if (!viewport || !hasOverflow || isResizeInteractionActive()) return

      const primaryDelta =
        Math.abs(event.deltaY) >= Math.abs(event.deltaX) ? event.deltaY : event.deltaX
      if (primaryDelta === 0) return

      event.preventDefault()
      viewport.scrollBy({ left: primaryDelta, behavior: 'auto' })
    },
    [hasOverflow, isResizeInteractionActive]
  )

  const handleResize = useCallback((delta: number) => {
    if (expandToFill) return
    onResizeDelta(delta)
  }, [expandToFill, onResizeDelta])

  const handleResizeStart = useCallback(() => {
    isResizingRef.current = true
    setShowHiddenMenu(false)
    onResizeSessionStart?.()
  }, [onResizeSessionStart])

  const handleResizeEnd = useCallback(() => {
    isResizingRef.current = false
    requestAnimationFrame(syncOverflowState)
    onResizeSessionEnd?.()
  }, [syncOverflowState, onResizeSessionEnd])

  const handleTabPointerDown = useCallback((panelId: string, event: React.PointerEvent<HTMLButtonElement>) => {
    if (!onTabTearOff || interactionLocked || event.button !== 0) return

    const pointerId = event.pointerId
    const startX = event.clientX
    const startY = event.clientY
    let moved = false

    const cleanup = () => {
      window.removeEventListener('pointermove', onPointerMove)
      window.removeEventListener('pointerup', onPointerUp)
      window.removeEventListener('pointercancel', onPointerUp)
    }

    const onPointerMove = (moveEvent: PointerEvent) => {
      if (moveEvent.pointerId !== pointerId || moved) return
      const distance = Math.hypot(moveEvent.clientX - startX, moveEvent.clientY - startY)
      if (distance < TAB_TEAR_OFF_THRESHOLD) return

      moved = true
      suppressTabClickRef.current = panelId
      onTabTearOff(panelId, { x: moveEvent.clientX, y: moveEvent.clientY })
      cleanup()
    }

    const onPointerUp = (upEvent: PointerEvent) => {
      if (upEvent.pointerId !== pointerId) return
      cleanup()
    }

    window.addEventListener('pointermove', onPointerMove, { passive: true })
    window.addEventListener('pointerup', onPointerUp, { passive: true })
    window.addEventListener('pointercancel', onPointerUp, { passive: true })
  }, [interactionLocked, onTabTearOff])

  if (openPanels.length === 0) return null
  if (!activePanel) return null

  return (
    <>
      {!expandToFill && (
        <Resizer
          direction="horizontal"
          onResize={handleResize}
          onResizeStart={handleResizeStart}
          onResizeEnd={handleResizeEnd}
          resizeTarget="next"
          className="resizer-split-right"
        />
      )}

      <div
        ref={panelRef}
        tabIndex={-1}
        className={`right-dock-panel flex h-full min-h-0 min-w-0 flex-col panel-surface panel-theme-stable rounded-2xl overflow-hidden ${
          expandToFill ? 'flex-1 min-w-0' : 'shrink-0'
        } ${containerClassName}`.trim()}
        style={
          expandToFill
            ? { width: 'auto', maxWidth: 'none', flex: '1 1 0%', minWidth: 0, pointerEvents: interactionLocked ? 'none' : 'auto' }
            : { width: `var(--layout-right-width, ${width}px)`, maxWidth: '90vw', pointerEvents: interactionLocked ? 'none' : 'auto' }
        }
        data-bento-region="right-sidebar"
        data-layout-interactive
      >
        {(openPanels.length > 1 || Boolean(onTabTearOff)) && (
          <div
            className="label-surface flex items-center gap-1 rounded-t-2xl px-1 py-0.5 select-none"
            onWheel={handleHeaderWheel}
          >
            {hasOverflow && (
              <button
                type="button"
                className={`p-1 rounded transition-colors ${
                  canScrollLeft ? 'text-ide-text hover:bg-ide-hover' : 'text-ide-muted/40 cursor-not-allowed'
                }`}
                onClick={() => scrollTabs('left')}
                disabled={interactionLocked || !canScrollLeft}
                title={t('workspaceCanvas.previousTabs')}
              >
                <ChevronLeft size={13} />
              </button>
            )}

            <div ref={tabsViewportRef} className="flex-1 min-w-0 overflow-x-auto no-scrollbar">
              <div className="flex items-center min-w-max">
                {openPanels.map((panel) => {
                  const Icon = panel.icon
                  const isActive = panel.id === resolvedActiveTabId

                  return (
                    <div
                      key={panel.id}
                      className={`
                        studio-dock-tab flex items-center text-xs leading-4 font-normal whitespace-nowrap transition-colors
                        ${isActive ? 'studio-dock-tab--active' : ''}
                      `}
                    >
                      <button
                        type="button"
                        disabled={interactionLocked}
                        aria-pressed={isActive}
                        ref={(node) => { tabButtonRefs.current[panel.id] = node }}
                        onPointerDown={(event) => handleTabPointerDown(panel.id, event)}
                        onClick={() => {
                          if (suppressTabClickRef.current === panel.id) {
                            suppressTabClickRef.current = null
                            return
                          }
                          setActiveTabId(panel.id)
                        }}
                        className="studio-dock-tab__label flex items-center gap-1.5 px-2.5 disabled:cursor-not-allowed"
                      >
                        <Icon size={13} />
                        <span>{panel.title}</span>
                      </button>
                      {panel.onClose && (
                        <button
                          type="button"
                          disabled={interactionLocked}
                          aria-label={`${panel.title} ${t('common.close')}`}
                          title={`${panel.title} ${t('common.close')}`}
                          className="studio-dock-tab__close mr-1 inline-flex h-5 w-5 items-center justify-center rounded hover:bg-ide-hover hover:text-ide-text disabled:cursor-not-allowed"
                          onClick={() => {
                            const index = openPanels.indexOf(panel)
                            const next = openPanels[index + 1] ?? openPanels[index - 1]
                            pendingCloseFocusRef.current = { closedId: panel.id, nextId: next?.id }
                            panel.onClose?.()
                          }}
                        >
                          <X size={11} />
                        </button>
                      )}
                    </div>
                  )
                })}
              </div>
            </div>

            {hasOverflow && (
              <button
                type="button"
                className={`p-1 rounded transition-colors ${
                  canScrollRight ? 'text-ide-text hover:bg-ide-hover' : 'text-ide-muted/40 cursor-not-allowed'
                }`}
                onClick={() => scrollTabs('right')}
                disabled={interactionLocked || !canScrollRight}
                title={t('workspaceCanvas.nextTabs')}
              >
                <ChevronRight size={13} />
              </button>
            )}

            {hiddenTabIds.length > 0 && (
              <div ref={hiddenMenuRef} className="relative">
                <button
                  type="button"
                  className="p-1 rounded text-ide-muted hover:text-ide-text hover:bg-ide-hover transition-colors"
                  disabled={interactionLocked}
                  onClick={() => setShowHiddenMenu((v) => !v)}
                  title={t('workspaceCanvas.hiddenTabs')}
                >
                  <MoreHorizontal size={13} />
                </button>
                {showHiddenMenu && hiddenTabIds.length > 0 && (
                  <div className="popup-surface-solid absolute right-0 top-full mt-1 w-52 rounded-2xl z-20 py-1">
                    {openPanels
                      .filter((panel) => hiddenTabIds.includes(panel.id))
                      .map((panel) => {
                        const Icon = panel.icon
                        const isActive = panel.id === resolvedActiveTabId
                        return (
                          <button
                            key={`hidden-${panel.id}`}
                            type="button"
                            disabled={interactionLocked}
                            aria-pressed={isActive}
                            className={`w-full flex items-center gap-2 px-3 py-2 text-xs text-left transition-colors ${
                              isActive ? 'text-ide-text' : 'text-ide-muted hover:text-ide-text hover:bg-ide-hover'
                            }`}
                            style={
                              isActive
                                ? { background: 'var(--control-bg)' }
                                : undefined
                            }
                            onClick={() => {
                              setActiveTabId(panel.id)
                              setShowHiddenMenu(false)
                            }}
                          >
                            <Icon size={13} />
                            <span className="truncate">{panel.title}</span>
                          </button>
                        )
                      })}
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        <div className="relative flex-1 min-h-0 min-w-0 overflow-hidden">
          {openPanels.map((panel) => {
            const isActivePanel = panel.id === activePanel.id
            return (
              <div
                key={panel.id}
                aria-hidden={!isActivePanel}
                className={isActivePanel
                  ? 'absolute inset-0 z-10 flex h-full min-h-0 min-w-0 flex-col overflow-hidden'
                  : 'absolute inset-0 z-0 h-full min-h-0 min-w-0 overflow-hidden'}
                style={isActivePanel ? undefined : { display: 'none' }}
              >
                {panelContentById.get(panel.id) ?? panel.content}
              </div>
            )
          })}
        </div>
      </div>
    </>
  )
})

export default RightPanelContainer

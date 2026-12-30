import { memo, useEffect, useId, useLayoutEffect, useRef, type CSSProperties } from 'react'
import { X, Check } from 'lucide-react'
import { shallow } from 'zustand/shallow'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import { useTranslation } from '../../locales'
import { useEdgeTypes } from '../../hooks/useEdgeTypes'
import type { EdgeTypeInfo } from '../../api/client'
import { resolveEdgeIcon } from '../edges/edgeIcons'
import { resolveEdgeTypeColor } from '../../utils/edgeTypeUtils'

const CONNECTION_MODE_TYPES = ['linear', 'parallel', 'conditional', 'selective', 'cyclic'] as const

type ConnectionType = typeof CONNECTION_MODE_TYPES[number]
type Position = { x: number; y: number }
const isConnectionType = (type: string): type is ConnectionType =>
  (CONNECTION_MODE_TYPES as readonly string[]).includes(type)

const MENU_GAP = 8

export function placeConnectionSelector(anchor: Position & { top?: number }, canvas: { width: number; height: number }, menu: { width: number; height: number }): Position {
  const clamp = (value: number, limit: number) => Math.min(Math.max(MENU_GAP, limit), Math.max(MENU_GAP, value))
  const below = anchor.y + MENU_GAP
  const above = (anchor.top ?? anchor.y) - MENU_GAP - menu.height
  return {
    x: clamp(anchor.x - menu.width / 2, canvas.width - menu.width - MENU_GAP),
    y: clamp(below + menu.height <= canvas.height - MENU_GAP || above < MENU_GAP ? below : above,
      canvas.height - menu.height - MENU_GAP),
  }
}

function EdgeTypeSelector({ position, edgeTypes, loading, error, onSelect, onClose }: {
  position: Position & { top?: number }
  edgeTypes: EdgeTypeInfo[]
  loading: boolean
  error: string | null
  onSelect: (type: string) => void
  onClose: () => void
}) {
  const { t } = useTranslation()
  const titleId = useId()
  const layerRef = useRef<HTMLDivElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)

  useLayoutEffect(() => {
    const layer = layerRef.current
    const panel = panelRef.current
    if (!layer || !panel) return
    const rect = layer.getBoundingClientRect()
    // The handle reports viewport CSS pixels. Position within the unscaled graph chrome,
    // not the React Flow world and not the containing workdesk window.
    const toLocalY = (y: number) => (y - rect.top) * (layer.clientHeight / (rect.height || 1))
    const anchor = {
      x: (position.x - rect.left) * (layer.clientWidth / (rect.width || 1)),
      y: toLocalY(position.y),
      top: toLocalY(position.top ?? position.y),
    }
    const update = () => {
      const { x, y } = placeConnectionSelector(anchor,
        { width: layer.clientWidth, height: layer.clientHeight },
        { width: panel.offsetWidth, height: panel.offsetHeight })
      panel.style.left = `${x}px`
      panel.style.top = `${y}px`
    }
    update()
    const observer = new ResizeObserver(update)
    observer.observe(layer)
    observer.observe(panel)
    return () => observer.disconnect()
  }, [position])

  return (
    <div ref={layerRef} className="pointer-events-none absolute inset-0 z-30 overflow-hidden">
      <div ref={panelRef} role="group" aria-labelledby={titleId}
        className="pointer-events-auto absolute panel !rounded-xl flex flex-col min-h-0 w-[260px] max-w-[calc(100%-16px)] max-h-[calc(100%-16px)] shadow-none"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="panel-header shrink-0 !py-2 !px-3">
          <span id={titleId} className="text-xs font-medium text-ide-muted">{t('graph.connection.selectType')}</span>
          <button type="button" onClick={onClose} aria-label={t('graph.connection.close')} className="btn-icon-sm !w-5 !h-5">
            <X size={12} />
          </button>
        </div>
        <div className="min-h-0 overflow-y-auto overscroll-contain p-1.5 space-y-0.5">
          {edgeTypes.length === 0 && (
            <p role="status" className="px-2.5 py-2 text-xs text-ide-muted">
              {t(loading ? 'graph.connection.loading' : error ? 'graph.connection.unavailable' : 'graph.connection.empty')}
            </p>
          )}
          {edgeTypes.map((edge) => {
            if (!isConnectionType(edge.type_name)) return null
            const Icon = resolveEdgeIcon(edge.icon)
            const key = `graph.connection.types.${edge.type_name}` as const
            return (
              <button key={edge.type_name} type="button" onClick={() => onSelect(edge.type_name)}
                className="edge-type-card w-full flex items-center gap-2.5 px-2.5 py-2 rounded-lg text-left transition-colors"
                style={{ '--edge-type-color': resolveEdgeTypeColor(edge) } as CSSProperties}
              >
                <div className="edge-type-icon shrink-0 w-6 h-6 rounded-md flex items-center justify-center"><Icon size={14} /></div>
                <div className="min-w-0">
                  <div className="text-sm text-ide-text font-medium">{t(`${key}.name`)}</div>
                  <div className="text-xs text-ide-muted">{t(`${key}.description`)}</div>
                </div>
              </button>
            )
          })}
        </div>
      </div>
    </div>
  )
}

function ConnectionModeToolbar({ edgeType, edgeTypes, selectedCount, onComplete, onCancel }: {
  edgeType: ConnectionType
  edgeTypes: EdgeTypeInfo[]
  selectedCount: number
  onComplete: () => void
  onCancel: () => void
}) {
  const { t } = useTranslation()
  const edgeInfo = edgeTypes.find((edge) => edge.type_name === edgeType)
  const needsConfirmation = edgeInfo?.target_mode === 'multiple' || edgeInfo?.target_mode === 'conditional'
  const Icon = resolveEdgeIcon(edgeInfo?.icon)

  return (
    <div className="absolute bottom-20 left-1/2 -translate-x-1/2 z-30 panel !rounded-2xl w-max max-w-[calc(100%-16px)] px-4 py-3 flex flex-wrap items-center gap-3 shadow-none">
      <div className="flex items-center gap-2">
        <div className="edge-type-icon shrink-0 w-8 h-8 rounded-lg flex items-center justify-center"
          style={{ '--edge-type-color': resolveEdgeTypeColor(edgeInfo?.type_name || edgeType) } as CSSProperties}
        >
          <Icon size={16} />
        </div>
        <div role="status">
          <div className="text-sm font-medium text-ide-text">{t('graph.connection.title', { type: t(`graph.connection.types.${edgeType}.name`) })}</div>
          <div className="text-xs text-ide-muted">
            {needsConfirmation ? t('graph.connection.selectTargets', { count: selectedCount }) : t('graph.connection.selectTarget')}
          </div>
        </div>
      </div>
      <div className="flex items-center gap-2">
        {needsConfirmation && selectedCount > 0 && (
          <button type="button" onClick={onComplete} className="btn-success !px-4 !py-2">
            <Check size={14} /> {t('graph.connection.apply', { count: selectedCount })}
          </button>
        )}
        <button type="button" onClick={onCancel} className="btn-ghost !px-4 !py-2">
          <X size={14} /> {t('graph.connection.cancel')}
        </button>
      </div>
    </div>
  )
}

function ConnectionModeOverlay() {
  const { edgeTypes, loading, error } = useEdgeTypes()
  const { connectionMode, selectConnectionEdgeType, completeConnection, cancelConnectionMode } = useGraphStoreContext((state) => ({
    connectionMode: state.connectionMode,
    selectConnectionEdgeType: state.selectConnectionEdgeType,
    completeConnection: state.completeConnection,
    cancelConnectionMode: state.cancelConnectionMode,
  }), shallow)
  const { active, showEdgeTypeSelector, selectorPosition, edgeType, selectedTargets } = connectionMode

  useEffect(() => {
    if (!active) return
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') cancelConnectionMode()
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [active, cancelConnectionMode])

  if (!active) return null
  if (showEdgeTypeSelector) return (
    <EdgeTypeSelector position={selectorPosition}
      edgeTypes={edgeTypes.filter((edge) => isConnectionType(edge.type_name) && edge.direction !== 'inbound')}
      loading={loading} error={error} onSelect={selectConnectionEdgeType} onClose={cancelConnectionMode}
    />
  )
  return edgeType && isConnectionType(edgeType) ? (
    <ConnectionModeToolbar edgeType={edgeType} edgeTypes={edgeTypes} selectedCount={selectedTargets.length}
      onComplete={completeConnection} onCancel={cancelConnectionMode}
    />
  ) : null
}

export default memo(ConnectionModeOverlay)

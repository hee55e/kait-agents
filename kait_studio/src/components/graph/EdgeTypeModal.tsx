import { type CSSProperties, type MouseEvent, memo } from 'react'
import { ArrowRight, X, AlertTriangle, XCircle, Lightbulb, Loader2 } from 'lucide-react'
import clsx from 'clsx'
import { useEdgeTypes } from '../../hooks'
import type { EdgeTypeInfo as EdgeTypeMeta } from '../../api/client'
import { resolveEdgeIcon } from '../edges/edgeIcons'
import { resolveEdgeTypeColor } from '../../utils/edgeTypeUtils'
import { useOverlayDismissGuard } from '../ui/useOverlayDismissGuard'

type EdgeTypeName = string

interface Position {
  x?: number | string
  y?: number | string
}

interface Suggestion {
  type: string
  label?: string
  node_type?: string
  reason?: string
  [key: string]: unknown
}

interface SchemaCompatibility {
  is_compatible?: boolean
  warnings?: string[]
  errors?: string[]
  suggestions?: Suggestion[]
}

interface EdgeTypeModalProps {
  isOpen: boolean
  onClose: () => void
  onSelect: (type: EdgeTypeName) => void
  position?: Position
  // Schema compatibility props
  compatibility?: SchemaCompatibility | null
  isCheckingCompatibility?: boolean
  sourceNodeLabel?: string
  targetNodeLabel?: string
}

/**
 * Edge Type Selection Modal
 *
 * 엣지 연결 시 타입 Select + 스키마 호환성 검사 결과 표시
 */
function EdgeTypeModal({
  isOpen,
  onClose,
  onSelect,
  position,
  // Schema compatibility props
  compatibility = null,
  isCheckingCompatibility = false,
  sourceNodeLabel = '',
  targetNodeLabel = '',
}: EdgeTypeModalProps) {
  const { edgeTypes, loading: edgeTypesLoading, error: edgeTypesError } = useEdgeTypes({ enabled: isOpen })
  const overlayDismiss = useOverlayDismissGuard(onClose)

  if (!isOpen) return null

  const availableEdgeTypes: EdgeTypeMeta[] = edgeTypes

  const hasWarnings = (compatibility?.warnings?.length ?? 0) > 0
  const hasErrors = (compatibility?.errors?.length ?? 0) > 0
  const hasSuggestions = (compatibility?.suggestions?.length ?? 0) > 0

  return (
    <div
      className="modal-overlay"
      onPointerDownCapture={overlayDismiss.onRootPointerDownCapture}
      onPointerDown={overlayDismiss.onOverlayPointerDown}
      onClick={overlayDismiss.onOverlayClick}
    >
      <div
        className="panel !rounded-2xl min-w-[320px] max-w-[420px] animate-scale-in"
        style={{
          position: 'absolute',
          left: position?.x || '50%',
          top: position?.y || '50%',
          transform: 'translate(-50%, -50%)',
        }}
        onClick={(e: MouseEvent<HTMLDivElement>) => e.stopPropagation()}
      >
        <div className="panel-header !py-3">
          <span className="panel-title">
            <ArrowRight size={16} className="text-ide-accent" />
            Select Edge Type
          </span>
          <button onClick={onClose} className="btn-icon-sm">
            <X size={14} />
          </button>
        </div>

        {/* 연결 Info */}
        {(sourceNodeLabel || targetNodeLabel) && (
          <div className="px-3 py-2 border-b border-ide-border">
            <div className="flex items-center gap-2 text-xs text-ide-muted">
              <span className="text-ide-text font-medium truncate max-w-[120px]">{sourceNodeLabel || 'Source'}</span>
              <ArrowRight size={12} />
              <span className="text-ide-text font-medium truncate max-w-[120px]">{targetNodeLabel || 'Target'}</span>
            </div>
          </div>
        )}

        {/* 스키마 호환성 로딩 */}
        {isCheckingCompatibility && (
          <div className="px-3 py-3 border-b border-ide-border">
            <div className="flex items-center gap-2 text-xs text-ide-muted">
              <Loader2 size={14} className="animate-spin text-ide-accent" />
              <span>Checking schema compatibility...</span>
            </div>
          </div>
        )}

        {/* 스키마 호환성 결과 */}
        {!isCheckingCompatibility && compatibility && (hasWarnings || hasErrors || hasSuggestions) && (
          <div className="px-3 py-2 border-b border-ide-border space-y-2">
            {/* 에러 */}
            {hasErrors && (
              <div className="space-y-1">
                {compatibility.errors!.map((error, idx) => (
                  <div key={idx} className="flex items-start gap-2 text-xs">
                    <XCircle size={14} className="text-red-400 mt-0.5 shrink-0" />
                    <span className="text-red-300">{error}</span>
                  </div>
                ))}
              </div>
            )}

            {/* 경고 */}
            {hasWarnings && (
              <div className="space-y-1">
                {compatibility.warnings!.map((warning, idx) => (
                  <div key={idx} className="flex items-start gap-2 text-xs">
                    <AlertTriangle size={14} className="text-amber-400 mt-0.5 shrink-0" />
                    <span className="text-amber-300">{warning}</span>
                  </div>
                ))}
              </div>
            )}

            {/* 제안 */}
            {hasSuggestions && (
              <div className="space-y-1.5 pt-1">
                <div className="text-xs text-ide-muted flex items-center gap-1">
                  <Lightbulb size={12} className="text-violet-400" />
                  <span>Suggestions:</span>
                </div>
                {compatibility.suggestions!.map((suggestion, idx) => (
                  <div
                    key={idx}
                    className="ml-4 p-2 rounded-lg bg-violet-500/10 border border-violet-500/20 text-xs"
                  >
                    {suggestion.type === 'insert_node' && (
                      <div className="space-y-1">
                        <div className="text-violet-300 font-medium">
                          Insert: {suggestion.label || suggestion.node_type}
                        </div>
                        <div className="text-ide-muted">{suggestion.reason}</div>
                      </div>
                    )}
                    {suggestion.type !== 'insert_node' && (
                      <div className="text-ide-muted">{suggestion.reason || JSON.stringify(suggestion)}</div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* 호환성 OK 배지 */}
        {!isCheckingCompatibility && compatibility && !hasWarnings && !hasErrors && (
          <div className="px-3 py-2 border-b border-ide-border">
            <div className="flex items-center gap-2 text-xs text-emerald-400">
              <div className="w-2 h-2 rounded-full bg-emerald-400" />
              <span>Schema compatible</span>
            </div>
          </div>
        )}

        {edgeTypesError && (
          <div className="px-3 py-2 border-b border-ide-border">
            <div className="text-xs text-amber-400">
              Edge type list unavailable. Showing cached data only.
            </div>
          </div>
        )}

        <div className="p-2 space-y-1">
          {edgeTypesLoading && (
            <div className="px-2 py-4 text-xs text-ide-muted text-center">
              Loading edge types...
            </div>
          )}

          {!edgeTypesLoading && availableEdgeTypes.length === 0 && (
            <div className="px-2 py-4 text-xs text-ide-muted text-center">
              No edge types available
            </div>
          )}

          {!edgeTypesLoading && availableEdgeTypes.map((edge) => {
            const Icon = resolveEdgeIcon(edge.icon)
            const edgeColor = resolveEdgeTypeColor(edge)
            return (
              <button
                key={edge.type_name}
                onClick={() => onSelect(edge.type_name)}
                className={clsx(
                  'edge-type-card w-full flex items-center gap-3 px-3 py-2.5 rounded-lg text-left transition-all duration-150'
                )}
                style={{ '--edge-type-color': edgeColor } as CSSProperties}
              >
                <div className="edge-type-icon w-8 h-8 rounded-lg flex items-center justify-center">
                  <Icon size={16} />
                </div>
                <div className="flex-1">
                  <div className="text-sm text-ide-text font-medium">
                    {edge.display_name || edge.type_name}
                  </div>
                  <div className="text-xs text-ide-muted">
                    {edge.description}
                  </div>
                </div>
              </button>
            )
          })}
        </div>

        {/* 경고 있을 때 진행 주의 문구 */}
        {!isCheckingCompatibility && (hasWarnings || hasErrors) && (
          <div className="px-3 py-2 border-t border-ide-border">
            <div className="text-xs text-ide-muted text-center">
              {hasErrors
                ? 'Connection may cause runtime errors. Proceed with caution.'
                : 'Connection has warnings. Review before proceeding.'}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

export default memo(EdgeTypeModal)

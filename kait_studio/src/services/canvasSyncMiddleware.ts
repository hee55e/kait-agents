type CanvasSyncOperationType =
  | 'document_switched'
  | 'document_created'
  | 'document_renamed'
  | 'document_closed'
  | 'document_cleared'
  | 'node_created'
  | 'node_layout_updated'
  | 'node_removed'
  | 'edge_connected'
  | 'edge_removed'

interface CanvasSyncOperation {
  opId: string
  workspaceId: string
  documentId: string
  type: CanvasSyncOperationType
  timestamp: number
  payload: Record<string, unknown>
}

type CanvasSyncInterceptor = (operation: CanvasSyncOperation) => void | Promise<void>

const interceptors = new Set<CanvasSyncInterceptor>()

const buildOperationId = (): string => {
  const ts = Date.now().toString(36)
  const random = Math.random().toString(36).slice(2, 10)
  return `canvas-op-${ts}-${random}`
}

export function emitCanvasSyncOperation(
  operation: Omit<CanvasSyncOperation, 'opId' | 'timestamp'>
): CanvasSyncOperation {
  const normalized: CanvasSyncOperation = {
    ...operation,
    opId: buildOperationId(),
    timestamp: Date.now(),
  }

  if (interceptors.size === 0) {
    return normalized
  }

  interceptors.forEach((interceptor) => {
    try {
      const maybePromise = interceptor(normalized)
      if (maybePromise && typeof (maybePromise as Promise<unknown>).then === 'function') {
        void (maybePromise as Promise<unknown>).catch((error) => {
          console.warn('[CanvasSyncMiddleware] Async interceptor failed:', error)
        })
      }
    } catch (error) {
      console.warn('[CanvasSyncMiddleware] Interceptor failed:', error)
    }
  })

  return normalized
}

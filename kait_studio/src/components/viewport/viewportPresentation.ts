export type ViewportImmersiveTarget =
  | {
      host: 'global'
      viewportInstanceId: string
    }
  | {
      host: 'canvas'
      canvasNodeId: string
      viewportInstanceId: string
    }

export interface ViewportPresentation {
  immersive: boolean
}

export const DEFAULT_VIEWPORT_PRESENTATION: ViewportPresentation = {
  immersive: false,
}

export function areViewportImmersiveTargetsEqual(
  left: ViewportImmersiveTarget | null | undefined,
  right: ViewportImmersiveTarget | null | undefined,
): boolean {
  if (!left || !right) return left === right
  if (left.host !== right.host) return false
  if (left.viewportInstanceId !== right.viewportInstanceId) return false
  if (left.host === 'canvas' && right.host === 'canvas') {
    return left.canvasNodeId === right.canvasNodeId
  }
  return true
}

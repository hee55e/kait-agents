import { useCallback, useRef, type MouseEvent, type PointerEvent } from 'react'

export interface OverlayDismissGuardOptions {
  enabled?: boolean
}

export interface OverlayDismissGuardHandlers {
  onRootPointerDownCapture: (event: PointerEvent<HTMLElement>) => void
  onOverlayPointerDown: (event: PointerEvent<HTMLElement>) => void
  onOverlayClick: (event: MouseEvent<HTMLElement>) => void
}

/**
 * Prevent accidental close when pointer starts inside modal content and ends on backdrop.
 * Close is allowed only when both pointerdown and click happen directly on backdrop.
 */
export function useOverlayDismissGuard(
  onDismiss?: () => void,
  { enabled = true }: OverlayDismissGuardOptions = {}
): OverlayDismissGuardHandlers {
  const pointerDownOnOverlayRef = useRef(false)

  const onRootPointerDownCapture = useCallback((_event: PointerEvent<HTMLElement>) => {
    pointerDownOnOverlayRef.current = false
  }, [])

  const onOverlayPointerDown = useCallback(
    (event: PointerEvent<HTMLElement>) => {
      pointerDownOnOverlayRef.current = enabled && event.target === event.currentTarget
    },
    [enabled]
  )

  const onOverlayClick = useCallback(
    (event: MouseEvent<HTMLElement>) => {
      const shouldDismiss =
        enabled &&
        event.target === event.currentTarget &&
        pointerDownOnOverlayRef.current

      pointerDownOnOverlayRef.current = false

      if (shouldDismiss) {
        onDismiss?.()
      }
    },
    [enabled, onDismiss]
  )

  return {
    onRootPointerDownCapture,
    onOverlayPointerDown,
    onOverlayClick,
  }
}


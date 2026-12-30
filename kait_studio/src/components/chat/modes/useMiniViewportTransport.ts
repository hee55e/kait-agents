import { useEffect, useMemo, useState } from 'react'
import { shallow } from 'zustand/shallow'

import {
  getMiniChatContextFromUrl,
  subscribeMiniChatWindowMessages,
  type MiniChatWindowMessage,
} from '../../../services/miniChatWindowBridge'
import {
  buildActiveMiniViewportProjection,
  buildMiniViewportMirrorState,
  type MiniViewportMirrorState,
  type MiniViewportProjection,
} from '../../../services/miniViewportProjection'
import useStore from '../../../stores/useStore'

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

interface MiniViewportTransportState {
  hasRemoteOpener: boolean
  projection: MiniViewportProjection | null
  viewportState: MiniViewportMirrorState | null
}

export function useMiniViewportTransport(): MiniViewportTransportState {
  const miniContext = useMemo(() => getMiniChatContextFromUrl(), [])
  const hasRemoteOpener = Boolean(miniContext.mode === 'mini' && normalizeText(miniContext.openerWindowId))
  const [remoteProjection, setRemoteProjection] = useState<MiniViewportProjection | null>(null)
  const [remoteViewportState, setRemoteViewportState] = useState<MiniViewportMirrorState | null>(null)

  const localTransport = useStore(
    (state) => ({
      projection: buildActiveMiniViewportProjection({
        activeViewportId: state.activeViewportId,
        viewportInstances: state.viewportInstances,
      }),
      viewportState: buildMiniViewportMirrorState({
        activeViewportId: state.activeViewportId,
        viewportInstances: state.viewportInstances,
      }),
    }),
    shallow,
  )

  useEffect(() => {
    if (!hasRemoteOpener || !miniContext.windowId) return

    return subscribeMiniChatWindowMessages((message: MiniChatWindowMessage) => {
      if (message.type !== 'mini_chat_viewport_projection_updated') return
      if (message.targetWindowId !== miniContext.windowId) return
      if (message.openerWindowId !== miniContext.openerWindowId) return
      setRemoteProjection(message.projection ?? null)
      setRemoteViewportState(message.viewportState ?? null)
    })
  }, [hasRemoteOpener, miniContext.openerWindowId, miniContext.windowId])

  return {
    hasRemoteOpener,
    projection: hasRemoteOpener ? remoteProjection : localTransport.projection,
    viewportState: hasRemoteOpener ? remoteViewportState : localTransport.viewportState,
  }
}

export default useMiniViewportTransport

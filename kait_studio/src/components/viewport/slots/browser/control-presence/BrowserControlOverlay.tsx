import AgentCursorOverlay from './AgentCursorOverlay'
import BrowserActionTrace from './BrowserActionTrace'
import ControlPresencePill from './ControlPresencePill'
import {
  resolveBrowserControlOperatorSourceEvent,
  resolveOperatorPresenceIdentity,
  resolveSurfacePresenceIdentity,
  type BrowserControlPresenceSnapshot,
} from './types'

type OverlayAiIdentityLike = {
  id?: unknown
  ai_instance_id?: unknown
  name?: unknown
  visual_identity?: unknown
}

interface BrowserControlOverlayProps {
  snapshot: BrowserControlPresenceSnapshot
  aiInstances?: readonly OverlayAiIdentityLike[]
  isActive?: boolean
}

function findAiLabel(aiInstanceId: string | null, aiInstances: readonly OverlayAiIdentityLike[]): string | null {
  if (!aiInstanceId) return null
  const matched = aiInstances.find((candidate) => candidate.ai_instance_id === aiInstanceId || candidate.id === aiInstanceId)
  const label = typeof matched?.name === 'string' ? matched.name.trim() : ''
  return label || null
}

export default function BrowserControlOverlay({
  snapshot,
  aiInstances = [],
  isActive = true,
}: BrowserControlOverlayProps) {
  if (!isActive) return null
  const surface = resolveSurfacePresenceIdentity(snapshot.presence, aiInstances)
  const operatorSourceEvent = resolveBrowserControlOperatorSourceEvent(snapshot)
  const operator = resolveOperatorPresenceIdentity(operatorSourceEvent, aiInstances)
  const operatorLabel = findAiLabel(operator.aiInstanceId, aiInstances) || operatorSourceEvent?.operator_label || operator.identity?.fingerprint.label || null

  return (
    <div
      data-testid="browser-control-overlay"
      className="pointer-events-none absolute inset-0 z-20 overflow-hidden"
      style={{ pointerEvents: 'none' }}
    >
      <ControlPresencePill
        presence={snapshot.presence}
        lifecycle={snapshot.lifecycle}
        surfaceIdentity={surface.identity}
        operatorIdentity={operator.identity}
        operatorLabel={operatorLabel}
      />
      <AgentCursorOverlay
        pointer={snapshot.pointer}
        identity={operator.identity}
        label={operatorLabel}
        isActive={isActive}
      />
      <BrowserActionTrace
        actions={snapshot.actionTrace}
        operatorIdentity={operator.identity}
        operatorLabel={operatorLabel}
      />
    </div>
  )
}

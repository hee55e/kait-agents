import type { AiVisualIdentity } from '../../../../../api/aiCore.contract'
import type { BrowserControlPresenceUpdate, BrowserActionLifecycleUpdate } from './types'

interface ControlPresencePillProps {
  presence: BrowserControlPresenceUpdate | null
  lifecycle: BrowserActionLifecycleUpdate | null
  surfaceIdentity: AiVisualIdentity | null
  operatorIdentity: AiVisualIdentity | null
  operatorLabel?: string | null
}

function stateLabel(value: string | undefined): string {
  switch (value) {
    case 'controlling':
      return 'controlling'
    case 'waiting_for_page':
      return 'waiting'
    case 'planning':
      return 'planning'
    case 'blocked':
      return 'blocked'
    case 'failed':
      return 'failed'
    case 'released':
      return 'released'
    case 'observing':
      return 'observing'
    case 'idle':
      return 'idle'
    default:
      return 'working'
  }
}

export default function ControlPresencePill({
  presence,
  lifecycle,
  surfaceIdentity,
  operatorIdentity,
  operatorLabel,
}: ControlPresencePillProps) {
  if (!presence && !lifecycle) {
    return null
  }
  const surfacePrimary = surfaceIdentity?.palette.primary || '#64748b'
  const operatorAccent = operatorIdentity?.palette.accent || '#cbd5e1'
  const label = presence?.label || lifecycle?.label || lifecycle?.action_kind || presence?.action_kind || 'Browser action'
  const state = stateLabel(presence?.state || lifecycle?.phase)
  const backgroundTab = Boolean(presence ? presence.background_target : lifecycle?.background_target)
  const resolvedOperatorLabel = operatorLabel || presence?.operator_label || lifecycle?.operator_label || operatorIdentity?.fingerprint.label || 'operator'

  return (
    <div
      data-testid="browser-control-presence-pill"
      data-surface-identity={surfaceIdentity?.ai_instance_id || 'neutral'}
      data-operator-identity={operatorIdentity?.ai_instance_id || 'neutral'}
      className="pointer-events-none absolute left-3 top-3 z-30 flex max-w-[min(520px,calc(100%-24px))] items-center gap-2 rounded-full border px-3 py-1.5 text-xs backdrop-blur-md"
      style={{
        borderColor: surfacePrimary,
        backgroundColor: 'rgba(11,16,32,0.84)',
        color: '#f8fafc',
        boxShadow: `0 0 20px color-mix(in srgb, ${surfacePrimary} 32%, transparent)`,
      }}
      title={`${resolvedOperatorLabel} ${state}${backgroundTab ? ' · background tab' : ''} · ${label}`}
    >
      <span
        data-testid="browser-control-operator-marker"
        className="h-2.5 w-2.5 shrink-0 rounded-full border"
        style={{
          backgroundColor: operatorAccent,
          borderColor: '#ffffff',
          boxShadow: `0 0 12px ${operatorAccent}`,
        }}
      />
      <span className="truncate font-semibold">{resolvedOperatorLabel}</span>
      <span className="text-ide-muted">{state}</span>
      {backgroundTab ? <span data-testid="browser-control-background-tab" className="shrink-0 text-ide-muted">background tab</span> : null}
      <span className="truncate text-slate-100">{label}</span>
    </div>
  )
}

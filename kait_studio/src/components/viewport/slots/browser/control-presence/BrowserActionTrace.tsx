import type { AiVisualIdentity } from '../../../../../api/aiCore.contract'
import type { BrowserActionLifecycleUpdate } from './types'

interface BrowserActionTraceProps {
  actions: BrowserActionLifecycleUpdate[]
  operatorIdentity?: AiVisualIdentity | null
  operatorLabel?: string | null
}

function phaseClassName(phase: BrowserActionLifecycleUpdate['phase']): string {
  if (phase === 'failed') return 'border-red-400/50 bg-red-500/15 text-red-100'
  if (phase === 'settled' || phase === 'committed') return 'border-emerald-400/40 bg-emerald-500/12 text-emerald-100'
  if (phase === 'waiting') return 'border-amber-300/40 bg-amber-500/12 text-amber-100'
  return 'border-sky-300/40 bg-sky-500/12 text-sky-100'
}

export default function BrowserActionTrace({ actions, operatorIdentity, operatorLabel }: BrowserActionTraceProps) {
  if (actions.length === 0) return null
  const accent = operatorIdentity?.palette.accent || operatorIdentity?.palette.primary || '#38bdf8'
  const resolvedOperatorLabel = operatorLabel || operatorIdentity?.fingerprint.label || 'operator'
  return (
    <div
      data-testid="browser-action-trace"
      className="pointer-events-none absolute bottom-3 left-3 z-30 flex max-w-[min(540px,calc(100%-24px))] flex-col gap-1"
    >
      {actions.slice(0, 3).map((action) => (
        <div
          key={action.event_id}
          className={`max-w-full truncate rounded-full border px-2.5 py-1 text-[11px] backdrop-blur-md ${phaseClassName(action.phase)}`}
          style={{
            borderColor: accent,
            boxShadow: `0 0 14px color-mix(in srgb, ${accent} 28%, transparent)`,
          }}
          title={`${resolvedOperatorLabel} · ${action.action_kind} · ${action.phase}${action.error ? ` · ${action.error}` : ''}`}
        >
          <span className="font-semibold">{resolvedOperatorLabel}</span>
          <span className="mx-1 opacity-70">·</span>
          <span className="font-semibold">{action.action_kind}</span>
          <span className="mx-1 opacity-70">·</span>
          <span>{action.phase}</span>
          {action.background_target ? <span className="ml-1 opacity-75">background tab</span> : null}
          {action.label ? <span className="ml-1 opacity-75">{action.label}</span> : null}
        </div>
      ))}
    </div>
  )
}

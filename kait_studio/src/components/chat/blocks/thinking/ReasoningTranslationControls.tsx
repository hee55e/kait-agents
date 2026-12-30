import { useTranslation, type TranslationKey } from '../../../../locales'
import type { useReasoningTranslation } from './useReasoningTranslation'

type Projection = ReturnType<typeof useReasoningTranslation>
export function ReasoningTranslationControls({ projection }: { projection: Projection }) {
  const { t } = useTranslation()
  const label = (key: string) => t(`toolSegments.thinking.translation.${key}` as TranslationKey)
  const { enabled, setEnabled, status, initialize, original, toggleOriginal } = projection
  const busy = status.status === 'checking' || status.status === 'preparing' || status.status === 'downloading'
  return (
    <div className="flex flex-wrap items-center gap-2 py-1 text-[10px] text-ide-muted" data-reasoning-translation>
      <label className="inline-flex items-center gap-1 cursor-pointer">
        <input type="checkbox" checked={enabled} onChange={event => {
          setEnabled(event.target.checked)
          if (event.target.checked) void initialize()
        }} />
        {label('auto')}
      </label>
      {enabled && <>
        <button type="button" className="underline" onClick={toggleOriginal} aria-pressed={original}>
          {label(original ? 'translated' : 'original')}
        </button>
        {!busy && status.status !== 'ready' && status.status !== 'unavailable' && (
          <button type="button" className="underline" onClick={() => { void initialize() }}>{label(status.status === 'stalled' || status.status === 'error' ? 'retry' : 'initialize')}</button>
        )}
        <span role="status">{label(status.status === 'ready' && projection.local ? 'localReady' : status.status === 'initialize' ? 'initializeStatus' : status.status)}{status.status === 'downloading' && status.progress !== undefined ? ` ${Math.round(status.progress * 100)}%` : ''}</span>
      </>}
    </div>
  )
}

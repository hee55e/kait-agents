import { useEffect, useState } from 'react'
import apiClient from '../../api/client'
import type { LocalMcpRuntimePolicy } from '../../api/connectorApi'
import { useTranslation } from '../../locales'
import type en from '../../locales/en.json'

type Props = { onChanged: () => unknown | Promise<unknown> }

/** One installation-owned setting; rendering never grants execution authority. */
export default function LocalMcpRuntimePolicyPanel({ onChanged }: Props) {
  const { t } = useTranslation()
  const text = (key: keyof typeof en.connectorDetails.localMcpRuntime) => t(`connectorDetails.localMcpRuntime.${key}`)
  const [policy, setPolicy] = useState<LocalMcpRuntimePolicy | null>(null)
  const [reviewing, setReviewing] = useState(false)
  const [accepted, setAccepted] = useState(false)
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  useEffect(() => {
    let current = true
    apiClient.getLocalMcpRuntimePolicy()
      .then(result => { if (current) setPolicy(result) })
      .catch(reason => {
        // Older runtimes and non-admin accounts have no editable policy surface.
        if (current && ![403, 404].includes(reason?.response?.status)) setError(text('failed'))
      })
      .finally(() => { if (current) setBusy(false) })
    return () => { current = false }
  }, [])

  async function change(enabled: boolean) {
    if (enabled && !accepted) return
    setBusy(true); setError('')
    try {
      const result = enabled
        ? await apiClient.enableLocalMcpRuntimePolicy()
        : await apiClient.disableLocalMcpRuntimePolicy()
      setPolicy(result); setReviewing(false); setAccepted(false)
      await onChanged()
    } catch (reason) {
      const detail = (reason as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
      setError(typeof detail === 'string' ? detail : text('failed'))
    } finally { setBusy(false) }
  }

  if (!busy && !error && !policy?.supported) return null
  const buttonClass = 'text-xs font-medium text-ide-accent disabled:opacity-50'
  return (
    <section aria-label={text('title')} className="py-3 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h4 className="text-sm font-semibold">{text('title')}</h4>
          <p className="text-xs text-ide-muted" role="status">{text(busy ? 'checking' : policy?.enabled ? 'enabled' : 'disabled')}</p>
        </div>
        {policy?.supported && !reviewing && <button type="button" className={buttonClass} disabled={busy}
          onClick={() => policy.enabled ? void change(false) : setReviewing(true)}>
          {text(policy.enabled ? 'disable' : 'enable')}
        </button>}
      </div>
      {error && <p role="alert" className="text-xs text-red-400">{error}</p>}
      {reviewing && <div className="space-y-2 text-xs">
        <p>{text('description')}</p>
        <p className="text-ide-muted">{policy?.host?.device_label} · {text('scope')}</p>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={accepted} disabled={busy} onChange={event => setAccepted(event.target.checked)} />
          {text('consent')}
        </label>
        <div className="flex gap-4">
          <button type="button" className={buttonClass} disabled={busy || !accepted} onClick={() => void change(true)}>{text('confirm')}</button>
          <button type="button" className={buttonClass} disabled={busy} onClick={() => { setReviewing(false); setAccepted(false) }}>{text('cancel')}</button>
        </div>
      </div>}
    </section>
  )
}

import { useEffect, useState } from 'react'
import apiClient from '../../api/client'
import type { LocalMcpApproval } from '../../api/connectorApi'
import { useTranslation } from '../../locales'
import type en from '../../locales/en.json'

type Props = { connectorId: string; onRegister: () => unknown | Promise<unknown> }

function errorMessage(error: unknown, fallback: string): string {
  const value = error as { response?: { data?: { detail?: unknown } }; message?: string }
  const detail = value?.response?.data?.detail
  return typeof detail === 'string' ? detail : value?.message || fallback
}

/** Human consent is separate from connector metadata, tool registration and readiness. */
export default function LocalMcpApprovalPanel({ connectorId, onRegister }: Props) {
  const { t } = useTranslation()
  const text = (key: keyof typeof en.connectorDetails.localMcp) => t(`connectorDetails.localMcp.${key}`)
  const [state, setState] = useState<LocalMcpApproval | null>(null)
  const [reviewing, setReviewing] = useState(false)
  const [accepted, setAccepted] = useState(false)
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  const [now, setNow] = useState(Date.now)
  const reviewExpired = reviewing && (!state?.expires_at || now >= state.expires_at * 1000)

  useEffect(() => {
    if (!reviewing) return
    const updateClock = () => {
      const current = Date.now()
      setNow(current)
      if (!state?.expires_at || current >= state.expires_at * 1000) setAccepted(false)
    }
    updateClock()
    const timer = window.setInterval(updateClock, 1000)
    window.addEventListener('focus', updateClock)
    document.addEventListener('visibilitychange', updateClock)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('focus', updateClock)
      document.removeEventListener('visibilitychange', updateClock)
    }
  }, [reviewing, state?.review_id, state?.expires_at])

  useEffect(() => {
    let current = true
    setState(null); setReviewing(false); setAccepted(false); setBusy(true); setError('')
    apiClient.getLocalMcpApproval(connectorId)
      .then(result => { if (current) setState(result) })
      .catch(reason => { if (current) setError(errorMessage(reason, text('failed'))) })
      .finally(() => { if (current) setBusy(false) })
    return () => { current = false }
  }, [connectorId])

  async function action(operation: 'preview' | 'approve' | 'revoke' | 'register') {
    setBusy(true); setError('')
    try {
      if (operation === 'preview') {
        setState(await apiClient.previewLocalMcpApproval(connectorId)); setNow(Date.now()); setReviewing(true); setAccepted(false)
      } else if (operation === 'approve') {
        if (!accepted || !state?.review_id || !state.contract || !reviewing) throw new Error(text('reviewFirst'))
        // Background tabs may throttle timers; recheck at the action boundary.
        if (!state.expires_at || Date.now() >= state.expires_at * 1000) throw new Error(text('reviewExpired'))
        setState(await apiClient.approveLocalMcp(connectorId, state.review_id)); setReviewing(false); setAccepted(false)
      } else if (operation === 'revoke') {
        setState(await apiClient.revokeLocalMcpApproval(connectorId)); setReviewing(false); setAccepted(false)
      } else {
        if (state?.status !== 'approved') throw new Error(text('required'))
        await onRegister()
      }
    } catch (reason) {
      setError(errorMessage(reason, text('failed')))
      if (operation === 'approve') { setAccepted(false); setReviewing(false) }
    } finally { setBusy(false) }
  }

  const contract = state?.contract
  const approved = state?.status === 'approved'
  const buttonClass = 'rounded px-3 py-2 text-xs font-medium bg-ide-panel hover:bg-ide-hover disabled:opacity-50'
  return (
    <section aria-label={text('title')} className="space-y-3 py-3">
      <h3 className="text-sm font-semibold">{text('title')}</h3>
      <p className="text-xs text-ide-muted">{text('description')}</p>
      <p className="text-xs" role="status">{text(busy ? 'checking' : approved ? 'approved' : 'required')}</p>
      {error && <p role="alert" className="text-xs text-red-400 whitespace-pre-wrap break-words">{error}</p>}
      {!approved && <p className="text-xs text-ide-muted">{text('reviewInfo')}</p>}
      {state?.status === 'expired' && !reviewing && <p className="text-xs text-amber-500">{text('reviewExpired')}</p>}
      {reviewing && contract && (
        <div className="space-y-3 text-xs">
          <p className="text-amber-500 whitespace-pre-wrap">{state.risk_warning}</p>
          {state.expires_at && <p>{text('reviewExpires')}: <time dateTime={new Date(state.expires_at * 1000).toISOString()}>{new Date(state.expires_at * 1000).toLocaleString()}</time></p>}
          {reviewExpired && <p role="status" className="text-amber-500">{text('reviewExpired')}</p>}
          <dl className="space-y-2">
            <dt className="font-semibold">{text('command')}</dt><dd className="font-mono whitespace-pre-wrap break-all">{contract.command}</dd>
            <dt className="font-semibold">{text('args')}</dt><dd><pre className="whitespace-pre-wrap break-all">{JSON.stringify(contract.args, null, 2)}</pre></dd>
            <dt className="font-semibold">{text('cwd')}</dt><dd className="font-mono break-all">{contract.cwd}</dd>
            <dt className="font-semibold">{text('hash')}</dt><dd className="font-mono break-all">{contract.executable_sha256}</dd>
            <dt className="font-semibold">{text('host')}</dt><dd><pre className="whitespace-pre-wrap break-all">{JSON.stringify(contract.host, null, 2)}</pre></dd>
            <dt className="font-semibold">{text('environment')}</dt><dd><pre className="whitespace-pre-wrap break-all">{JSON.stringify(contract.environment, null, 2)}</pre></dd>
          </dl>
          <label className="flex items-start gap-2">
            <input type="checkbox" checked={accepted && !reviewExpired} onChange={event => setAccepted(event.target.checked)} disabled={busy || reviewExpired} />
            <span>{text('consent')}</span>
          </label>
          <div className="flex gap-2">
            <button className={buttonClass} disabled={busy || !accepted || reviewExpired} onClick={() => void action('approve')}>{text('approve')}</button>
            {reviewExpired && <button className={buttonClass} disabled={busy} onClick={() => void action('preview')}>{text('reviewAgain')}</button>}
            <button className={buttonClass} disabled={busy} onClick={() => { setReviewing(false); setAccepted(false) }}>{text('cancel')}</button>
          </div>
        </div>
      )}
      {!reviewing && <div className="flex flex-wrap gap-2">
        {!approved && <button className={buttonClass} disabled={busy} onClick={() => void action('preview')}>{text('review')}</button>}
        {approved && <>
          <button className={buttonClass} disabled={busy} onClick={() => void action('register')}>{text('register')}</button>
          <button className={buttonClass} disabled={busy} onClick={() => void action('revoke')}>{text('revoke')}</button>
        </>}
      </div>}
    </section>
  )
}

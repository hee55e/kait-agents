import { useEffect, useRef, useState, type ReactNode } from 'react'
import apiClient from '../../api/client'
import { useTranslation } from '../../locales'
import type { SignupRuntime } from './onboarding.contract'
import { SignupFrame } from './SignupFrame'

type Account = { account_id: string; display_name: string; state: 'connected' | 'plan_usage_disabled' | 'signed_out' | 'reauth_required' }
type Status = { available: boolean; accounts: Account[] }
type Attempt = { attempt_id: string; account_id: string | null; state: 'pending' | 'exchanging' | 'connected' | 'failed' | 'expired' | 'cancelled' | 'reauth_required' | 'plan_usage_disabled'; can_retry: boolean }
type Start = { account_id?: string; enable_plan_usage?: true; retry_attempt_id?: string }
type Hint = { id: string; start: Start }
type Catalog = { account_id: string; models: { slug: string; display_name: string }[] }
export const SIWC_ID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i
const pending = (attempt: Attempt | null) => attempt?.state === 'pending' || attempt?.state === 'exchanging'
const attemptPath = (id: string) => `/oauth/attempts/${encodeURIComponent(id)}` as const
const accountPath = (id: string) => `/accounts/${encodeURIComponent(id)}` as const

function readHint(key: string | null): Hint | null {
  if (!key) return null
  try {
    const value = JSON.parse(sessionStorage.getItem(key) ?? 'null')
    if (typeof value?.id !== 'string' || !SIWC_ID.test(value.id)) return null
    const id = value.start?.account_id
    if (id !== undefined && (typeof id !== 'string' || !SIWC_ID.test(id))) return null
    return { id: value.id, start: { ...(id ? { account_id: id } : {}), ...(id && value.start?.enable_plan_usage === true ? { enable_plan_usage: true as const } : {}) } }
  } catch { return null }
}

export function SignupSiwc({ owner, onBack, onNext, later }: { owner: string | null; onBack: () => void; onNext: (runtime: SignupRuntime, model: string) => void; later: ReactNode }) {
  const { t } = useTranslation()
  const key = owner ? `kait.signup.siwc.attempt:${owner}` : null
  const [hint, setHint] = useState(() => readHint(key))
  const [attempt, setAttempt] = useState<Attempt | null>(null)
  const [status, setStatus] = useState<Status | null>(null)
  const [selected, select] = useState('')
  const [model, setModel] = useState('')
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [catalogError, setCatalogError] = useState<'reauth' | 'generic' | null>(null)
  const [revision, refreshCatalog] = useState(0)
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState(false)
  const [blocked, setBlocked] = useState(false)
  const [pollError, setPollError] = useState(false)
  const [revocation, setRevocation] = useState<'confirmed' | 'unconfirmed' | 'not_applicable' | null>(null)
  const active = useRef<AbortController | null>(null)
  const locked = useRef(false)
  const account = status?.accounts.find(row => row.account_id === selected)
  const connected = status?.available && account?.state === 'connected'
  const waiting = Boolean(hint && (!attempt || pending(attempt)))

  function store(value: Hint | null) {
    setHint(value)
    if (key) try {
      if (value) sessionStorage.setItem(key, JSON.stringify(value))
      else sessionStorage.removeItem(key)
    } catch { /* Only a reload hint, never authority. */ }
  }

  async function refresh(signal: AbortSignal) {
    const next = await apiClient.requestOpenAISiwc<Status>('/status', signal)
    if (!signal.aborted) setStatus(next)
    return next
  }

  async function accept(next: Attempt, original: Start, signal: AbortSignal) {
    if (signal.aborted) return
    if (!SIWC_ID.test(next.attempt_id) || (original.account_id && original.account_id !== next.account_id)) throw new Error('attempt_scope_mismatch')
    if (!pending(next) && next.state === 'connected') {
      if (!next.account_id || !SIWC_ID.test(next.account_id)) throw new Error('account_missing')
      const saved = await refresh(signal)
      if (signal.aborted) return
      if (!saved.available || !saved.accounts.some(row => row.account_id === next.account_id && row.state === 'connected')) throw new Error('account_not_connected')
      select(next.account_id)
    } else if (!pending(next)) {
      await refresh(signal)
      if (signal.aborted) return
      if (next.account_id && SIWC_ID.test(next.account_id)) select(next.account_id)
    }
    setAttempt(next)
    if (pending(next) || next.can_retry) store({ id: next.attempt_id, start: original })
    else store(null)
  }

  useEffect(() => {
    const controller = new AbortController()
    active.current = controller
    void refresh(controller.signal).catch((cause: unknown) => {
      if (controller.signal.aborted) return
      // The client refuses this client-local API outside its exact loopback origin.
      // That is a runtime boundary, not a transient failure: say so instead of
      // inviting a retry that cannot succeed.
      if (cause instanceof Error && cause.message === 'local_same_origin_required') setBlocked(true)
      else setError(true)
    })
      .finally(() => { if (!controller.signal.aborted) setBusy(false) })
    return () => { controller.abort(); active.current = null }
    // The enclosing wizard is keyed by KAIT owner.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (!hint || !waiting || busy || pollError) return
    const controller = new AbortController()
    const timer = window.setTimeout(async () => {
      try {
        const next = await apiClient.requestOpenAISiwc<Attempt>(attemptPath(hint.id), controller.signal)
        if (next.attempt_id !== hint.id) throw new Error('attempt_scope_mismatch')
        await accept(next, hint.start, controller.signal)
      } catch (cause) {
        if (controller.signal.aborted) return
        if (cause instanceof Error && cause.message === 'attempt_not_found') { store(null); setAttempt(null); setError(true) }
        else setPollError(true)
      }
    }, attempt ? 1250 : 0)
    return () => { window.clearTimeout(timer); controller.abort() }
    // Every accepted pending projection schedules one next poll; terminal states stop.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hint, waiting, attempt, busy, pollError])

  useEffect(() => {
    setCatalog(null); setCatalogError(null); setModel('')
    if (!connected || !selected || waiting || busy) return
    const controller = new AbortController()
    void apiClient.requestOpenAISiwc<Catalog>(`${accountPath(selected)}/models`, controller.signal).then(data => {
      if (controller.signal.aborted) return
      if (data.account_id !== selected || !Array.isArray(data.models)) throw new Error('catalog_scope_mismatch')
      setCatalog(data)
    }).catch((cause: unknown) => {
      if (!controller.signal.aborted) setCatalogError(cause instanceof Error && ['reauth_required', 'signed_out', 'plan_usage_disabled'].includes(cause.message) ? 'reauth' : 'generic')
    })
    return () => controller.abort()
  }, [connected, selected, waiting, busy, revision])

  async function action(run: (signal: AbortSignal) => Promise<void>) {
    const signal = active.current?.signal
    if (!signal || locked.current) return
    locked.current = true
    setBusy(true); setError(false); setPollError(false); setCatalog(null); setModel('')
    try { await run(signal) } catch { if (!signal.aborted) setError(true) }
    finally { locked.current = false; if (!signal.aborted) setBusy(false) }
  }
  function start(original: Start, retry?: string) {
    void action(async signal => {
      const next = await apiClient.requestOpenAISiwc<Attempt>('/oauth/start', signal, { ...original, ...(retry ? { retry_attempt_id: retry } : {}) })
      // Keep the new in-flight ID before any follow-up status request can fail.
      if (!signal.aborted && SIWC_ID.test(next.attempt_id)) store({ id: next.attempt_id, start: original })
      setAttempt(null)
      await accept(next, original, signal)
    })
  }
  function cancel() {
    if (!hint) return
    void action(async signal => {
      const next = await apiClient.requestOpenAISiwc<Attempt>(`${attemptPath(hint.id)}/cancel`, signal, {})
      if (next.attempt_id !== hint.id) throw new Error('attempt_scope_mismatch')
      await accept(next, hint.start, signal)
    })
  }
  function signOut() {
    void action(async signal => {
      const result = await apiClient.requestOpenAISiwc<{ account_id: string; state: string; remote_revocation: NonNullable<typeof revocation> }>(`${accountPath(selected)}/sign-out`, signal, {})
      if (signal.aborted) return
      if (result.account_id !== selected || result.state !== 'signed_out') throw new Error('account_scope_mismatch')
      setStatus(current => current && { ...current, accounts: current.accounts.map(row => row.account_id === selected ? { ...row, state: 'signed_out' } : row) })
      setRevocation(result.remote_revocation)
      await refresh(signal)
    })
  }

  return <SignupFrame title={t('signupOnboarding.connectTitle')} step={2} onBack={busy ? undefined : onBack}>
    <p className="studio-signup__lead">{t('signupProvider.siwcGuide')}</p>
    {busy && <p role="status">{t('signupOnboarding.checking')}</p>}
    {error && !blocked && <p role="alert" className="studio-signup__error">{t('signupProvider.siwcError')}</p>}
    {!busy && (status?.available === false || blocked) && <p role="status">{t('signupProvider.siwcUnavailable')}</p>}
    {waiting ? <div className="studio-signup__choices">
      <p role="status">{t(pollError ? 'signupProvider.pollError' : 'signupProvider.waitBrowser')}</p>
      {pollError && <button type="button" onClick={() => setPollError(false)}>{t('signupOnboarding.check')}</button>}
      <button type="button" disabled={busy} onClick={cancel}>{t('signupProvider.cancelSignIn')}</button>
    </div> : <>
      {attempt && attempt.state !== 'connected' && attempt.state !== 'pending' && attempt.state !== 'exchanging' && <p role="status">{t(`signupProvider.attempt.${attempt.state}`)}</p>}
      {revocation && <p role="status">{t(`signupProvider.revocation.${revocation}`)}</p>}
      {status?.available && <>
        <label className="studio-signup__manual">{t('signupProvider.savedAccount')}
          <select value={selected} disabled={busy} onChange={e => { setModel(''); setCatalog(null); setRevocation(null); select(e.target.value) }}>
            <option value="">{t('signupProvider.selectAccount')}</option>
            {status.accounts.filter(row => SIWC_ID.test(row.account_id)).map(row => <option value={row.account_id} key={row.account_id}>{row.display_name} · {t(`signupProvider.account.${row.state}`)}</option>)}
          </select>
        </label>
        <div className="studio-signup__choices">
          <button type="button" className="studio-signup__primary" disabled={busy} onClick={() => start({})}>{t('signupProvider.addAccount')}</button>
          {account && (!connected || catalogError === 'reauth') && <button type="button" disabled={busy} onClick={() => start({ account_id: selected })}>{t('signupProvider.reconnect')}</button>}
          {account?.state === 'plan_usage_disabled' && <button type="button" disabled={busy} onClick={() => start({ account_id: selected, enable_plan_usage: true })}>{t('signupProvider.consent')}</button>}
          {account && account.state !== 'signed_out' && <button type="button" disabled={busy} onClick={signOut}>{t('signupProvider.signOut')}</button>}
          {attempt?.can_retry && hint && (hint.start.account_id ?? '') === selected && <button type="button" disabled={busy} onClick={() => start(hint.start, hint.id)}>{t('signupProvider.retryAttempt')}</button>}
        </div>
      </>}
      {(!status?.available || error || catalogError) && !blocked && <button type="button" disabled={busy} onClick={() => void action(async signal => { await refresh(signal); refreshCatalog(n => n + 1) })}>{t('signupOnboarding.check')}</button>}
      {connected && !busy && <>
        {catalogError ? <p role="alert">{t('signupProvider.catalogError')}</p> : !catalog?.models.length ? <p role="status">{t(catalog ? 'signupOnboarding.modelsMissing' : 'signupOnboarding.modelsLoading')}</p> :
          <label className="studio-signup__manual">{t('signupOnboarding.model')}
            <select value={model} onChange={e => setModel(e.target.value)}><option value="">{t('signupProvider.selectModel')}</option>
              {catalog.models.map(row => <option key={row.slug} value={row.slug}>{row.display_name} ({row.slug})</option>)}
            </select>
          </label>}
        <button type="button" className="studio-signup__primary" disabled={!model || catalog?.account_id !== selected || !catalog.models.some(row => row.slug === model)} onClick={() => onNext({ kind: 'siwc', accountId: selected }, model)}>{t('signupOnboarding.next')}</button>
      </>}
    </>}
    {!busy && !waiting && later}
  </SignupFrame>
}

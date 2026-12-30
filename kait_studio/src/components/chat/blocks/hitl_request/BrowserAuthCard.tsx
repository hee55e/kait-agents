import { useEffect, useId, useLayoutEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { ArrowUpRight, Check, Eye, EyeOff, Github, Globe2, LockKeyhole, ShieldCheck } from 'lucide-react'
import { sealBrowserLogin } from '../../../../api/browserLoginEnvelope'
import apiClient from '../../../../api/client'
import { useTranslation } from '../../../../locales'
import { BROWSER_LOGIN_FOCUS_EVENT, readManagedLoginOffer, RESPONSE_LOGIN_READY_EVENT, type ResponseLoginReady, type BrowserAuthPrompt, type BrowserLoginFocus, type ResponseLoginOfferAnchor } from '../../contracts/browserAuth'
import useStore from '../../../../stores/useStore'


export default function BrowserAuthCard({ prompt, status, expiresAt, durable = false, vaultOnly = false, saveCard }: {
  prompt: BrowserAuthPrompt; status?: string; expiresAt?: number; durable?: boolean; vaultOnly?: boolean
  saveCard?: { sessionId: string; executionId: string; requestId: string; origin: string }
}) {
  const { locale } = useTranslation()
  const ko = locale === 'ko'
  const id = useId()
  const login = prompt.kind === 'login'
  const [showPassword, setShowPassword] = useState(false)
  const [ready, setReady] = useState(false)
  const [now, setNow] = useState(Date.now)
  const inFlight = useRef(false)
  const loginRequest = useRef<AbortController | null>(null)
  const [verdict, setVerdict] = useState<'pending' | 'retry' | 'verified' | 'saved' | 'aborted'>('pending')
  const [busy, setBusy] = useState(false)
  const verified = status === 'approved' || status === 'verified' || (!durable && verdict === 'verified')
  const expired = expiresAt !== undefined && now >= expiresAt
  const attemptFailed = Boolean(saveCard) && (verdict === 'aborted' || verdict === 'retry')
  const canEnter = login && status === 'pending' && (verdict === 'pending' || attemptFailed) && !verified
  const actionable = canEnter && !expired
  const retry = verdict === 'retry' || status === 'retry'
  useLayoutEffect(() => () => loginRequest.current?.abort(), [prompt.challenge_id])
  useLayoutEffect(() => {
    if (status !== 'pending' && !(durable && status === 'checking')) loginRequest.current?.abort()
  }, [durable, status])

  useEffect(() => {
    if (!canEnter || expiresAt === undefined) return
    setNow(Date.now())
    const timeout = window.setTimeout(() => setNow(Date.now()), Math.min(2_147_483_647, Math.max(0, expiresAt - Date.now())))
    return () => window.clearTimeout(timeout)
  }, [canEnter, expiresAt])

  function updateReady(form: HTMLFormElement) {
    const field = form.elements.namedItem('auth_code') as HTMLInputElement | null
    const identifier = form.elements.namedItem('identifier') as HTMLInputElement | null
    setReady(Boolean(identifier?.value.trim() && field?.value))
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!actionable || inFlight.current || (expiresAt !== undefined && Date.now() >= expiresAt)) return
    const field = event.currentTarget.elements.namedItem('auth_code') as HTMLInputElement | null
    const identifier = event.currentTarget.elements.namedItem('identifier') as HTMLInputElement | null
    if (!field?.value || !identifier?.value.trim()) return
    inFlight.current = true
    let account = identifier.value.trim()
    let value = field.value
    const controller = new AbortController()
    loginRequest.current = controller
    const seal = (publicKey: string, attemptId: string) => {
      const sealed = sealBrowserLogin(publicKey, attemptId ?? prompt.challenge_id, prompt.origin, account, value)
      account = ''
      value = ''
      return sealed
    }
    const request = saveCard
      ? apiClient.submitBrowserLogin(prompt.challenge_id, seal, controller.signal, saveCard)
      : apiClient.submitBrowserLogin(prompt.challenge_id, seal, controller.signal)
    field.value = ''
    identifier.value = ''
    setShowPassword(false)
    setReady(false)
    setBusy(true)
    try {
      const result = await request
      if (!controller.signal.aborted) setVerdict(result)
    } catch { setVerdict('aborted') }
    finally { account = ''; value = ''; loginRequest.current = null; inFlight.current = false; setBusy(false) }
  }

  if (prompt.kind === 'managed_login') return <ManagedBrowserLoginCard prompt={prompt} status={status} />

  if (prompt.kind === 'official_login') return (
    <section aria-labelledby={`${id}-title`} className="my-2 grid w-full max-w-[368px] gap-3 rounded-2xl bg-ide-panel p-4 text-sm text-ide-text shadow-sm">
      <div className="flex items-start gap-2.5">
        <Globe2 size={23} className="mt-0.5 shrink-0" aria-hidden="true" />
        <div><h3 id={`${id}-title`} className="m-0 text-base font-semibold">{ko ? 'GitHub 로그인' : 'Sign in to GitHub'}</h3><p className="m-0 text-xs text-ide-muted">github.com</p></div>
      </div>
      <a href="https://github.com/login" target="_blank" rel="noopener noreferrer" className="flex min-h-11 items-center justify-center rounded-full bg-ide-text px-4 font-semibold text-ide-bg">
        {ko ? 'GitHub 공식 로그인 열기' : 'Open official GitHub sign-in'}
      </a>
      <p className="m-0 text-xs text-ide-muted">{ko ? '공식 페이지에서 로그인 방식을 선택해. 로그인 정보는 KAIT에 입력하지 않아.' : 'Choose a sign-in method on GitHub. You won’t enter credentials in KAIT.'}</p>
    </section>
  )

  if (status === 'saved' || verdict === 'saved') return <p role="status" className="my-2 flex items-center gap-2 text-sm text-ide-text"><Check size={16} aria-hidden="true" />{ko ? '금고에 저장됨 · 아직 로그인 확인 전' : 'Saved to vault · sign-in not yet verified'}</p>

  if (verified) return <p role="status" className="my-1 flex items-center gap-2 text-sm text-ide-text"><Check size={16} aria-hidden="true" />{durable
    ? (ko ? '로그인 확인됨' : 'Sign-in verified')
    : (ko ? (login ? '인증 확인됨' : '인증번호 제출 완료') : 'Authentication verified')}</p>

  const inactiveText = status === 'preparing' ? (ko ? '보호 입력을 준비 중이에요…' : 'Preparing protected input…')
    : status === 'checking' || (durable && verdict === 'verified') ? (vaultOnly ? (ko ? '금고 저장 확인 중…' : 'Confirming vault storage…') : (ko ? '브라우저 로그인 확인 중…' : 'Checking the browser sign-in…'))
    : status === 'expired' || expired ? (ko ? '이 인증 요청은 만료됐어요.' : 'This authentication request expired.')
    : status === 'cancelled' ? (ko ? '로그인 요청을 취소했어요.' : 'Sign-in request cancelled.')
    : login && retry ? (ko ? '로그인 정보를 다시 입력하려면 새 카드가 필요해.' : 'A new card is needed to try again.')
    : !login ? (ko ? '이 카드에서는 보호된 인증번호 입력을 사용할 수 없어요. 인증번호를 채팅에 보내지 마세요.' : 'Protected code entry is unavailable on this card. Do not send your code in chat.')
    : (ko ? '이 인증 요청은 더 이상 입력을 받을 수 없어.' : 'This request can no longer accept input.')

  const domain = new URL(prompt.origin).hostname
  return (
    <form onSubmit={submit} onChange={event => updateReady(event.currentTarget)} aria-labelledby={`${id}-title`} className="my-2 grid w-full min-w-0 max-w-[25rem] gap-4 rounded-[1.5rem] border border-ide-border bg-ide-panel p-4 font-sans text-sm leading-relaxed text-ide-text [overflow-wrap:anywhere] [word-break:keep-all] sm:p-5">
      <div className="flex min-w-0 items-start gap-2.5">
        <span className="grid size-10 shrink-0 place-items-center rounded-xl bg-ide-bg" aria-hidden="true">
          {login ? (vaultOnly ? <LoginSiteIcon origin={prompt.origin} /> : <Globe2 size={21} />) : <ShieldCheck size={21} />}
        </span>
        <div className="min-w-0"><h3 id={`${id}-title`} className="m-0 text-lg font-semibold leading-snug">{login ? (ko ? `${domain} 로그인` : `Sign in to ${domain}`) : (ko ? `${domain} 인증번호` : `Verification code for ${domain}`)}</h3><p className="m-0 break-all text-xs text-ide-muted" dir="ltr">{prompt.origin}</p></div>
      </div>
      {actionable ? <>
          {attemptFailed && !busy && <p role="status" className="m-0 text-ide-muted">{ko
            ? '저장을 확인하지 못했어요. 아직 열려 있다면 다시 입력해 주세요.'
            : 'Could not confirm the save. If the card is still open, enter your details again.'}</p>}
          <label className="grid gap-1.5">{ko ? '아이디, 이메일 또는 전화번호' : 'Username, email, or phone'}
            <input name="identifier" autoComplete="off" autoCapitalize="none" spellCheck={false} required maxLength={512} disabled={busy} inputMode="text" className="min-h-[48px] w-full min-w-0 rounded-xl bg-ide-bg px-3 text-base text-ide-text" />
          </label>
          <div className="grid gap-1.5">
            <label htmlFor={`${id}-password`}>{ko ? '비밀번호' : 'Password'}</label>
            <div className="relative">
              <input id={`${id}-password`} name="auth_code" type={showPassword ? 'text' : 'password'} autoComplete="off" autoCapitalize="none" spellCheck={false} required maxLength={1024} disabled={busy} className="min-h-[48px] w-full min-w-0 rounded-xl bg-ide-bg pl-3 pr-12 text-base text-ide-text" />
              <button type="button" className="absolute inset-y-0 right-0 grid w-11 place-items-center" disabled={busy} aria-label={ko ? '비밀번호 표시' : 'Show password'} aria-pressed={showPassword} onClick={() => setShowPassword(value => !value)}>{showPassword ? <EyeOff size={17} /> : <Eye size={17} />}</button>
            </div>
          </div>
          <details className="text-sm text-ide-muted">
            <summary className="w-fit cursor-pointer py-2 underline underline-offset-4">{ko ? '로그인 정보가 기억나지 않으시나요?' : 'Forgot your sign-in details?'}</summary>
            <p className="m-0 pt-1">{ko ? '해당 서비스의 공식 사이트에서 아이디를 찾거나 비밀번호를 재설정해 주세요. 대화창에는 로그인 정보를 보내지 마세요.' : 'Recover your username or reset your password on the official site. Do not send sign-in details in the conversation.'}</p>
          </details>
        <button type="submit" disabled={busy || !ready} className="min-h-[48px] rounded-full bg-ide-text px-3 text-base font-semibold text-ide-bg disabled:opacity-60">{busy ? (ko ? '확인 중…' : 'Checking…') : (vaultOnly ? (ko ? '금고에 저장하고 계속' : 'Save to vault and continue') : (ko ? '로그인' : 'Sign in'))}</button>
        <small className="flex items-start gap-2 rounded-xl border border-ide-border px-3 py-2.5 text-[0.8125rem] leading-relaxed text-ide-muted">
          <LockKeyhole size={14} className="mt-1 shrink-0" aria-hidden="true" />
          <span>{ko ? '로그인 정보는 암호화로 보호되며, AI도 볼 수 없습니다.' : 'Sign-in details are encrypted and hidden from the AI.'}</span>
        </small>
      </> : <p role="status" className="m-0 text-ide-muted">{inactiveText}</p>}
    </form>
  )
}

function LoginSiteIcon({ origin }: { origin: string }) {
  const [failed, setFailed] = useState(false)
  // The label and password destination are the verified offer's exact origin,
  // not a model-supplied image or the site logo. Request no referrer or cookies.
  return failed ? <Globe2 size={21} /> : <img alt="" aria-hidden="true" className="size-5 rounded-sm"
    src={`${origin}/favicon.ico`} referrerPolicy="no-referrer" crossOrigin="anonymous" onError={() => setFailed(true)} />
}
const isInProgress = (status: string) => status === 'pending' || status === 'preparing' || status === 'checking'

export function ActiveBrowserLoginOffer({ sessionId, requestId, anchor }: { sessionId: string; requestId?: string; anchor?: ResponseLoginOfferAnchor }) {
  const { executionId, turnId, origin } = anchor || {}
  const ko = useTranslation().locale === 'ko'
  const [offer, setOffer] = useState<ReturnType<typeof readManagedLoginOffer>>()
  const [checking, setChecking] = useState(true)
  const [cancelling, setCancelling] = useState(false)
  const [cancelFailed, setCancelFailed] = useState(false)
  const cancelVersion = useRef(0)
  useEffect(() => {
    const controller = new AbortController()
    let timer: number | undefined
    let fetching = false
    let refreshAfterFetch = false
    let missingRetries = 0
    let receivedOffer = false
    async function refresh() {
      if (fetching || controller.signal.aborted) return
      fetching = true
      const version = cancelVersion.current
      window.clearTimeout(timer)
      let retry = false
      try {
        const rows = await apiClient.listBrowserLoginOffers(sessionId, controller.signal, { requestId, executionId, turnId, origin })
        if (controller.signal.aborted || version !== cancelVersion.current) { retry = true; return }
        const next = rows.map(row => readManagedLoginOffer(row, sessionId, requestId,
          executionId && origin ? { executionId, turnId, origin } : undefined)).find(Boolean)
        const current = next && isInProgress(next.status) && next.expiresAt !== undefined && next.expiresAt <= Date.now()
          ? { ...next, status: 'expired' as const } : next
        setOffer(current)
        if (current) {
          receivedOffer = true
          missingRetries = 0
        }
        // The history anchor can arrive before the read model exposes its offer.
        // Missing data never enables input, and old anchors do not poll indefinitely.
        retry = current ? isInProgress(current.status) : Boolean(executionId && origin) && missingRetries++ < 2
      } catch {
        if (controller.signal.aborted || version !== cancelVersion.current) { retry = true; return }
        setOffer(undefined)
        retry = receivedOffer || missingRetries++ < 2
      } finally {
        fetching = false
        if (!controller.signal.aborted) {
          setChecking(!receivedOffer && retry)
          if (refreshAfterFetch) {
            refreshAfterFetch = false
            if (!receivedOffer) void refresh()
            else if (retry) timer = window.setTimeout(refresh, 5000)
          } else if (retry) timer = window.setTimeout(refresh, 5000)
        }
      }
    }
    function refreshOnReturn() {
      if (document.visibilityState === 'visible') void refresh()
    }
    function onOfferReady(event: Event) {
      const detail = (event as CustomEvent<ResponseLoginReady>).detail
      if (!detail || !executionId || detail.sessionId !== sessionId || detail.executionId !== executionId ||
          (turnId && detail.turnId !== turnId)) return
      if (fetching) refreshAfterFetch = true
      else void refresh()
    }
    window.addEventListener(RESPONSE_LOGIN_READY_EVENT, onOfferReady)
    void refresh()
    window.addEventListener('focus', refresh)
    window.addEventListener('online', refresh)
    document.addEventListener('visibilitychange', refreshOnReturn)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
      window.removeEventListener(RESPONSE_LOGIN_READY_EVENT, onOfferReady)
      window.removeEventListener('focus', refresh)
      window.removeEventListener('online', refresh)
      document.removeEventListener('visibilitychange', refreshOnReturn)
    }
  }, [sessionId, requestId, executionId, turnId, origin])
  const viewportPresent = useStore(state => Boolean(offer?.prompt.viewport_id && state.viewportInstances.some(instance =>
    instance.type === 'browser' && instance.state?.viewport_id === offer.prompt.viewport_id &&
    typeof instance.sessionId === 'string' && `browser:${instance.sessionId.replace(/^browser:/, '')}` === offer.prompt.browser_session_id)))
  if (!offer) return <p role="status" className="my-2 text-sm text-ide-muted">{checking
    ? (ko ? '로그인 요청 확인 중…' : 'Checking sign-in request…')
    : (ko ? '로그인 요청을 확인할 수 없어.' : 'Sign-in request unavailable.')}</p>
  const currentOffer = offer
  async function cancel() {
    if (cancelling || !isInProgress(currentOffer.status)) return
    setCancelling(true)
    setCancelFailed(false)
    try {
      const row = await apiClient.cancelBrowserLoginOffer(currentOffer.executionId, currentOffer.requestId)
      const next = readManagedLoginOffer(row, sessionId, currentOffer.requestId, anchor)
      if (!next || next.executionId !== currentOffer.executionId || isInProgress(next.status)) throw new Error('Offer not settled')
      cancelVersion.current++
      setOffer(next)
    } catch { setCancelFailed(true) }
    finally { setCancelling(false) }
  }
  const footer = isInProgress(offer.status) ? <div className="flex flex-wrap items-center gap-2 text-sm">
      <button type="button" onClick={cancel} disabled={cancelling} className="min-h-11 rounded-lg px-2 text-ide-muted underline underline-offset-4 disabled:opacity-60">
        {ko ? (cancelling ? '취소 중…' : '로그인 요청 취소') : (cancelling ? 'Cancelling…' : 'Cancel sign-in request')}
      </button>
      {cancelFailed && <span role="alert">{ko ? '취소하지 못했어. 다시 시도해 줘.' : 'Could not cancel. Try again.'}</span>}
    </div> : undefined
  if (offer.prompt.kind === 'login') return <>
    <BrowserAuthCard key={offer.prompt.challenge_id} prompt={offer.prompt} status={cancelling ? 'checking' : offer.status}
      expiresAt={offer.expiresAt} durable vaultOnly={Boolean(anchor)} saveCard={offer.renewable ? {
        sessionId, executionId: offer.executionId, requestId: offer.requestId, origin: offer.prompt.origin,
      } : undefined} />
    {footer}
  </>
  return <ManagedBrowserLoginCard prompt={offer.prompt} status={offer.status === 'verified' ? 'approved' : offer.status}
    viewportPresent={viewportPresent && !cancelling} expiresAt={offer.expiresAt} footer={footer} />
}
function ManagedBrowserLoginCard({ prompt, status, viewportPresent = true, expiresAt, footer }: { prompt: BrowserAuthPrompt; status?: string; viewportPresent?: boolean; expiresAt?: number; footer?: ReactNode }) {
  const ko = useTranslation().locale === 'ko'
  const titleId = useId()
  const [unavailable, setUnavailable] = useState(false)
  const pending = status === 'pending'
  const verified = status === 'approved'

  async function revealBrowser() {
    if (!pending || !viewportPresent || !prompt.viewport_id || (expiresAt !== undefined && Date.now() >= expiresAt)) return
    const state = useStore.getState()
    const viewport = state.viewportInstances.find(instance => instance.type === 'browser' &&
      (instance.id === prompt.viewport_id || instance.state?.viewport_id === prompt.viewport_id))
    if (!viewport) { setUnavailable(true); return }
    setUnavailable(false)
    state.activateViewport(viewport.id)
    const { openViewportPanel } = state as typeof state & { openViewportPanel?: () => void }
    openViewportPanel?.()
    let selected: Promise<boolean> | undefined
    const detail: BrowserLoginFocus = { ...prompt, accept: (result) => { selected ??= result } }
    // Give the revealed renderer a chance to mount before delivering its exact target pair.
    for (let attempt = 0; attempt < 5 && !selected; attempt++) {
      window.dispatchEvent(new CustomEvent(BROWSER_LOGIN_FOCUS_EVENT, { detail }))
      if (!selected) await new Promise(resolve => window.setTimeout(resolve, 100))
    }
    setUnavailable(!(await selected?.catch(() => false)))
  }

  return (
    <section aria-labelledby={titleId} className="my-2 grid w-full min-w-0 max-w-[25rem] gap-4 rounded-[1.25rem] bg-ide-panel p-4 text-ide-text [word-break:keep-all] [overflow-wrap:anywhere] sm:p-5">
      <header className="flex min-w-0 items-center gap-3">
        <span className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-ide-bg" aria-hidden="true"><Github size={21} /></span>
        <div className="min-w-0">
          <h3 id={titleId} className="m-0 text-[1.125rem] font-semibold leading-snug">{ko ? 'GitHub 로그인' : 'Sign in to GitHub'}</h3>
          <p className="m-0 text-[.8125rem] leading-normal text-ide-muted" dir="ltr">github.com</p>
        </div>
      </header>
      {pending && viewportPresent && <button type="button" onClick={revealBrowser} className="flex min-h-12 w-full items-center justify-between gap-3 rounded-2xl bg-ide-bg px-4 py-2.5 text-left text-[.9375rem] font-semibold leading-snug focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2">
        <span>{ko ? 'GitHub 로그인 방식 선택' : 'Choose a GitHub sign-in method'}</span><ArrowUpRight size={17} className="shrink-0" aria-hidden="true" />
      </button>}
      <div className="flex min-w-0 items-start gap-2.5 text-[.8125rem] leading-relaxed text-ide-muted">
        {verified ? <Check size={16} className="mt-0.5 shrink-0" aria-hidden="true" /> : <LockKeyhole size={15} className="mt-0.5 shrink-0" aria-hidden="true" />}
        <p role="status" className="m-0">{verified
          ? (ko ? 'GitHub 로그인 확인됨' : 'GitHub sign-in verified')
          : !pending ? (ko ? '로그인 요청이 종료됐어.' : 'This sign-in request has ended.')
          : !viewportPresent ? (ko ? '이 요청은 지정된 데스크톱 브라우저에서만 열 수 있어.' : 'This request can only open in its assigned desktop browser.')
          : unavailable ? (ko ? '지정된 브라우저를 열 수 없어. 로그인 카드를 다시 요청해 줘.' : 'The assigned browser is unavailable. Request a new sign-in card.')
          : (ko ? '로그인 정보는 GitHub에만 입력해. 인증이 확인되면 작업이 이어져.' : 'Enter sign-in details only on GitHub. Work continues after verification.')}</p>
      </div>
      {footer}
    </section>
  )
}

import { useEffect, useRef, useState } from 'react'
import { useTranslation } from '../../locales'
import { changeApprovalRequest, readApprovalRequest, type DirectApprovalRequest, type ManagerTransportResponse } from './onboardingApproval'

interface Props {
  request: DirectApprovalRequest
  onResolved: () => void
  onBack: (request: DirectApprovalRequest) => void
}

const STATUS_KEYS = {
  pending: 'onboardingApproval.statusPending',
  approved: 'onboardingApproval.statusApproved',
  rejected: 'onboardingApproval.statusRejected',
  cancelled: 'onboardingApproval.statusCancelled',
  expired: 'onboardingApproval.statusExpired',
  dispatching: 'onboardingApproval.statusDispatching',
  completed: 'onboardingApproval.statusCompleted',
  failed: 'onboardingApproval.statusFailed',
  held: 'onboardingApproval.statusHeld',
} as const

// The failure screen shows one readable sentence; the raw payload stays behind a detail.
function failureMessage(response: ManagerTransportResponse | null): string | null {
  if (!response) return null
  if (typeof response.error === 'string' && response.error.trim()) return response.error
  const output = response.output as { error?: { message?: unknown } | string; message?: unknown } | null
  if (!output || typeof output !== 'object') return null
  const nested = output.error
  if (typeof nested === 'string' && nested.trim()) return nested
  if (nested && typeof nested === 'object' && typeof nested.message === 'string' && nested.message.trim()) return nested.message
  if (typeof output.message === 'string' && output.message.trim()) return output.message
  return null
}

export default function OnboardingApprovalReview({ request, onResolved, onBack }: Props) {
  const { t } = useTranslation()
  const [current, setCurrent] = useState(request)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const controller = useRef<AbortController | null>(null)
  useEffect(() => {
    const active = new AbortController()
    controller.current = active
    return () => { active.abort(); controller.current = null }
  }, [])

  const apply = async (action: 'approve' | 'reject' | 'cancel' | 'dispatch' | 'refresh') => {
    const signal = controller.current?.signal
    if (!signal || signal.aborted || busy) return
    setBusy(true)
    setError(null)
    try {
      let next = action === 'refresh'
        ? await readApprovalRequest(current.request_id, signal)
        : await changeApprovalRequest(current, action, signal)
      if (signal.aborted) return
      setCurrent(next)
      // Only this explicit click may start execution. Render/reload/refresh never do.
      if (action === 'approve' && next.status === 'approved') {
        next = await changeApprovalRequest(next, 'dispatch', signal)
        if (signal.aborted) return
        setCurrent(next)
      }
      if (next.status === 'completed') onResolved()
    } catch (caught) {
      if (!signal.aborted) setError(caught instanceof Error ? caught.message : t('onboardingApproval.requestFailed'))
    } finally {
      if (!signal.aborted) setBusy(false)
    }
  }

  const canCancel = current.status === 'pending' || current.status === 'approved'
  const mutating = current.raw_args.action === 'provision'
  const applying = current.raw_args.action === 'apply'
  const planning = current.raw_args.action === 'plan'
  const statusLabel = t(STATUS_KEYS[current.status])
  const title = mutating ? t('onboardingApproval.titleProvision')
    : applying ? t('onboardingApproval.titleApply')
      : planning ? t('onboardingApproval.titlePlan')
        : t('onboardingApproval.titleAccess')
  const bodyDetail = mutating ? t('onboardingApproval.bodyProvision')
    : applying ? t('onboardingApproval.bodyApply')
      : planning ? t('onboardingApproval.bodyPlan')
        : t('onboardingApproval.bodyAccess')
  return (
    <section aria-label={t('onboardingApproval.ariaLabel')} className="mx-auto w-full max-w-3xl px-6 py-10 text-ide-text">
      <p className="text-xs font-semibold uppercase tracking-widest text-ide-muted">{t('onboardingApproval.badge', { status: statusLabel })}</p>
      <h1 className="mt-3 text-2xl font-semibold">{title}</h1>
      <p className="mt-3 text-sm leading-6 text-ide-muted">
        {t('onboardingApproval.bodyBase')} {bodyDetail}
      </p>
      <dl className="mt-5 grid grid-cols-[auto_1fr] gap-x-5 gap-y-2 text-sm">
        <dt className="text-ide-muted">{t('onboardingApproval.reason')}</dt><dd>{current.reason}</dd>
        <dt className="text-ide-muted">{t('onboardingApproval.expires')}</dt><dd>{new Date(current.expires_at * 1000).toLocaleString()}</dd>
      </dl>
      <h2 className="mt-6 text-sm font-semibold">{t('onboardingApproval.preparedInputs')}</h2>
      <pre className="mt-2 max-h-[42vh] overflow-auto whitespace-pre-wrap break-words bg-ide-bg p-4 text-xs leading-5">{JSON.stringify(current.prepared_args, null, 2)}</pre>
      {JSON.stringify(current.raw_args) !== JSON.stringify(current.prepared_args) && (
        <details className="mt-3 text-sm"><summary>{t('onboardingApproval.originalInputs')}</summary><pre className="overflow-auto whitespace-pre-wrap text-xs">{JSON.stringify(current.raw_args, null, 2)}</pre></details>
      )}
      {(current.status === 'dispatching' || current.status === 'held') && <p role="status" className="mt-4 text-sm text-amber-400">{t('onboardingApproval.claimedNotice')}</p>}
      {['rejected', 'cancelled', 'expired'].includes(current.status) && <p role="status" className="mt-4 text-sm">{t('onboardingApproval.cannotExecute')}</p>}
      {current.status === 'failed' && <div className="mt-4 text-sm text-amber-400">
        <p className="font-semibold">{t('onboardingApproval.failureTitle')}</p>
        <p className="mt-1">{failureMessage(current.response) ?? t('onboardingApproval.failureNoMessage')}</p>
        <details className="mt-2 text-xs"><summary>{t('onboardingApproval.failureRaw')}</summary><pre className="mt-2 whitespace-pre-wrap">{JSON.stringify(current.response, null, 2)}</pre></details>
      </div>}
      {error && <p role="alert" className="mt-4 text-sm text-amber-400">{error} {t('onboardingApproval.noAutoRetry')}</p>}
      <div className="mt-6 flex flex-wrap gap-3">
        {current.status === 'pending' && <>
          <button type="button" disabled={busy} onClick={() => void apply('approve')} className="rounded-lg bg-ide-accent px-4 py-2 font-semibold text-[color:var(--on-accent-fill)]">{t('onboardingApproval.approve')}</button>
          <button type="button" disabled={busy} onClick={() => void apply('reject')} className="px-4 py-2">{t('onboardingApproval.reject')}</button>
        </>}
        {current.status === 'approved' && <button type="button" disabled={busy} onClick={() => void apply('dispatch')} className="rounded-lg bg-ide-accent px-4 py-2 text-[color:var(--on-accent-fill)]">{t('onboardingApproval.dispatch')}</button>}
        {canCancel && <button type="button" disabled={busy} onClick={() => void apply('cancel')} className="px-4 py-2">{t('onboardingApproval.cancel')}</button>}
        <button type="button" disabled={busy} onClick={() => void apply('refresh')} className="px-4 py-2">{t('onboardingApproval.refresh')}</button>
        <button type="button" disabled={busy} onClick={() => onBack(current)} className="px-4 py-2">{t('onboardingApproval.back')}</button>
      </div>
      <p className="mt-5 text-xs text-ide-muted">{t('onboardingApproval.retentionNote')}</p>
    </section>
  )
}

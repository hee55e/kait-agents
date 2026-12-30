import { useCallback, useEffect, useRef, useState } from 'react'
import clsx from 'clsx'
import { Loader2, ShieldAlert, ShieldCheck, ShieldQuestion } from 'lucide-react'

import { apiClient } from '../../api/client'
import { createSkillLifecycleApi } from '../../api/skillLifecycleApi'
import type { SkillAdmissionDetail, SkillAdmissionState } from '../../api/skillLifecycle.contract'
import { useTranslation } from '../../locales'

const lifecycleApi = createSkillLifecycleApi(apiClient.client)

const STATE_ICON: Record<SkillAdmissionState, typeof ShieldCheck> = {
  trusted: ShieldCheck,
  review: ShieldQuestion,
  blocked: ShieldAlert,
}

const STATE_TONE: Record<SkillAdmissionState, string> = {
  trusted: 'text-[color:var(--status-success-text)]',
  review: 'text-[color:var(--status-warning-text)]',
  blocked: 'text-[color:var(--status-danger-text)]',
}

/**
 * Owner review of one Skill version before it may reach the model.
 *
 * The body is shown as plain text only. It can contain scripts, so it is never
 * rendered as HTML, never executed, and never turned into a link.
 *
 * Trusting a version requires the account password as re-authentication. The
 * password lives only in the input element and a ref: it is not stored in
 * component state, not persisted, not logged, and is cleared the moment the
 * request is sent.
 */
export default function SkillAdmissionPanel({
  name,
  processorId,
  onDecided,
}: {
  name: string
  processorId?: string
  onDecided?: (state: SkillAdmissionState) => void
}) {
  const { t } = useTranslation()
  const [detail, setDetail] = useState<SkillAdmissionDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadFailed, setLoadFailed] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)
  const passwordRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setLoadFailed(false)
    setDetail(null)
    setConfirming(false)
    setSubmitError(null)
    lifecycleApi.getAdmission(name, { processorId, signal: controller.signal })
      .then((value) => { if (!controller.signal.aborted) setDetail(value) })
      .catch(() => { if (!controller.signal.aborted) setLoadFailed(true) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [name, processorId])

  const clearPassword = useCallback(() => {
    if (passwordRef.current) passwordRef.current.value = ''
  }, [])

  const decide = useCallback(async (allow: boolean) => {
    if (!detail) return
    // Re-authentication is only meaningful for granting trust.
    const password = allow ? passwordRef.current?.value ?? '' : ''
    if (allow && !password) {
      setSubmitError(t('skills.lifecycle.admission.passwordRequired'))
      return
    }
    setSubmitting(true)
    setSubmitError(null)
    try {
      const pending = lifecycleApi.decideAdmission(
        name,
        {
          revision: detail.revision,
          source_id: detail.source_id,
          allow,
          ...(allow ? { owner_password: password } : {}),
        },
        { processorId },
      )
      // Do not leave a reusable credential in the DOM while the request is pending.
      clearPassword()
      const result = await pending
      setConfirming(false)
      setDetail((current) => (current ? { ...current, state: result.state } : current))
      onDecided?.(result.state)
    } catch (error) {
      clearPassword()
      // Map the server's own reason codes, so a wrong password is never reported
      // as an unexplained failure. The admission router answers 422
      // `skill_reauthentication_required` for a rejected re-authentication.
      const response = (error as { response?: { status?: number; data?: { detail?: unknown } } })?.response
      const status = response?.status
      const code = typeof response?.data?.detail === 'string' ? response.data.detail : ''
      if (code === 'skill_reauthentication_required') {
        setSubmitError(t('skills.lifecycle.admission.passwordRejected'))
      } else if (code === 'skill_reauthentication_limited') {
        setSubmitError(t('skills.lifecycle.admission.rateLimited'))
      } else if (code === 'skill_revision_changed') {
        setSubmitError(t('skills.lifecycle.admission.revisionChanged'))
      } else if (status === 409) {
        // `skill_not_reviewable`: a bundled or blocked version cannot be decided.
        setSubmitError(t('skills.lifecycle.admission.notReviewable'))
      } else {
        setSubmitError(t('skills.lifecycle.admission.decisionFailed'))
      }
    } finally {
      setSubmitting(false)
    }
  }, [clearPassword, detail, name, onDecided, processorId, t])

  if (loading) {
    return (
      <section className="space-y-2 p-5 text-sm text-ide-muted">
        <span role="status" className="inline-flex items-center gap-2">
          <Loader2 size={14} className="animate-spin" />
          {t('skills.lifecycle.admission.loading')}
        </span>
      </section>
    )
  }

  if (loadFailed || !detail) {
    return (
      <section className="p-5 text-sm text-[color:var(--status-danger-text)]">
        <p role="alert">{t('skills.lifecycle.admission.loadFailed')}</p>
      </section>
    )
  }

  const Icon = STATE_ICON[detail.state] ?? ShieldQuestion
  const hasBody = typeof detail.body === 'string' && detail.body.length > 0
  const canTrust = detail.state === 'review' && hasBody

  return (
    <section className="space-y-4 p-5">
      <div className="flex items-start gap-2">
        <Icon size={16} className={clsx('mt-0.5 shrink-0', STATE_TONE[detail.state])} />
        <div className="min-w-0">
          <div className={clsx('text-sm font-semibold', STATE_TONE[detail.state])}>
            {t(`skills.lifecycle.admission.state.${detail.state}`)}
          </div>
          <p className="mt-1 text-xs leading-relaxed text-ide-muted">
            {t('skills.lifecycle.admission.warning')}
          </p>
        </div>
      </div>

      <dl className="grid grid-cols-1 gap-1.5 rounded-xl bg-ide-panel/70 p-3 font-mono text-[10px] text-ide-muted">
        <div className="flex gap-2">
          <dt className="shrink-0 font-sans font-semibold uppercase tracking-[0.14em]">{t('skills.lifecycle.admission.revision')}</dt>
          <dd className="min-w-0 break-all">{detail.revision}</dd>
        </div>
        <div className="flex gap-2">
          <dt className="shrink-0 font-sans font-semibold uppercase tracking-[0.14em]">{t('skills.lifecycle.admission.sourceId')}</dt>
          <dd className="min-w-0 break-all">{detail.source_id}</dd>
        </div>
      </dl>

      {hasBody ? (
        <div>
          <div className="mb-2 text-[10px] font-bold uppercase tracking-[0.18em] text-ide-muted">
            {t('skills.lifecycle.admission.bodyLabel')}
          </div>
          {/* Plain text only: no HTML, no markdown, no link resolution. */}
          <pre className="max-h-[320px] overflow-auto whitespace-pre-wrap break-words rounded-xl bg-ide-bg p-3 font-mono text-[11px] leading-6 text-ide-text custom-scrollbar">
            {detail.body}
          </pre>
        </div>
      ) : (
        <p className="text-xs leading-relaxed text-ide-muted">{t('skills.lifecycle.admission.noBody')}</p>
      )}

      {canTrust && !confirming && (
        <button
          type="button"
          onClick={() => { setConfirming(true); setSubmitError(null) }}
          className="min-h-9 rounded-xl bg-ide-panel px-3 text-xs font-semibold text-ide-text transition-colors hover:bg-ide-hover"
        >
          {t('skills.lifecycle.admission.trustAction')}
        </button>
      )}

      {canTrust && confirming && (
        <div className="space-y-2 rounded-xl border border-ide-border/70 p-3">
          <p className="text-xs leading-relaxed text-ide-text">
            {t('skills.lifecycle.admission.confirmHint')}
          </p>
          <input
            ref={passwordRef}
            type="password"
            autoComplete="new-password"
            autoCorrect="off"
            autoCapitalize="off"
            spellCheck={false}
            aria-label={t('skills.lifecycle.admission.passwordLabel')}
            placeholder={t('skills.lifecycle.admission.passwordLabel')}
            className="focus-owner-input h-10 w-full rounded-xl px-3 text-sm text-ide-text"
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !submitting) void decide(true)
              if (event.key === 'Escape') { clearPassword(); setConfirming(false) }
            }}
          />
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={submitting}
              onClick={() => void decide(true)}
              className="min-h-9 rounded-xl bg-[color:var(--status-warning-surface)] px-3 text-xs font-bold text-[color:var(--status-warning-text)] transition-opacity hover:opacity-85 disabled:opacity-50"
            >
              {submitting ? t('skills.lifecycle.admission.submitting') : t('skills.lifecycle.admission.trustConfirm')}
            </button>
            <button
              type="button"
              disabled={submitting}
              onClick={() => { clearPassword(); setConfirming(false); setSubmitError(null) }}
              className="min-h-9 rounded-xl px-3 text-xs font-semibold text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:opacity-50"
            >
              {t('skills.lifecycle.admission.cancel')}
            </button>
          </div>
          {submitError && <p role="alert" className="text-xs text-[color:var(--status-danger-text)]">{submitError}</p>}
        </div>
      )}

      {/* A bundled (distribution) Skill is trusted by definition and the server
          rejects any admission decision on it with 409 `skill_not_reviewable`.
          Retiring one is a trash operation, so no revoke action is offered here. */}
      {detail.state === 'trusted' && detail.bundled === true && (
        <p className="text-xs leading-relaxed text-ide-muted">
          {t('skills.lifecycle.admission.bundledNote')}
        </p>
      )}

      {/* An explicitly bound Skill is trusted by the owner's own binding, which
          the server also refuses to decide here. Unbinding or trashing is the
          way to stop using it. */}
      {detail.state === 'trusted' && detail.bundled !== true && detail.bound === true && (
        <p className="text-xs leading-relaxed text-ide-muted">
          {t('skills.lifecycle.admission.boundNote')}
        </p>
      )}

      {detail.state === 'trusted' && detail.bundled !== true && detail.bound !== true && (
        <button
          type="button"
          disabled={submitting}
          onClick={() => void decide(false)}
          className="min-h-9 rounded-xl px-3 text-xs font-semibold text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:opacity-50"
        >
          {t('skills.lifecycle.admission.revokeAction')}
        </button>
      )}
    </section>
  )
}

import { AlertTriangle, Loader2, ShieldCheck, ShieldOff } from 'lucide-react'
import { memo, useCallback, useEffect, useMemo, useState } from 'react'

import apiClient from '../../api/client'
import type {
  GovernanceDecisionRecord,
  GovernanceSessionAssignmentResponse,
  GovernanceSessionAssignmentUpsertRequest,
} from '../../api/governance.contract'
import type { Session } from '../../api/conversationCorpus.contract'
import useTranslation from '../../locales'
import { Badge, Button, Modal, ModalBody, ModalFooter } from '../ui'
import { resolveGovernanceDecisionReason } from './sessionGovernanceDecisionReason'

interface GovernanceAIInstanceOption {
  ai_instance_id?: string
  name?: string
  profile_image_url?: string | null
  [key: string]: unknown
}

export interface SessionGovernanceModalProps {
  open: boolean
  onClose: () => void
  session: Session | null
  aiInstances: GovernanceAIInstanceOption[]
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function formatDateTime(value: string | undefined, locale: string): string | null {
  if (!value) return null
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return null
  return new Intl.DateTimeFormat(locale === 'en' ? 'en-US' : 'ko-KR', {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  }).format(parsed)
}

function decisionTone(decision: GovernanceDecisionRecord): 'green' | 'gray' | 'red' {
  if (decision.status === 'applied') return 'green'
  if (decision.status === 'failed') return 'red'
  return 'gray'
}

function SessionGovernanceModal({
  open,
  onClose,
  session,
  aiInstances,
}: SessionGovernanceModalProps) {
  const { t, locale } = useTranslation()
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [response, setResponse] = useState<GovernanceSessionAssignmentResponse | null>(null)
  const [enabled, setEnabled] = useState(false)
  const [supervisorAiId, setSupervisorAiId] = useState('')

  const sessionId = normalizeText(session?.session_id)
  const targetAiId = normalizeText(response?.target_ai_instance_id || session?.ai_instance_id)
  const targetAI = useMemo(
    () => aiInstances.find((item) => normalizeText(item.ai_instance_id) === targetAiId) || null,
    [aiInstances, targetAiId]
  )
  const selectableSupervisorAIs = useMemo(
    () => aiInstances.filter((item) => {
      const aiId = normalizeText(item.ai_instance_id)
      return aiId.length > 0 && aiId !== targetAiId
    }),
    [aiInstances, targetAiId]
  )

  const loadAssignment = useCallback(async () => {
    if (!sessionId) return
    setLoading(true)
    setError(null)
    try {
      const next = await apiClient.getSessionGovernance(sessionId)
      setResponse(next)
      const assignmentEnabled = Boolean(next.assignment?.enabled)
      const actorConfig = next.assignment?.actor_config || {}
      const ids = Array.isArray((actorConfig as Record<string, unknown>).ai_instance_ids)
        ? ((actorConfig as Record<string, unknown>).ai_instance_ids as string[])
        : []
      setEnabled(assignmentEnabled)
      setSupervisorAiId(typeof ids[0] === 'string' ? ids[0] : '')
    } catch (err) {
      console.error('Failed to load session governance:', err)
      setError(t('chatGovernance.feedback.loadFailed'))
      setResponse(null)
      setEnabled(false)
      setSupervisorAiId('')
    } finally {
      setLoading(false)
    }
  }, [sessionId, t])

  useEffect(() => {
    if (!open || !sessionId) {
      if (!open) {
        setResponse(null)
        setError(null)
        setEnabled(false)
        setSupervisorAiId('')
      }
      return
    }
    void loadAssignment()
  }, [loadAssignment, open, sessionId])

  const handleSave = useCallback(async () => {
    if (!sessionId) return
    if (enabled && !supervisorAiId) {
      setError(t('chatGovernance.feedback.supervisorRequired'))
      return
    }
    setSaving(true)
    setError(null)
    try {
      const payload: GovernanceSessionAssignmentUpsertRequest = {
        enabled,
        supervisor_ai_instance_id: enabled ? supervisorAiId : supervisorAiId || null,
      }
      const next = await apiClient.upsertSessionGovernance(sessionId, payload)
      setResponse(next)
      const actorConfig = next.assignment?.actor_config || {}
      const ids = Array.isArray((actorConfig as Record<string, unknown>).ai_instance_ids)
        ? ((actorConfig as Record<string, unknown>).ai_instance_ids as string[])
        : []
      setEnabled(Boolean(next.assignment?.enabled))
      setSupervisorAiId(typeof ids[0] === 'string' ? ids[0] : '')
    } catch (err) {
      console.error('Failed to save session governance:', err)
      setError(t('chatGovernance.feedback.saveFailed'))
    } finally {
      setSaving(false)
    }
  }, [enabled, sessionId, supervisorAiId, t])

  const handleDisable = useCallback(async () => {
    if (!sessionId) return
    setSaving(true)
    setError(null)
    try {
      const next = await apiClient.disableSessionGovernance(sessionId)
      setResponse(next)
      setEnabled(false)
    } catch (err) {
      console.error('Failed to disable session governance:', err)
      setError(t('chatGovernance.feedback.disableFailed'))
    } finally {
      setSaving(false)
    }
  }, [sessionId, t])

  const recentDecisions = response?.recent_decisions || []
  const runtimeStatus = response?.runtime_status
  const statusBadgeLabel = enabled ? t('chatGovernance.status.enabled') : t('chatGovernance.status.disabled')

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={t('chatGovernance.title')}
      size="lg"
      mobileLayout="sheet"
      blur
    >
      <ModalBody className="space-y-5">
        {!sessionId ? (
          <div className="rounded-2xl border border-ide-border/60 px-4 py-4 text-sm text-ide-muted">
            {t('chatGovernance.empty.noSession')}
          </div>
        ) : (
          <>
            <section className="rounded-[24px] border border-ide-border/60 px-4 py-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0 space-y-1">
                  <div className="flex items-center gap-2">
                    <span className="inline-flex h-10 w-10 items-center justify-center rounded-2xl text-ide-accent">
                      {enabled ? <ShieldCheck size={20} /> : <ShieldOff size={20} />}
                    </span>
                    <div>
                      <p className="text-sm font-semibold text-ide-text">{session?.name || t('chatGovernance.summary.untitledSession')}</p>
                      <p className="text-xs text-ide-muted">{targetAI?.name || t('chatGovernance.summary.targetFallback')}</p>
                    </div>
                  </div>
                  <p className="text-sm text-ide-muted">{t('chatGovernance.summary.description')}</p>
                </div>
                <Badge color={enabled ? 'green' : 'gray'}>{statusBadgeLabel}</Badge>
              </div>
              {runtimeStatus ? (
                <div className="mt-4 grid gap-2 sm:grid-cols-2">
                  <div className="rounded-2xl border border-ide-border/50 px-3 py-3 text-sm">
                    <div className="font-medium text-ide-text">{t('chatGovernance.runtime.title')}</div>
                    <div className="mt-2 flex flex-wrap gap-2 text-xs text-ide-muted">
                      <Badge color={runtimeStatus.evaluator_enabled ? 'green' : 'gray'}>{t('chatGovernance.runtime.evaluator')}</Badge>
                      <Badge color={runtimeStatus.audit_enabled ? 'green' : 'gray'}>{t('chatGovernance.runtime.audit')}</Badge>
                      <Badge color={runtimeStatus.synthetic_turn_enabled ? 'green' : 'gray'}>{t('chatGovernance.runtime.syntheticTurn')}</Badge>
                    </div>
                  </div>
                  <div className="rounded-2xl border border-ide-border/50 px-3 py-3 text-sm text-ide-muted">
                    {t('chatGovernance.runtime.note')}
                  </div>
                </div>
              ) : null}
            </section>

            <section className="rounded-[24px] border border-ide-border/60 px-4 py-4">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <h3 className="text-sm font-semibold text-ide-text">{t('chatGovernance.form.title')}</h3>
                  <p className="mt-1 text-sm text-ide-muted">{t('chatGovernance.form.subtitle')}</p>
                </div>
                <label className="inline-flex items-center gap-2 rounded-full border border-ide-border/60 px-3 py-2 text-sm text-ide-text">
                  <input
                    type="checkbox"
                    checked={enabled}
                    onChange={(event) => setEnabled(event.target.checked)}
                    className="h-4 w-4 rounded border-ide-border text-ide-accent focus:ring-ide-accent"
                  />
                  <span>{t('chatGovernance.form.enableLabel')}</span>
                </label>
              </div>

              <div className="mt-4 space-y-2">
                <label htmlFor="session-governance-supervisor" className="text-sm font-medium text-ide-text">
                  {t('chatGovernance.form.supervisorLabel')}
                </label>
                <select
                  id="session-governance-supervisor"
                  value={supervisorAiId}
                  onChange={(event) => setSupervisorAiId(event.target.value)}
                  disabled={!enabled || saving || loading}
                  className="h-11 w-full rounded-xl border border-ide-border/70 bg-ide-bg px-3 text-sm text-ide-text focus:outline-none disabled:cursor-not-allowed disabled:opacity-70"
                >
                  <option value="">{t('chatGovernance.form.supervisorPlaceholder')}</option>
                  {selectableSupervisorAIs.map((item) => (
                    <option key={item.ai_instance_id} value={normalizeText(item.ai_instance_id)}>
                      {item.name || item.ai_instance_id}
                    </option>
                  ))}
                </select>
                <p className="text-xs text-ide-muted">{t('chatGovernance.form.helper')}</p>
              </div>

              {error ? (
                <div className="mt-4 flex items-start gap-2 rounded-2xl border border-status-warning/30 bg-status-warning/10 px-3 py-3 text-sm text-status-warning">
                  <AlertTriangle size={16} className="mt-0.5 shrink-0" />
                  <span>{error}</span>
                </div>
              ) : null}
            </section>

            <section className="rounded-[24px] border border-ide-border/60 px-4 py-4">
              <div className="flex items-center justify-between gap-3">
                <div>
                  <h3 className="text-sm font-semibold text-ide-text">{t('chatGovernance.decisions.title')}</h3>
                  <p className="mt-1 text-sm text-ide-muted">{t('chatGovernance.decisions.subtitle')}</p>
                </div>
                {loading ? <Loader2 size={16} className="animate-spin text-ide-muted" /> : null}
              </div>
              <div className="mt-4 space-y-3">
                {recentDecisions.length === 0 ? (
                  <div className="rounded-2xl border border-dashed border-ide-border/60 px-4 py-6 text-sm text-ide-muted">
                    {t('chatGovernance.decisions.empty')}
                  </div>
                ) : recentDecisions.map((decision) => (
                  <article key={decision.decision_id} className="rounded-2xl border border-ide-border/60 px-4 py-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <Badge color={decisionTone(decision)}>{decision.status}</Badge>
                        <span className="text-sm font-medium text-ide-text">{decision.action}</span>
                      </div>
                      <span className="text-xs text-ide-muted">{formatDateTime(decision.created_at, locale) || '—'}</span>
                    </div>
                    <div className="mt-2 text-sm text-ide-muted">
                      {resolveGovernanceDecisionReason(decision, t('chatGovernance.decisions.noReason'))}
                    </div>
                  </article>
                ))}
              </div>
            </section>
          </>
        )}
      </ModalBody>
      <ModalFooter align="between">
        <div className="text-xs text-ide-muted">
          {sessionId ? t('chatGovernance.footer.sessionScoped') : ''}
        </div>
        <div className="flex flex-wrap items-center justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>{t('chatGovernance.actions.close')}</Button>
          {response?.assignment?.enabled ? (
            <Button variant="danger" onClick={() => void handleDisable()} loading={saving}>
              {t('chatGovernance.actions.disable')}
            </Button>
          ) : null}
          <Button variant="primary" onClick={() => void handleSave()} loading={saving || loading}>
            {t('chatGovernance.actions.save')}
          </Button>
        </div>
      </ModalFooter>
    </Modal>
  )
}

export default memo(SessionGovernanceModal)

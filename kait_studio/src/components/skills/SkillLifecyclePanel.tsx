import { useCallback, useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import { ArchiveRestore, Loader2, RefreshCw, Trash2 } from 'lucide-react'

import { apiClient } from '../../api/client'
import { createSkillLifecycleApi } from '../../api/skillLifecycleApi'
import type { SkillTrashRecord, SkillUseRecord } from '../../api/skillLifecycle.contract'
import { useTranslation } from '../../locales'

const lifecycleApi = createSkillLifecycleApi(apiClient.client)

const USE_LIMIT = 10
const TRASH_LIMIT = 20

function shortRevision(revision: string): string {
  return revision.length > 16 ? `${revision.slice(0, 12)}…` : revision
}

function formatInstant(value: string | null | undefined): string {
  if (!value) return '—'
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString()
}

const VERDICT_TONE: Record<string, string> = {
  keep: 'text-[color:var(--status-success-text)]',
  reject: 'text-[color:var(--status-danger-text)]',
  pending: 'text-[color:var(--status-warning-text)]',
}

/** Static key lookup: a template literal over a free-form string is not a TranslationKey. */
function verdictLabelKey(verdict: string): 'skills.lifecycle.uses.verdict.keep' | 'skills.lifecycle.uses.verdict.reject' | 'skills.lifecycle.uses.verdict.pending' {
  if (verdict === 'keep') return 'skills.lifecycle.uses.verdict.keep'
  if (verdict === 'reject') return 'skills.lifecycle.uses.verdict.reject'
  return 'skills.lifecycle.uses.verdict.pending'
}

/**
 * Post-hoc evaluation of recorded Skill uses, plus the 30-day trash.
 *
 * Only uses already recorded by the execution path appear here; this panel
 * cannot create a use to evaluate. Rejecting a use trashes that exact revision
 * immediately — the use record, its evidence, and project files are preserved.
 */
export default function SkillLifecyclePanel({
  name,
  onRevisionTrashed,
  onRevisionRestored,
}: {
  /** When set, the uses list is scoped to this Skill. */
  name?: string | null
  onRevisionTrashed?: (revision: string) => void
  onRevisionRestored?: (revision: string) => void
}) {
  const { t } = useTranslation()
  const [uses, setUses] = useState<SkillUseRecord[]>([])
  const [usesLoading, setUsesLoading] = useState(true)
  const [usesFailed, setUsesFailed] = useState(false)
  const [trash, setTrash] = useState<SkillTrashRecord[]>([])
  const [trashLoading, setTrashLoading] = useState(true)
  const [trashFailed, setTrashFailed] = useState(false)
  const [pendingUseId, setPendingUseId] = useState<string | null>(null)
  const [pendingRevision, setPendingRevision] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [reviewingUseId, setReviewingUseId] = useState<string | null>(null)
  const [evidence, setEvidence] = useState({ before: '', after: '', reference: '', note: '' })
  const [reloadToken, setReloadToken] = useState(0)

  const scopeName = typeof name === 'string' && name.trim() ? name.trim() : null

  useEffect(() => {
    const controller = new AbortController()
    setUsesLoading(true)
    setUsesFailed(false)
    lifecycleApi.listUses({ name: scopeName, limit: USE_LIMIT, signal: controller.signal })
      .then((value) => { if (!controller.signal.aborted) setUses(value.items) })
      .catch(() => { if (!controller.signal.aborted) setUsesFailed(true) })
      .finally(() => { if (!controller.signal.aborted) setUsesLoading(false) })
    return () => controller.abort()
  }, [scopeName, reloadToken])

  useEffect(() => {
    const controller = new AbortController()
    setTrashLoading(true)
    setTrashFailed(false)
    lifecycleApi.listTrash({ limit: TRASH_LIMIT, signal: controller.signal })
      .then((value) => { if (!controller.signal.aborted) setTrash(value.items) })
      .catch(() => { if (!controller.signal.aborted) setTrashFailed(true) })
      .finally(() => { if (!controller.signal.aborted) setTrashLoading(false) })
    return () => controller.abort()
  }, [reloadToken])

  const reload = useCallback(() => setReloadToken((value) => value + 1), [])

  const resetEvidence = useCallback(() => {
    setEvidence({ before: '', after: '', reference: '', note: '' })
  }, [])

  const submitReview = useCallback(async (useId: string, verdict: 'keep' | 'reject') => {
    setPendingUseId(useId)
    setActionError(null)
    try {
      const result = await lifecycleApi.reviewUse(useId, {
        verdict,
        before: evidence.before.trim() || null,
        after: evidence.after.trim() || null,
        reference: evidence.reference.trim() || null,
        note: evidence.note.trim() || null,
      })
      setUses((current) => current.map((item) => (item.use_id === useId ? result.use : item)))
      if (result.trash) {
        setTrash((current) => [result.trash as SkillTrashRecord, ...current.filter((row) => row.revision !== result.trash!.revision)])
        onRevisionTrashed?.(result.trash.revision)
      }
      setReviewingUseId(null)
      resetEvidence()
    } catch {
      setActionError(t('skills.lifecycle.uses.reviewFailed'))
    } finally {
      setPendingUseId(null)
    }
  }, [evidence, onRevisionTrashed, resetEvidence, t])

  const restoreRevision = useCallback(async (revision: string) => {
    setPendingRevision(revision)
    setActionError(null)
    try {
      const restored = await lifecycleApi.restoreRevision(revision)
      setTrash((current) => current.map((row) => (row.revision === revision ? restored : row)))
      onRevisionRestored?.(revision)
    } catch {
      setActionError(t('skills.lifecycle.trash.restoreFailed'))
    } finally {
      setPendingRevision(null)
    }
  }, [onRevisionRestored, t])

  const restorableCount = useMemo(() => trash.filter((row) => row.restorable).length, [trash])

  return (
    <div className="h-full space-y-6 overflow-y-auto p-5 custom-scrollbar">
      <div className="flex items-center justify-between gap-2">
        <p className="text-xs leading-relaxed text-ide-muted">{t('skills.lifecycle.intro')}</p>
        <button
          type="button"
          onClick={reload}
          disabled={usesLoading || trashLoading}
          aria-label={t('skills.lifecycle.refresh')}
          className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg px-2.5 text-xs font-semibold text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:opacity-50"
        >
          {usesLoading || trashLoading ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
          {t('skills.lifecycle.refresh')}
        </button>
      </div>

      {actionError && (
        <p role="alert" className="rounded-xl bg-[color:var(--status-danger-surface)] px-3 py-2 text-xs text-[color:var(--status-danger-text)]">
          {actionError}
        </p>
      )}

      <section>
        <h4 className="mb-2 text-[10px] font-bold uppercase tracking-[0.18em] text-ide-muted">
          {t('skills.lifecycle.uses.title')}
        </h4>
        {usesLoading ? (
          <p role="status" className="text-xs text-ide-muted">{t('skills.lifecycle.uses.loading')}</p>
        ) : usesFailed ? (
          <p role="alert" className="text-xs text-[color:var(--status-danger-text)]">{t('skills.lifecycle.uses.loadFailed')}</p>
        ) : uses.length === 0 ? (
          <p className="rounded-xl bg-ide-panel/70 px-3 py-3 text-xs leading-relaxed text-ide-muted">
            {t('skills.lifecycle.uses.empty')}
          </p>
        ) : (
          <ul className="space-y-2">
            {uses.map((use) => {
              const pending = pendingUseId === use.use_id
              const isReviewing = reviewingUseId === use.use_id
              const decided = use.verdict === 'keep' || use.verdict === 'reject'
              return (
                <li key={use.use_id} className="rounded-xl bg-ide-panel/70 p-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="truncate text-sm font-semibold text-ide-text">{use.name}</span>
                    <span className={clsx('text-[11px] font-bold uppercase tracking-[0.12em]', VERDICT_TONE[use.verdict] ?? 'text-ide-muted')}>
                      {t(verdictLabelKey(decided ? use.verdict : 'pending'))}
                    </span>
                    <span className="ml-auto font-mono text-[10px] text-ide-muted" title={use.revision}>
                      {shortRevision(use.revision)}
                    </span>
                  </div>
                  <div className="mt-1 text-[11px] text-ide-muted">{formatInstant(use.used_at)}</div>

                  {!decided && (
                    <div className="mt-2 space-y-2">
                      {isReviewing && (
                        <div className="grid gap-1.5">
                          {(['before', 'after', 'reference', 'note'] as const).map((field) => (
                            <input
                              key={field}
                              value={evidence[field]}
                              onChange={(event) => setEvidence((current) => ({ ...current, [field]: event.target.value }))}
                              placeholder={t(`skills.lifecycle.uses.evidence.${field}`)}
                              aria-label={t(`skills.lifecycle.uses.evidence.${field}`)}
                              className="focus-owner-input h-9 w-full rounded-lg px-2.5 text-xs text-ide-text"
                            />
                          ))}
                          <p className="text-[10px] leading-relaxed text-ide-muted">{t('skills.lifecycle.uses.evidenceHint')}</p>
                        </div>
                      )}
                      <div className="flex flex-wrap items-center gap-1.5">
                        <button
                          type="button"
                          disabled={pending}
                          onClick={() => (isReviewing ? void submitReview(use.use_id, 'keep') : setReviewingUseId(use.use_id))}
                          className="min-h-8 rounded-lg px-2.5 text-[11px] font-bold text-[color:var(--status-success-text)] transition-colors hover:bg-ide-hover disabled:opacity-50"
                        >
                          {t('skills.lifecycle.uses.keep')}
                        </button>
                        <button
                          type="button"
                          disabled={pending}
                          onClick={() => void submitReview(use.use_id, 'reject')}
                          className="min-h-8 rounded-lg px-2.5 text-[11px] font-bold text-[color:var(--status-danger-text)] transition-colors hover:bg-ide-hover disabled:opacity-50"
                        >
                          {pending ? t('skills.lifecycle.uses.submitting') : t('skills.lifecycle.uses.reject')}
                        </button>
                        {isReviewing && (
                          <button
                            type="button"
                            disabled={pending}
                            onClick={() => { setReviewingUseId(null); resetEvidence() }}
                            className="min-h-8 rounded-lg px-2.5 text-[11px] font-semibold text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:opacity-50"
                          >
                            {t('skills.lifecycle.uses.cancel')}
                          </button>
                        )}
                      </div>
                      <p className="text-[10px] leading-relaxed text-ide-muted">{t('skills.lifecycle.uses.rejectHint')}</p>
                    </div>
                  )}
                </li>
              )
            })}
          </ul>
        )}
      </section>

      <section>
        <div className="mb-2 flex items-center justify-between gap-2">
          <h4 className="text-[10px] font-bold uppercase tracking-[0.18em] text-ide-muted">
            {t('skills.lifecycle.trash.title')}
          </h4>
          <span className="text-[10px] tabular-nums text-ide-muted">
            {t('skills.lifecycle.trash.restorableCount', { count: restorableCount })}
          </span>
        </div>
        {trashLoading ? (
          <p role="status" className="text-xs text-ide-muted">{t('skills.lifecycle.trash.loading')}</p>
        ) : trashFailed ? (
          <p role="alert" className="text-xs text-[color:var(--status-danger-text)]">{t('skills.lifecycle.trash.loadFailed')}</p>
        ) : trash.length === 0 ? (
          <p className="rounded-xl bg-ide-panel/70 px-3 py-3 text-xs leading-relaxed text-ide-muted">
            {t('skills.lifecycle.trash.empty')}
          </p>
        ) : (
          <ul className="space-y-2">
            {trash.map((row) => {
              const pending = pendingRevision === row.revision
              return (
                <li key={row.revision} className="rounded-xl bg-ide-panel/70 p-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <Trash2 size={13} className="shrink-0 text-ide-muted" />
                    <span className="truncate text-sm font-semibold text-ide-text">{row.name}</span>
                    <span className="ml-auto font-mono text-[10px] text-ide-muted" title={row.revision}>
                      {shortRevision(row.revision)}
                    </span>
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-ide-muted">
                    <span>{t('skills.lifecycle.trash.expiresAt', { at: formatInstant(row.expires_at) })}</span>
                    {!row.restorable && <span className="text-[color:var(--status-warning-text)]">{t('skills.lifecycle.trash.notRestorable')}</span>}
                  </div>
                  {row.restorable && (
                    <button
                      type="button"
                      disabled={pending}
                      onClick={() => void restoreRevision(row.revision)}
                      className="mt-2 inline-flex min-h-8 items-center gap-1.5 rounded-lg px-2.5 text-[11px] font-bold text-ide-text transition-colors hover:bg-ide-hover disabled:opacity-50"
                    >
                      {pending ? <Loader2 size={12} className="animate-spin" /> : <ArchiveRestore size={12} />}
                      {pending ? t('skills.lifecycle.trash.restoring') : t('skills.lifecycle.trash.restore')}
                    </button>
                  )}
                </li>
              )
            })}
          </ul>
        )}
      </section>
    </div>
  )
}

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Loader2, RefreshCw } from 'lucide-react'

import apiClient from '../../api/client'
import {
  AUXILIARY_SESSION_TITLE_TASK_ID as TITLE,
  AUXILIARY_TASK_INPUT_MAX_CHARS,
  buildAuxiliaryModelRows,
  cloneAuxiliarySettings,
  readAuxiliaryErrorCode,
  readAuxiliaryTaskSetting,
  resolveAuxiliaryTaskModel,
  sameAuxiliarySettings,
  type AuxiliaryIntelligenceSettings,
  type AuxiliaryIntelligenceSettingsResponse,
  type AuxiliaryTaskSetting,
} from '../../api/auxiliaryIntelligence.contract'
import { useTranslation } from '../../locales'
import useStore from '../../stores/useStore'
import AuxiliaryModelPicker from './executor/AuxiliaryModelPicker'
import { SettingsSwitch } from './shared/SettingsSwitch'

const modelRow = 'grid min-w-0 items-center gap-2 py-3 md:min-h-[69px] md:grid-cols-[minmax(0,1fr)_minmax(0,45%)] md:gap-5'
const help = 'mt-1 text-[12px] leading-5 text-ide-muted'

/** A mount belongs to one account. No model list or draft is cached across tabs. */
export default function AuxiliarySettingsSection({ mobile = false }: { mobile?: boolean }) {
  const { t, locale } = useTranslation()
  const openUserSettings = useStore((state) => state.openUserSettings)
  const [response, setResponse] = useState<AuxiliaryIntelligenceSettingsResponse | null>(null)
  const [draft, setDraft] = useState<AuxiliaryIntelligenceSettings | null>(null)
  const [busy, setBusy] = useState<'load' | 'refresh' | 'save' | null>('load')
  const [feedback, setFeedback] = useState<'loadFailed' | 'errorGeneric' | 'errorModelRequired' | 'errorModelUnknown' | 'saved' | null>(null)
  const request = useRef(0)
  const rows = useMemo(() => buildAuxiliaryModelRows(response?.models ?? []), [response])
  const initial = response?.settings
  const dirty = Boolean(draft && initial && !sameAuxiliarySettings(draft, initial))
  const locked = busy !== null

  // Refresh cannot race a save or discard local edits. Translation changes do not refetch.
  const load = useCallback(async (refresh = false, preserveDraft = false) => {
    const id = ++request.current
    setBusy(refresh ? 'refresh' : 'load')
    setFeedback(null)
    try {
      const next = await apiClient.getAuxiliaryIntelligence()
      if (id !== request.current) return
      setResponse(next)
      if (!preserveDraft) setDraft(cloneAuxiliarySettings(next.settings))
    } catch {
      if (id === request.current) setFeedback('loadFailed')
    } finally {
      if (id === request.current) setBusy(null)
    }
  }, [])

  useEffect(() => {
    void load()
    return () => { request.current += 1 }
  }, [load])

  const supportsTitle = response?.tasks.some(({ id }) => id === TITLE) === true
  const title = readAuxiliaryTaskSetting(draft, TITLE)
  const effective = resolveAuxiliaryTaskModel(draft, TITLE)
  const noModels = rows.length === 0
  const missing = (id: string | null | undefined) => Boolean(id && !rows.some(row => row.option.id === id))
  const needsModel = supportsTitle && title.enabled && !effective
  const unavailable = supportsTitle && title.enabled && missing(effective)
  // An old disconnected selection may be kept or cleared, but not newly pinned or enabled.
  const invalidSelection = (missing(draft?.default_model) && draft?.default_model !== initial?.default_model)
    || (supportsTitle && missing(title.model) && title.model !== initial?.tasks[TITLE]?.model)
    || (unavailable && effective !== resolveAuxiliaryTaskModel(initial, TITLE))
  const canSave = dirty && !locked && !needsModel && !invalidSelection

  function edit(next: AuxiliaryIntelligenceSettings) {
    if (locked) return
    setFeedback(null)
    setDraft(next)
  }

  function editTitle(change: Partial<AuxiliaryTaskSetting>) {
    if (!draft || !supportsTitle) return
    edit({ ...draft, tasks: { ...draft.tasks, [TITLE]: { ...title, ...change } } })
  }

  async function save() {
    if (!draft || !canSave) return
    const id = ++request.current
    setBusy('save')
    setFeedback(null)
    try {
      const next = await apiClient.updateAuxiliaryIntelligence(draft)
      if (id !== request.current) return
      setResponse(next)
      setDraft(cloneAuxiliarySettings(next.settings))
      setFeedback('saved')
    } catch (error) {
      if (id !== request.current) return
      const code = readAuxiliaryErrorCode(error)
      setFeedback(code === 'auxiliary_model_required' ? 'errorModelRequired'
        : code === 'auxiliary_model_unknown' ? 'errorModelUnknown' : 'errorGeneric')
    } finally {
      if (id === request.current) setBusy(null)
    }
  }

  if (!draft) {
    return busy ? <p role="status" className="py-5 text-sm text-ide-muted">{t('common.loading')}</p> : (
      <div className="space-y-3 py-4">
        <p role="alert" className="text-sm text-ide-error">{t('settings.auxiliary.loadFailed')}</p>
        <button type="button" className="btn-secondary" onClick={() => void load()}>{t('settings.auxiliary.retry')}</button>
      </div>
    )
  }

  const validation = needsModel ? 'errorModelRequired' : unavailable || invalidSelection ? 'errorModelUnknown' : null
  const notice = validation ?? feedback
  const refresh = (
    <button type="button" className={mobile ? 'btn-icon' : 'btn-secondary'}
      aria-label={t('settings.auxiliary.refresh')} title={t('settings.auxiliary.refresh')}
      disabled={locked} onClick={() => void load(true, dirty)}>
      {busy === 'refresh' ? <Loader2 size={15} className="animate-spin" /> : <RefreshCw size={15} />}
      {!mobile && t('settings.auxiliary.refresh')}
    </button>
  )

  return (
    <div className="mx-auto flex min-h-full w-full max-w-[980px] flex-col">
      {!mobile && (
        <div className="flex items-center justify-between gap-5 pb-3 pt-2">
          <div>
            <h3 className="text-[14px] font-medium text-ide-text">{t('settings.auxiliary.title')}</h3>
            <p className={help}>{t('settings.auxiliary.description')}</p>
          </div>
          {refresh}
        </div>
      )}
      {noModels && (
        <div className="space-y-2 py-3">
          <p className="text-sm font-medium text-ide-text">{t('settings.auxiliary.emptyTitle')}</p>
          <p className={help}>{t('settings.auxiliary.emptyBody')}</p>
          <button type="button" className="btn-secondary" onClick={() => openUserSettings({ initialTab: 'providers' })}>
            {t('settings.auxiliary.emptyAction')}
          </button>
        </div>
      )}
      <div className="divide-y divide-[var(--settings-hairline)]">
        <div className={modelRow}>
          <div className="min-w-0">
            <div className="flex items-center justify-between gap-3">
              <span className="text-[13px] font-medium text-ide-text">{t('settings.auxiliary.defaultModelLabel')}</span>
              {mobile && refresh}
            </div>
            <p className={help}>{t('settings.auxiliary.defaultModelHelp')}</p>
          </div>
          <AuxiliaryModelPicker rows={rows} value={draft.default_model}
            onChange={default_model => edit({ ...draft, default_model })}
            ariaLabel={t('settings.auxiliary.defaultModelLabel')} emptyLabel={t('settings.auxiliary.defaultModelNone')}
            allowInherit={draft.default_model !== null} disabled={locked || (noModels && !draft.default_model)} />
        </div>
        {supportsTitle && (
          <div className="flex min-h-[69px] items-center justify-between gap-5 py-3">
            <div className="min-w-0">
              <div className="text-[13px] font-medium text-ide-text">{t('settings.auxiliary.taskTitle')}</div>
              <p className={help}>{t('settings.auxiliary.taskHelp')} {t('settings.auxiliary.scopeNote', {
                count: AUXILIARY_TASK_INPUT_MAX_CHARS.toLocaleString(locale),
              })}</p>
            </div>
            <SettingsSwitch ariaLabel={t('settings.auxiliary.taskTitle')} checked={title.enabled}
              onChange={enabled => editTitle({ enabled })} disabled={locked || (noModels && !title.enabled)} />
          </div>
        )}
        {supportsTitle && (title.enabled || title.model !== null) && (
          <div className={modelRow}>
            <span className="text-[13px] font-medium text-ide-text">{t('settings.auxiliary.taskModelLabel')}</span>
            <AuxiliaryModelPicker rows={rows} value={title.model} onChange={model => editTitle({ model })}
              ariaLabel={t('settings.auxiliary.taskModelLabel')} emptyLabel={t('settings.auxiliary.inheritDefault')}
              allowInherit disabled={locked || (noModels && !title.model)} />
          </div>
        )}
      </div>
      {supportsTitle && <p className="pb-5 pt-1 text-[12px] leading-5 text-ide-muted">{t('settings.auxiliary.applyNote')}</p>}
      <div className="sticky bottom-0 z-10 mt-auto flex items-center justify-between gap-4 pb-[calc(env(safe-area-inset-bottom)+0.75rem)] pt-3">
        <div aria-live="polite" className="min-w-0 text-[12px] leading-5">
          {notice && (notice === 'saved'
            ? <p role="status" className="text-ide-muted">{t('settings.auxiliary.saved')}</p>
            : <p role="alert" className="text-ide-error">{t(`settings.auxiliary.${notice}`)}</p>)}
        </div>
        <button type="button" className="btn-primary justify-center sm:min-w-[140px]" onClick={() => void save()} disabled={!canSave}>
          {busy === 'save' && <Loader2 size={15} className="animate-spin" />}
          {t(busy === 'save' ? 'settings.auxiliary.saving' : 'settings.auxiliary.save')}
        </button>
      </div>
    </div>
  )
}

import { useCallback, useEffect, useMemo, useState } from 'react'
import { Bookmark, Check, Loader2, Pencil, Plus, Save, Trash2 } from 'lucide-react'

import apiClient from '../../api/client'
import { useTranslation, type TranslationKey } from '../../locales'
import type { ProcessorUnit } from '../../api/aiCore.contract'
import type {
  ProcessorConfigPreset,
  ProcessorConfigPresetCollection,
} from '../../api/processorConfigPresets.contract'

interface ProcessorConfigPresetsPanelProps {
  processorId: string
  config: Record<string, unknown>
  onActivated: (processor: ProcessorUnit) => void
}

const EMPTY_COLLECTION: ProcessorConfigPresetCollection = {
  presets: [],
  active_preset_id: null,
}

type PresetError = { message: string } | { key: TranslationKey }

function readApiError(error: unknown, fallback: TranslationKey): PresetError {
  const candidate = error as {
    response?: { data?: { detail?: string } }
    message?: string
  }
  const message = candidate.response?.data?.detail || candidate.message
  return message ? { message } : { key: fallback }
}

function ProcessorConfigPresetsPanel({
  processorId,
  config,
  onActivated,
}: ProcessorConfigPresetsPanelProps) {
  const { t } = useTranslation()
  const [collection, setCollection] = useState<ProcessorConfigPresetCollection>(EMPTY_COLLECTION)
  const [newName, setNewName] = useState('')
  const [loading, setLoading] = useState(true)
  const [busyKey, setBusyKey] = useState<string | null>(null)
  const [error, setError] = useState<PresetError | null>(null)

  const presets = collection.presets || []
  const activePreset = useMemo(
    () => presets.find((preset) => preset.preset_id === collection.active_preset_id) || null,
    [collection.active_preset_id, presets],
  )

  const loadPresets = useCallback(async (cancelled?: () => boolean) => {
    setLoading(true)
    setError(null)
    try {
      const next = await apiClient.listProcessorConfigPresets(processorId)
      if (!cancelled?.()) {
        setCollection(next)
      }
    } catch (loadError) {
      if (!cancelled?.()) {
        setError(readApiError(loadError, 'processorEditor.presets.errors.load'))
      }
    } finally {
      if (!cancelled?.()) {
        setLoading(false)
      }
    }
  }, [processorId])

  useEffect(() => {
    let cancelled = false
    void loadPresets(() => cancelled)
    return () => {
      cancelled = true
    }
  }, [loadPresets])

  const handleCreate = async () => {
    const name = newName.trim()
    if (!name || busyKey) return
    setBusyKey('create')
    setError(null)
    try {
      const next = await apiClient.createProcessorConfigPreset(processorId, name, config)
      setCollection(next)
      setNewName('')
    } catch (mutationError) {
      setError(readApiError(mutationError, 'processorEditor.presets.errors.create'))
    } finally {
      setBusyKey(null)
    }
  }

  const handleActivate = async (preset: ProcessorConfigPreset) => {
    if (busyKey) return
    setBusyKey(`activate:${preset.preset_id}`)
    setError(null)
    try {
      const result = await apiClient.activateProcessorConfigPreset(processorId, preset.preset_id)
      setCollection(result.presets)
      onActivated(result.processor)
    } catch (mutationError) {
      setError(readApiError(mutationError, 'processorEditor.presets.errors.activate'))
    } finally {
      setBusyKey(null)
    }
  }

  const handleSaveCurrent = async (preset: ProcessorConfigPreset) => {
    if (busyKey) return
    setBusyKey(`save:${preset.preset_id}`)
    setError(null)
    try {
      const next = await apiClient.saveCurrentProcessorConfigPreset(
        processorId,
        preset.preset_id,
        config,
      )
      setCollection(next)
    } catch (mutationError) {
      setError(readApiError(mutationError, 'processorEditor.presets.errors.update'))
    } finally {
      setBusyKey(null)
    }
  }

  const handleRename = async (preset: ProcessorConfigPreset) => {
    if (busyKey || typeof window === 'undefined') return
    const name = window.prompt(t('processorEditor.presets.renamePrompt'), preset.name)?.trim()
    if (!name || name === preset.name) return
    setBusyKey(`rename:${preset.preset_id}`)
    setError(null)
    try {
      const next = await apiClient.renameProcessorConfigPreset(processorId, preset.preset_id, name)
      setCollection(next)
    } catch (mutationError) {
      setError(readApiError(mutationError, 'processorEditor.presets.errors.rename'))
    } finally {
      setBusyKey(null)
    }
  }

  const handleDelete = async (preset: ProcessorConfigPreset) => {
    if (busyKey) return
    const confirmed = typeof window === 'undefined'
      ? true
      : window.confirm(t('processorEditor.presets.deleteConfirm', { name: preset.name }))
    if (!confirmed) return
    setBusyKey(`delete:${preset.preset_id}`)
    setError(null)
    try {
      const next = await apiClient.deleteProcessorConfigPreset(processorId, preset.preset_id)
      setCollection(next)
    } catch (mutationError) {
      setError(readApiError(mutationError, 'processorEditor.presets.errors.delete'))
    } finally {
      setBusyKey(null)
    }
  }

  return (
    <section className="settings-glass-section overflow-hidden rounded-2xl shadow-none">
      <div className="label-surface settings-strip flex min-w-0 flex-wrap items-center justify-between gap-3 px-6 py-4">
        <div className="flex min-w-0 items-center gap-2">
          <Bookmark size={16} className="text-ide-accent" />
          <div className="min-w-0">
            <h3 className="truncate text-sm font-semibold uppercase tracking-wider text-ide-text">
              {t('processorEditor.presets.title')}
            </h3>
            <p className="truncate text-2xs text-ide-muted">
              {t('processorEditor.presets.description')}
            </p>
          </div>
        </div>
        {activePreset && (
          <span className="inline-flex max-w-full items-center gap-1.5 rounded-full border border-[var(--status-success-border)] bg-[var(--status-success-surface)] px-2.5 py-1 text-[10px] font-semibold text-[var(--status-success-text)]">
            <Check size={11} />
            <span className="truncate">{t('processorEditor.presets.activeName', { name: activePreset.name })}</span>
          </span>
        )}
      </div>

      <div className="space-y-4 p-4 sm:p-5">
        <div className="flex flex-col gap-2 sm:flex-row">
          <input
            type="text"
            value={newName}
            maxLength={120}
            onChange={(event) => setNewName(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') {
                event.preventDefault()
                void handleCreate()
              }
            }}
            placeholder={t('processorEditor.presets.namePlaceholder')}
            className="calm-focus-field min-w-0 flex-1 rounded-lg border border-ide-border bg-ide-control-bg px-3 py-2 text-sm text-ide-text focus:outline-none"
          />
          <button
            type="button"
            onClick={() => void handleCreate()}
            disabled={!newName.trim() || Boolean(busyKey)}
            className="settings-action-btn settings-action-btn--accent inline-flex min-h-[38px] items-center justify-center gap-2 px-3 text-xs font-semibold disabled:cursor-not-allowed disabled:opacity-50"
          >
            {busyKey === 'create' ? <Loader2 size={13} className="animate-spin" /> : <Plus size={13} />}
            {t('processorEditor.presets.saveDraft')}
          </button>
        </div>

        {error && (
          <div className="rounded-lg border border-[var(--status-danger-border)] bg-[var(--status-danger-surface)] px-3 py-2 text-xs text-[var(--status-danger-text)]">
            {'key' in error ? t(error.key) : error.message}
          </div>
        )}

        {loading ? (
          <div className="flex items-center gap-2 py-3 text-xs text-ide-muted">
            <Loader2 size={13} className="animate-spin" /> {t('processorEditor.presets.loading')}
          </div>
        ) : presets.length === 0 ? (
          <div className="rounded-xl border border-dashed border-ide-border/70 px-4 py-5 text-center text-xs text-ide-muted">
            {t('processorEditor.presets.empty')}
          </div>
        ) : (
          <div className="space-y-2">
            {presets.map((preset) => {
              const isActive = preset.preset_id === collection.active_preset_id
              const rowBusy = busyKey?.endsWith(preset.preset_id) === true
              return (
                <div
                  key={preset.preset_id}
                  className="flex flex-col gap-3 rounded-xl border border-ide-border/70 bg-ide-panel px-3 py-3 sm:flex-row sm:items-center"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex min-w-0 items-center gap-2">
                      <span className="truncate text-sm font-medium text-ide-text">{preset.name}</span>
                      {isActive && (
                        <span className="shrink-0 rounded-full bg-[var(--status-success-surface)] px-1.5 py-0.5 text-[9px] font-semibold uppercase text-[var(--status-success-text)]">
                          {t('common.active')}
                        </span>
                      )}
                    </div>
                    <div className="mt-1 truncate text-[10px] text-ide-muted">
                      {String(preset.config.provider || t('processorEditor.presets.config'))} · {String(preset.config.model || t('processorEditor.presets.customSettings'))}
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => void handleActivate(preset)}
                      disabled={Boolean(busyKey) || isActive}
                      aria-label={t('processorEditor.presets.activateNamed', { name: preset.name })}
                      className="settings-action-btn inline-flex items-center gap-1.5 px-2.5 py-1.5 text-[11px] font-semibold disabled:cursor-not-allowed disabled:opacity-45"
                    >
                      {busyKey === `activate:${preset.preset_id}` ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />}
                      {t('processorEditor.presets.activate')}
                    </button>
                    <button
                      type="button"
                      onClick={() => void handleSaveCurrent(preset)}
                      disabled={Boolean(busyKey)}
                      aria-label={t('processorEditor.presets.updateNamed', { name: preset.name })}
                      className="settings-action-btn inline-flex items-center gap-1.5 px-2.5 py-1.5 text-[11px] font-semibold disabled:cursor-not-allowed disabled:opacity-45"
                    >
                      {busyKey === `save:${preset.preset_id}` ? <Loader2 size={12} className="animate-spin" /> : <Save size={12} />}
                      {t('processorEditor.presets.update')}
                    </button>
                    <button
                      type="button"
                      onClick={() => void handleRename(preset)}
                      disabled={Boolean(busyKey)}
                      aria-label={t('processorEditor.presets.renameNamed', { name: preset.name })}
                      className="settings-action-btn inline-flex h-8 w-8 items-center justify-center disabled:cursor-not-allowed disabled:opacity-45"
                    >
                      <Pencil size={12} />
                    </button>
                    <button
                      type="button"
                      onClick={() => void handleDelete(preset)}
                      disabled={Boolean(busyKey)}
                      aria-label={t('processorEditor.presets.deleteNamed', { name: preset.name })}
                      className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-ide-muted transition-colors hover:bg-[var(--status-danger-surface)] hover:text-[var(--status-danger-text)] disabled:cursor-not-allowed disabled:opacity-45"
                    >
                      {busyKey === `delete:${preset.preset_id}` || (rowBusy && busyKey?.startsWith('delete:')) ? (
                        <Loader2 size={12} className="animate-spin" />
                      ) : (
                        <Trash2 size={12} />
                      )}
                    </button>
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </div>
    </section>
  )
}

export default ProcessorConfigPresetsPanel

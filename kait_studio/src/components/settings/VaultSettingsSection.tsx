import { useCallback, useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import { Check, Globe, KeyRound, Loader2, Lock, Pencil, Plus, Trash2, UserRound, X } from 'lucide-react'

import apiClient from '../../api/client'
import type { VaultEntry } from '../../api/vault.contract'
import { vaultOriginHost } from '../../api/vault.contract'
import { useTranslation } from '../../locales'
import SettingsSection from './shared/SettingsSection'

/**
 * VaultSettingsSection — the Owner's saved site sign-ins.
 *
 * This is a *storage* surface, not a connection surface. An entry being present means the
 * Owner saved it; it does not mean a browser session is open, and there is deliberately no
 * status pill that could be misread that way. The password is shown only as the fixed mask
 * the API returns — the UI has no path to plaintext, on purpose.
 *
 * A site is not an identity: one origin may hold several entries, because the Owner's primary
 * and secondary accounts for the same site are both real. Every row is therefore keyed by
 * `credential_id`, deletion addresses that id, and the name and description are optional
 * bookkeeping the Owner can set on save or edit afterwards without re-entering the password.
 */
export function VaultSettingsSection() {
  const { t } = useTranslation()

  const [entries, setEntries] = useState<VaultEntry[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)

  const [formOrigin, setFormOrigin] = useState('')
  const [formIdentifier, setFormIdentifier] = useState('')
  const [formPassword, setFormPassword] = useState('')
  const [formLabel, setFormLabel] = useState('')
  const [formDescription, setFormDescription] = useState('')

  // Inline metadata editing: a name is bookkeeping, so it never asks for the password again.
  const [editingMetadata, setEditingMetadata] = useState(false)
  const [editLabel, setEditLabel] = useState('')
  const [editDescription, setEditDescription] = useState('')

  const load = useCallback(async () => {
    try {
      setLoading(true)
      setError(null)
      const loaded = await apiClient.listVaultEntries()
      setEntries(loaded)
      setSelectedId((current) => {
        if (current && loaded.some((entry) => entry.credential_id === current)) return current
        return loaded[0]?.credential_id ?? null
      })
    } catch (err) {
      console.error('Failed to load vault entries:', err)
      setError(t('userSettings.vault.messages.loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [t])

  useEffect(() => {
    void load()
  }, [load])

  const selected = useMemo(
    () => entries.find((entry) => entry.credential_id === selectedId) ?? null,
    [entries, selectedId]
  )

  // Several accounts may share one origin, so the row has to say which one it is.
  // The identifier does that; the title stays the site (or the Owner's name for it).

  const resetForm = useCallback(() => {
    setFormOrigin('')
    setFormIdentifier('')
    setFormPassword('')
    setFormLabel('')
    setFormDescription('')
  }, [])

  const stopEditingMetadata = useCallback(() => {
    setEditingMetadata(false)
    setEditLabel('')
    setEditDescription('')
  }, [])

  const handleSave = async () => {
    if (!formOrigin.trim() || !formIdentifier.trim() || !formPassword) return
    try {
      setBusy(true)
      setError(null)
      const saved = await apiClient.upsertVaultEntry({
        origin: formOrigin.trim(),
        identifier: formIdentifier.trim(),
        password: formPassword,
        label: formLabel.trim(),
        description: formDescription.trim(),
      })
      resetForm()
      setAdding(false)
      await load()
      setSelectedId(saved.credential_id)
    } catch (err) {
      console.error('Failed to save vault entry:', err)
      setError(t('userSettings.vault.messages.saveFailed'))
    } finally {
      setBusy(false)
    }
  }

  const handleDelete = async (entry: VaultEntry) => {
    try {
      setBusy(true)
      setError(null)
      // Address the exact account: another one may share this origin.
      await apiClient.deleteVaultEntry({ credentialId: entry.credential_id })
      stopEditingMetadata()
      await load()
    } catch (err) {
      console.error('Failed to delete vault entry:', err)
      setError(t('userSettings.vault.messages.deleteFailed'))
    } finally {
      setBusy(false)
    }
  }

  const startEditingMetadata = (entry: VaultEntry) => {
    setEditLabel(entry.label ?? '')
    setEditDescription(entry.description ?? '')
    setEditingMetadata(true)
    setError(null)
  }

  const handleSaveMetadata = async () => {
    if (!selected) return
    try {
      setBusy(true)
      setError(null)
      await apiClient.patchVaultEntry({
        credential_id: selected.credential_id,
        label: editLabel.trim(),
        description: editDescription.trim(),
      })
      stopEditingMetadata()
      await load()
    } catch (err) {
      console.error('Failed to save vault entry metadata:', err)
      setError(t('userSettings.vault.messages.metadataFailed'))
    } finally {
      setBusy(false)
    }
  }

  const formatDate = (value?: string | null): string => {
    if (!value) return t('userSettings.vault.detail.never')
    const parsed = new Date(value)
    return Number.isNaN(parsed.getTime()) ? t('userSettings.vault.detail.never') : parsed.toLocaleString()
  }

  const entryTitle = (entry: VaultEntry): string =>
    entry.label || vaultOriginHost(entry.origin)

  return (
    <div className="space-y-4">
      {error ? (
        <div className="rounded-xl px-3 py-2 text-xs text-ide-error" role="alert">
          {error}
        </div>
      ) : null}

      <SettingsSection
        icon={<Lock size={18} />}
        eyebrow={t('userSettings.vault.eyebrow')}
        title={t('userSettings.vault.title')}
        description={t('userSettings.vault.description')}
        actions={
          <button
            type="button"
            className="btn-secondary inline-flex items-center gap-1.5"
            onClick={() => {
              setAdding((current) => {
                if (!current) resetForm()
                return !current
              })
              setError(null)
            }}
          >
            {adding ? <X size={14} /> : <Plus size={14} />}
            {adding ? t('userSettings.vault.actions.cancel') : t('userSettings.vault.actions.add')}
          </button>
        }
      >
        {adding ? (
          <div className="space-y-3 border-t border-[var(--settings-hairline)] pt-3">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="space-y-1.5">
                <span className="text-xs text-ide-muted">{t('userSettings.vault.fields.origin')}</span>
                <input
                  className="input w-full"
                  placeholder="https://nid.naver.com"
                  value={formOrigin}
                  onChange={(event) => setFormOrigin(event.target.value)}
                  autoComplete="off"
                  spellCheck={false}
                />
              </label>
              <label className="space-y-1.5">
                <span className="text-xs text-ide-muted">{t('userSettings.vault.fields.label')}</span>
                <input
                  className="input w-full"
                  placeholder={t('userSettings.vault.fields.labelPlaceholder')}
                  value={formLabel}
                  onChange={(event) => setFormLabel(event.target.value)}
                  autoComplete="off"
                />
              </label>
              <label className="space-y-1.5">
                <span className="text-xs text-ide-muted">{t('userSettings.vault.fields.identifier')}</span>
                <input
                  className="input w-full"
                  value={formIdentifier}
                  onChange={(event) => setFormIdentifier(event.target.value)}
                  autoComplete="off"
                  spellCheck={false}
                />
              </label>
              <label className="space-y-1.5">
                <span className="text-xs text-ide-muted">{t('userSettings.vault.fields.password')}</span>
                <input
                  className="input w-full"
                  type="password"
                  value={formPassword}
                  onChange={(event) => setFormPassword(event.target.value)}
                  autoComplete="new-password"
                />
              </label>
              <label className="space-y-1.5 sm:col-span-2">
                <span className="text-xs text-ide-muted">{t('userSettings.vault.fields.description')}</span>
                <input
                  className="input w-full"
                  placeholder={t('userSettings.vault.fields.descriptionPlaceholder')}
                  value={formDescription}
                  onChange={(event) => setFormDescription(event.target.value)}
                  autoComplete="off"
                />
              </label>
            </div>
            <div className="flex items-center justify-between gap-3">
              <p className="text-xs text-ide-muted">{t('userSettings.vault.fields.originHint')}</p>
              <button
                type="button"
                className="btn-primary shrink-0"
                disabled={busy || !formOrigin.trim() || !formIdentifier.trim() || !formPassword}
                onClick={() => void handleSave()}
              >
                {busy ? <Loader2 size={14} className="animate-spin" /> : null}
                {t('userSettings.vault.actions.save')}
              </button>
            </div>
          </div>
        ) : null}

        {loading ? (
          <div className="flex items-center gap-2 px-1 py-6 text-xs text-ide-muted">
            <Loader2 size={14} className="animate-spin" />
            {t('userSettings.vault.loading')}
          </div>
        ) : entries.length === 0 ? (
          <div className="px-1 py-8 text-center">
            <p className="text-sm text-ide-text">{t('userSettings.vault.empty.title')}</p>
            <p className="mt-1 text-xs text-ide-muted">{t('userSettings.vault.empty.description')}</p>
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] xl:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)]">
            {/* 목록 */}
            <div className="min-w-0">
              {entries.map((entry) => {
                const isSelected = entry.credential_id === selectedId
                return (
                  <button
                    key={entry.credential_id}
                    type="button"
                    aria-pressed={isSelected}
                    onClick={() => {
                      setSelectedId(entry.credential_id)
                      stopEditingMetadata()
                    }}
                    className={clsx(
                      'flex w-full items-center gap-3 border-b border-[var(--settings-hairline)] px-1 py-3 text-left transition-colors last:border-b-0',
                      isSelected ? 'bg-[var(--surface-selected)]' : 'hover:bg-[var(--surface-quiet-hover)]'
                    )}
                  >
                    <span className="flex shrink-0 items-center justify-center text-ide-muted">
                      <Globe size={16} />
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm leading-5 text-ide-text">
                        {entryTitle(entry)}
                      </span>
                      <span className="mt-0.5 block truncate text-xs text-ide-muted">
                        {entry.identifier_readable && entry.identifier
                          ? entry.identifier
                          : vaultOriginHost(entry.origin)}
                      </span>
                    </span>
                  </button>
                )
              })}
            </div>

            {/* 상세 */}
            <div className="min-w-0">
              {selected ? (
                <div className="space-y-4">
                  <div className="flex items-start gap-3">
                    <span className="flex shrink-0 items-center justify-center text-ide-muted">
                      <Globe size={16} />
                    </span>
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm font-medium text-ide-text">{entryTitle(selected)}</p>
                      <p className="mt-0.5 truncate text-xs text-ide-muted">{selected.origin}</p>
                    </div>
                    <button
                      type="button"
                      className="btn-icon-sm shrink-0"
                      title={t('userSettings.vault.actions.edit')}
                      disabled={busy}
                      onClick={() => (editingMetadata ? stopEditingMetadata() : startEditingMetadata(selected))}
                    >
                      {editingMetadata ? <X size={14} /> : <Pencil size={14} />}
                    </button>
                    <button
                      type="button"
                      className="btn-icon-sm shrink-0 hover:text-ide-error"
                      title={t('userSettings.vault.actions.delete')}
                      disabled={busy}
                      onClick={() => void handleDelete(selected)}
                    >
                      <Trash2 size={14} />
                    </button>
                  </div>

                  {editingMetadata ? (
                    <div className="space-y-2">
                      <label className="block space-y-1.5">
                        <span className="text-xs text-ide-muted">{t('userSettings.vault.fields.label')}</span>
                        <input
                          className="input w-full"
                          placeholder={t('userSettings.vault.fields.labelPlaceholder')}
                          value={editLabel}
                          onChange={(event) => setEditLabel(event.target.value)}
                          autoComplete="off"
                        />
                      </label>
                      <label className="block space-y-1.5">
                        <span className="text-xs text-ide-muted">
                          {t('userSettings.vault.fields.description')}
                        </span>
                        <input
                          className="input w-full"
                          placeholder={t('userSettings.vault.fields.descriptionPlaceholder')}
                          value={editDescription}
                          onChange={(event) => setEditDescription(event.target.value)}
                          autoComplete="off"
                        />
                      </label>
                      <div className="flex items-center justify-end gap-2">
                        <button
                          type="button"
                          className="btn-secondary"
                          disabled={busy}
                          onClick={stopEditingMetadata}
                        >
                          {t('userSettings.vault.actions.cancelEdit')}
                        </button>
                        <button
                          type="button"
                          className="btn-primary inline-flex items-center gap-1.5"
                          disabled={busy}
                          onClick={() => void handleSaveMetadata()}
                        >
                          {busy ? <Loader2 size={14} className="animate-spin" /> : <Check size={14} />}
                          {t('userSettings.vault.actions.saveEdit')}
                        </button>
                      </div>
                    </div>
                  ) : selected.description ? (
                    <p className="text-xs leading-5 text-ide-muted">{selected.description}</p>
                  ) : null}

                  <div>
                    <p className="mb-2 text-sm font-medium text-ide-text">
                      {t('userSettings.vault.detail.login')}
                    </p>
                    <div className="space-y-1.5">
                      <div className="flex items-center gap-3 px-1 py-2">
                        <UserRound size={15} className="shrink-0 text-ide-muted" />
                        <span className="min-w-0 flex-1 truncate text-sm text-ide-text">
                          {selected.identifier_readable && selected.identifier
                            ? selected.identifier
                            : t('userSettings.vault.detail.unreadable')}
                        </span>
                      </div>
                      <div className="flex items-center gap-3 px-1 py-2">
                        <KeyRound size={15} className="shrink-0 text-ide-muted" />
                        <span className="min-w-0 flex-1 truncate font-mono text-sm tracking-[0.18em] text-ide-text">
                          {selected.password_masked}
                        </span>
                      </div>
                    </div>
                    <p className="mt-2 flex items-center gap-1.5 text-xs text-ide-muted">
                      <Lock size={12} />
                      {t('userSettings.vault.detail.encryptedNote')}
                    </p>
                  </div>

                  <div className="grid grid-cols-1 gap-2 text-xs sm:grid-cols-2">
                    <div>
                      <div className="text-ide-muted">{t('userSettings.vault.detail.savedAt')}</div>
                      <div className="mt-0.5 text-ide-text">{formatDate(selected.updated_at)}</div>
                    </div>
                    <div>
                      <div className="text-ide-muted">{t('userSettings.vault.detail.lastUsed')}</div>
                      <div className="mt-0.5 text-ide-text">{formatDate(selected.last_used_at)}</div>
                    </div>
                  </div>
                </div>
              ) : (
                <p className="py-8 text-center text-xs text-ide-muted">
                  {t('userSettings.vault.detail.selectPrompt')}
                </p>
              )}
            </div>
          </div>
        )}
      </SettingsSection>
    </div>
  )
}

export default VaultSettingsSection

import { useCallback, useEffect, useRef, useState, type ChangeEvent } from 'react'
import { Check, Loader2, Save, UserCircle2 } from 'lucide-react'
import { dashboardApi, type DashboardUserUpdate } from '../services/dashboardApi'
import AccountProfileImageGallery, { AccountProfilePortrait } from '../../common/AccountProfileImageGallery'
import { confirmsAccountProfileImages, useAccountProfileImages } from '../../common/useAccountProfileImages'
import { useTranslation } from '../../../locales'

interface ProfileCardProps {
  user: Record<string, unknown> | null
  onUserUpdated: (user: Record<string, unknown>) => void
}

interface ProfileFormState {
  full_name: string
  username: string
  description: string
}

const EMPTY_FORM: ProfileFormState = {
  full_name: '',
  username: '',
  description: '',
}

function toStringValue(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function createFormState(user: Record<string, unknown> | null): ProfileFormState {
  return {
    full_name: toStringValue(user?.full_name),
    username: toStringValue(user?.username),
    description: toStringValue(user?.description),
  }
}

function buildChangedPayload(current: ProfileFormState, baseline: ProfileFormState): DashboardUserUpdate {
  const payload: DashboardUserUpdate = {}
  if (current.full_name !== baseline.full_name) payload.full_name = current.full_name
  if (current.username !== baseline.username) payload.username = current.username
  if (current.description !== baseline.description) payload.description = current.description
  return payload
}

export default function ProfileCard({ user, onUserUpdated }: ProfileCardProps) {
  const { t } = useTranslation()
  const profileImages = useAccountProfileImages(user, dashboardApi.uploadProfileImage)
  const baselineRef = useRef<ProfileFormState>(EMPTY_FORM)
  const [form, setForm] = useState<ProfileFormState>(EMPTY_FORM)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)

  useEffect(() => {
    const nextForm = createFormState(user)
    baselineRef.current = { ...nextForm }
    setForm(nextForm)
  }, [user])

  const handleChange =
    (field: keyof ProfileFormState) =>
    (event: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => {
      const value = event.target.value
      setForm((prev) => ({ ...prev, [field]: value }))
      setSuccess(null)
    }

  const handleSave = useCallback(async () => {
    if (!user || saving || profileImages.uploading) return
    const imageUpdate = profileImages.imageUpdate
    const payload = { ...buildChangedPayload(form, baselineRef.current), ...imageUpdate }
    if (Object.keys(payload).length === 0) {
      setError(null)
      setSuccess(t('dashboard.profile.noChanges'))
      return
    }

    try {
      setSaving(true)
      setError(null)
      setSuccess(null)
      const updated = await dashboardApi.updateCurrentUser(payload)
      if (imageUpdate && !confirmsAccountProfileImages(updated, imageUpdate)) {
        setError(t('userSettings.profile.gallery.unconfirmedSave'))
        return
      }
      const nextForm = createFormState(updated as unknown as Record<string, unknown>)
      baselineRef.current = { ...nextForm }
      setForm(nextForm)
      onUserUpdated(updated as unknown as Record<string, unknown>)
      setSuccess(t('dashboard.profile.saved'))
    } catch (err: any) {
      setError(err?.message || t('dashboard.profile.errors.saveFailed'))
    } finally {
      setSaving(false)
    }
  }, [form, onUserUpdated, profileImages.imageUpdate, profileImages.uploading, saving, t, user])

  return (
    <section className="dashboard-feature-card dashboard-feature-card--dense panel-surface rounded-2xl border border-ide-border">
      <header className="mb-3 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <UserCircle2 size={16} className="text-ide-accent" />
          <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.profile.title')}</h2>
        </div>
        <AccountProfilePortrait url={profileImages.gallery.primaryUrl} />
      </header>

      <div className="mb-4 border-t border-ide-border/70 pt-4">
        <AccountProfileImageGallery editor={profileImages} onSave={handleSave} disabled={saving || !user} />
      </div>

      <div className="grid gap-2.5 md:grid-cols-2">
        <label className="block">
          <span className="mb-1 block text-xs text-ide-muted">{t('dashboard.profile.fields.fullName')}</span>
          <input
            type="text"
            value={form.full_name}
            onChange={handleChange('full_name')}
            disabled={saving}
            className="w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
          />
        </label>
        <label className="block">
          <span className="mb-1 block text-xs text-ide-muted">{t('dashboard.profile.fields.username')}</span>
          <input
            type="text"
            value={form.username}
            onChange={handleChange('username')}
            disabled={saving}
            className="w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
          />
        </label>
      </div>

      <label className="mt-2.5 block">
        <span className="mb-1 block text-xs text-ide-muted">{t('dashboard.profile.fields.description')}</span>
        <textarea
          value={form.description}
          onChange={handleChange('description')}
          disabled={saving}
          rows={3}
          className="w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
        />
      </label>

      {error && <p className="mt-3 text-xs text-status-error">{error}</p>}
      {success && (
        <p className="mt-3 flex items-center gap-1 text-xs text-status-success">
          <Check size={13} />
          {success}
        </p>
      )}

      <div className="mt-3 flex justify-end">
        <button type="button" onClick={handleSave} className="btn-primary" disabled={saving || profileImages.uploading || !user}>
          {saving ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} />}
          <span>{saving ? t('dashboard.profile.saving') : t('dashboard.profile.saveProfile')}</span>
        </button>
      </div>
    </section>
  )
}

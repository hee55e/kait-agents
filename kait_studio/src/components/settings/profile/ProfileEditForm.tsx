import type { ChangeEvent, Dispatch, SetStateAction } from 'react'
import { Loader2, Save } from 'lucide-react'

import { useTranslation } from '../../../locales'
import type { ProfileData } from '../ProfileSettingsSection'

interface ProfileEditFormProps {
  profile: ProfileData
  setProfile: Dispatch<SetStateAction<ProfileData>>
  loading: boolean
  disabled: boolean
  onSaveProfile: () => void | Promise<void>
}

export default function ProfileEditForm({ profile, setProfile, loading, disabled, onSaveProfile }: ProfileEditFormProps) {
  const { t } = useTranslation()

  // Fields sit directly on the page under one heading, separated by hairlines — the
  // reference's row grammar (label left, control right) rather than a bordered card
  // of stacked inputs. The save action stays aligned to the fields, not full width.
  return (
    <section className="min-w-0">
      <h3 className="text-[15px] font-semibold text-ide-text">
        {t('userSettings.profile.editTitle')}
      </h3>
      <div className="mt-2">
        <div className="flex flex-col gap-1.5 border-t border-[var(--settings-hairline)] py-3 sm:flex-row sm:items-center sm:gap-4">
          <label className="shrink-0 text-[13px] text-ide-muted sm:w-40" htmlFor="profile-name">
            {t('userSettings.profile.nameLabel')}
          </label>
          <input
            id="profile-name"
            type="text"
            value={profile.full_name}
            onChange={(e: ChangeEvent<HTMLInputElement>) => setProfile({ ...profile, full_name: e.target.value })}
            placeholder={t('userSettings.profile.namePlaceholder')}
            disabled={loading}
            className="input min-w-0 flex-1"
          />
        </div>

        <div className="flex flex-col gap-1.5 border-t border-[var(--settings-hairline)] py-3 sm:flex-row sm:items-center sm:gap-4">
          <label className="shrink-0 text-[13px] text-ide-muted sm:w-40" htmlFor="profile-username">
            {t('userSettings.profile.usernameLabel')}
          </label>
          <input
            id="profile-username"
            type="text"
            value={profile.username}
            onChange={(e: ChangeEvent<HTMLInputElement>) => setProfile({ ...profile, username: e.target.value })}
            placeholder={t('userSettings.profile.usernamePlaceholder')}
            disabled={loading}
            className="input min-w-0 flex-1"
          />
        </div>

        <div className="flex flex-col gap-1.5 border-t border-[var(--settings-hairline)] py-3 sm:flex-row sm:gap-4">
          <label className="shrink-0 text-[13px] text-ide-muted sm:w-40 sm:pt-2" htmlFor="profile-bio">
            {t('userSettings.profile.bioLabel')}
          </label>
          <textarea
            id="profile-bio"
            value={profile.description}
            onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setProfile({ ...profile, description: e.target.value })}
            placeholder={t('userSettings.profile.bioPlaceholder')}
            rows={3}
            disabled={loading}
            className="input min-w-0 flex-1"
          />
        </div>
      </div>

      <div className="flex justify-end border-t border-[var(--settings-hairline)] pt-3">
        <button type="button" onClick={onSaveProfile} disabled={loading || disabled} className="btn-primary !min-h-[32px] !px-4 text-xs">
          {loading ? (
            <>
              <Loader2 size={14} className="animate-spin" />
              {t('userSettings.profile.saving')}
            </>
          ) : (
            <>
              <Save size={14} />
              {t('userSettings.profile.saveProfile')}
            </>
          )}
        </button>
      </div>
    </section>
  )
}

import AccountProfileImageGallery, { AccountProfilePortrait } from '../../common/AccountProfileImageGallery'
import type { AccountProfileImageEditor } from '../../common/useAccountProfileImages'
import { useTranslation } from '../../../locales'
import type { ProfileData } from '../ProfileSettingsSection'

interface ProfileIdentityCardProps {
  profileImages: AccountProfileImageEditor
  profile: ProfileData
  saving: boolean
  userMetaLine: string
  onSave: () => void | Promise<void>
}

export default function ProfileIdentityCard({ profileImages, profile, saving, userMetaLine, onSave }: ProfileIdentityCardProps) {
  const { t } = useTranslation()

  // No enclosing card: the identity reads as the page's own header, separated from
  // the gallery below by a hairline instead of a border box.
  return (
    <section className="min-w-0">
      <div className="flex items-center gap-3.5 sm:gap-4">
        <AccountProfilePortrait url={profileImages.gallery.primaryUrl} />
        <div className="min-w-0 [overflow-wrap:anywhere]">
          <h3 className="text-xl font-semibold leading-tight text-ide-text">{profile.full_name || t('userSettings.mobile.cards.profileTitle')}</h3>
          <p className="mt-1 text-sm leading-normal text-ide-muted">{userMetaLine || t('userSettings.profile.identityFallback')}</p>
        </div>
      </div>
      <div className="mt-5 border-t border-[var(--settings-hairline)] pt-5">
        <AccountProfileImageGallery editor={profileImages} onSave={onSave} disabled={saving} />
      </div>
    </section>
  )
}

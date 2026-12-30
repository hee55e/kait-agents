import type { Dispatch, ReactNode, SetStateAction } from 'react'
import {
  ChevronRight,
  ImagePlus,
  Plus,
  User,
  type LucideIcon,
} from 'lucide-react'

import { useTranslation } from '../../locales'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'
import type { AccountProfileImageEditor } from '../common/useAccountProfileImages'
import {
  MOBILE_SETTINGS_CARD_SUBTITLE_KEYS,
  MOBILE_SETTINGS_CARD_TITLE_KEYS,
  MOBILE_SETTINGS_SECTION_DEFINITIONS,
  USER_SETTINGS_TAB_ITEMS,
  type UserSettingsTabId,
} from './userSettingsNavigation.contract'

import ProfileEditForm from './profile/ProfileEditForm'
import ProfileIdentityCard from './profile/ProfileIdentityCard'
import ProfileMetricsSurface from './profile/ProfileMetricsSurface'
import type { ProfileMetricsProjection, ProfileMetricsState } from './profile/profileMetricsTypes'
export interface ProfileData {
  full_name: string
  username: string
  description: string
}

interface MobileSettingsCardProps {
  icon: LucideIcon
  title: string
  subtitle: string
  onClick: () => void
}

interface ProfileSettingsSectionProps {
  profileImages: AccountProfileImageEditor
  profile: ProfileData
  setProfile: Dispatch<SetStateAction<ProfileData>>
  isMobileSettings: boolean
  mobileSettingsHome: boolean
  userEmail: string
  userDisplayName: string
  userMetaLine: string
  mobileCardSubtitles: Record<UserSettingsTabId, string>
  loading: boolean
  profileMetricsState: ProfileMetricsState
  profileMetricsProjection: ProfileMetricsProjection | null
  renderAccountSection: (layout: 'mobile' | 'desktop') => ReactNode
  onOpenMobileTab: (tabId: UserSettingsTabId) => void
  onOpenAccountLogin: () => void
  onSaveProfile: () => void | Promise<void>
}

function MobileSettingsCard({ icon: Icon, title, subtitle, onClick }: MobileSettingsCardProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="group flex w-full items-center gap-3.5 bg-transparent px-4 py-4 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ide-accent/30"
    >
      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-ide-text transition-colors group-hover:text-ide-accent">
        <Icon size={20} />
      </div>
      <div className="min-w-0 flex-1">
        <div className="truncate text-[16px] font-medium text-ide-text">{title}</div>
        <div className="mt-0.5 truncate text-[12.5px]">{subtitle}</div>
      </div>
      <ChevronRight size={16} className="shrink-0 transition-transform group-hover:translate-x-0.5 group-hover:text-ide-text" />
    </button>
  )
}

export default function ProfileSettingsSection({
  profileImages,
  profile,
  setProfile,
  isMobileSettings,
  mobileSettingsHome,
  userEmail,
  userDisplayName,
  userMetaLine,
  mobileCardSubtitles,
  loading,
  profileMetricsState,
  profileMetricsProjection,
  renderAccountSection,
  onOpenMobileTab,
  onOpenAccountLogin,
  onSaveProfile,
}: ProfileSettingsSectionProps) {
  const { t } = useTranslation()
  const renderableProfileImageUrl = toRenderableProfileImageUrl(profileImages.gallery.primaryUrl)

  return (
    <div className="space-y-5 sm:space-y-6">

      {isMobileSettings && mobileSettingsHome ? (
        <>
          <section className="rounded-[30px] border border-ide-border/70 p-4">
            <div className="flex flex-col items-center text-center">
              {userEmail ? (
                <p className="text-[13px]">{userEmail}</p>
              ) : null}
              <div className="relative mt-4">
                <div className="flex h-24 w-24 items-center justify-center overflow-hidden rounded-full border-2 border-ide-border/70 bg-ide-bg">
                  {renderableProfileImageUrl ? (
                    <img
                      src={renderableProfileImageUrl}
                      alt={t('userSettings.profile.imageAlt')}
                      className="h-full w-full object-cover"
                    />
                  ) : (
                    <User size={36} className="" />
                  )}
                </div>
                <button
                  type="button"
                  onClick={() => onOpenMobileTab('profile')}
                  className="absolute bottom-0.5 right-0.5 flex h-9 w-9 items-center justify-center rounded-full border border-ide-border/70 text-ide-text transition-transform hover:scale-[1.03] hover:bg-ide-bg"
                  aria-label={t('userSettings.mobile.editAvatar')}
                >
                  <ImagePlus size={18} />
                </button>
              </div>
              <h3 className="mt-4 text-[24px] font-semibold leading-tight text-ide-text">
                {t('userSettings.mobile.greeting', { name: userDisplayName })}
              </h3>
              <div className="mt-4 flex w-full max-w-[280px] flex-col gap-2">
                <button
                  type="button"
                  onClick={() => onOpenMobileTab('profile')}
                  className="inline-flex w-full items-center justify-center rounded-full border border-ide-border/80 bg-ide-bg px-5 py-3 text-[15px] font-semibold text-ide-accent transition-colors"
                >
                  {t('userSettings.mobile.manageProfileCta')}
                </button>
                <button
                  type="button"
                  onClick={onOpenAccountLogin}
                  className="inline-flex w-full items-center justify-center gap-2 rounded-full border border-ide-border/80 bg-ide-bg px-5 py-3 text-[15px] font-semibold text-ide-text transition-colors"
                >
                  <Plus size={16} />
                  {t('userSettings.accounts.addAccount')}
                </button>
              </div>
            </div>
          </section>

          {renderAccountSection('mobile')}

          {MOBILE_SETTINGS_SECTION_DEFINITIONS.map((section) => (
            <section key={section.titleKey} className="space-y-2.5">
              <div className="px-1">
                <p className="text-[15px] font-medium text-ide-muted">
                  {t(section.titleKey)}
                </p>
              </div>
              <div className="overflow-hidden rounded-[30px] border border-ide-border/70 bg-ide-bg divide-y divide-ide-border/55">
                {section.items.map((tabId) => {
                  const tab = USER_SETTINGS_TAB_ITEMS.find((candidate) => candidate.id === tabId)
                  if (!tab) return null
                  return (
                    <MobileSettingsCard
                      key={tabId}
                      icon={tab.icon}
                      title={t(MOBILE_SETTINGS_CARD_TITLE_KEYS[tabId])}
                      subtitle={mobileCardSubtitles[tabId]}
                      onClick={() => onOpenMobileTab(tabId)}
                    />
                  )
                })}
              </div>
            </section>
          ))}
        </>
      ) : (
        <>
          <ProfileIdentityCard
            profileImages={profileImages}
            profile={profile}
            onSave={onSaveProfile}
            userMetaLine={userMetaLine}
            saving={loading}
          />

          <ProfileMetricsSurface
            state={profileMetricsState}
            projection={profileMetricsProjection}
          />

          {renderAccountSection('desktop')}

          <ProfileEditForm
            profile={profile}
            setProfile={setProfile}
            loading={loading}
            disabled={profileImages.uploading}
            onSaveProfile={onSaveProfile}
          />
        </>
      )}
    </div>
  )
}

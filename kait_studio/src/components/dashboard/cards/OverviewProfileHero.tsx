import { useMemo } from 'react'
import { Calendar, UserCircle2 } from 'lucide-react'
import { toRenderableProfileImageUrl } from '../../../utils/profileImageGuard'
import { useDashboardMetrics } from '../context/DashboardMetricsContext'
import { useTranslation } from '../../../locales'

interface OverviewProfileHeroProps {
  user: Record<string, unknown> | null
}

function asString(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

export default function OverviewProfileHero({ user }: OverviewProfileHeroProps) {
  const { t } = useTranslation()
  const { metrics } = useDashboardMetrics()

  const fullName = asString(user?.full_name) || asString(user?.username) || t('dashboard.identitySummary.anonymous')
  const email = asString(user?.email) || t('dashboard.identitySummary.unknownEmail')
  const description = asString(user?.description)
  const daysTogether = metrics?.journey.days_since_signup ?? 0

  const renderableImageUrl = useMemo(
    () => toRenderableProfileImageUrl(user?.profile_image_url),
    [user?.profile_image_url],
  )

  return (
    <section className="dashboard-feature-card dashboard-col-5 dashboard-profile-hero">
      <div className="dashboard-profile-hero__image-frame">
        {renderableImageUrl ? (
          <img
            src={renderableImageUrl}
            alt={t('dashboard.identitySummary.profileImageAlt')}
            className="h-full w-full object-cover"
            loading="lazy"
            decoding="async"
          />
        ) : (
          <div className="flex h-full w-full items-center justify-center text-ide-muted">
            <UserCircle2 size={48} strokeWidth={1} />
          </div>
        )}
      </div>

      <div className="dashboard-profile-hero__info">
        <h2 className="dashboard-profile-hero__name">{fullName}</h2>
        <p className="dashboard-profile-hero__email">{email}</p>

        {description && (
          <p className="dashboard-profile-hero__bio">{description}</p>
        )}

        <div className="dashboard-profile-hero__meta">
          <Calendar size={12} />
          <span>{t('dashboard.activityTimeline.cards.daysTogether')}: {daysTogether}</span>
        </div>
      </div>
    </section>
  )
}

import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'
import type { DashboardSectionDefinition, DashboardSectionId } from './config/dashboardSections'
import { useTranslation } from '../../locales'

interface DashboardSidebarSection extends DashboardSectionDefinition {
  title: string
  description: string
}

interface DashboardSidebarProps {
  sections: readonly DashboardSidebarSection[]
  activeSection: DashboardSectionId
  onSelectSection: (sectionId: DashboardSectionId) => void
  fullName: string
  email: string
  profileImageUrl: unknown
}

export default function DashboardSidebar({
  sections,
  activeSection,
  onSelectSection,
  fullName,
  email,
  profileImageUrl,
}: DashboardSidebarProps) {
  const { t } = useTranslation()
  const renderableProfileImageUrl = toRenderableProfileImageUrl(profileImageUrl)

  return (
    <aside className="dashboard-sidebar-shell">
      <div className="dashboard-sidebar-card panel-surface">
        <div className="dashboard-sidebar__profile">
          <div className="dashboard-sidebar__avatar">
            {renderableProfileImageUrl ? (
              <img
                src={renderableProfileImageUrl}
                alt={t('dashboard.identitySummary.profileImageAlt')}
                className="h-full w-full object-cover"
                loading="lazy"
                decoding="async"
              />
            ) : (
              <span>{fullName.slice(0, 1).toUpperCase()}</span>
            )}
          </div>
          <div className="min-w-0">
            <h2 className="dashboard-sidebar__title">{fullName}</h2>
            <p className="dashboard-sidebar__email">{email}</p>
          </div>
        </div>

        <nav className="dashboard-sidebar__nav" aria-label={t('dashboard.sidebar.title')}>
          {sections.map((section) => {
            const Icon = section.icon
            const isActive = section.id === activeSection

            return (
              <button
                key={section.id}
                type="button"
                onClick={() => onSelectSection(section.id)}
                className={isActive ? 'dashboard-sidebar__link dashboard-sidebar__link--active' : 'dashboard-sidebar__link'}
                aria-current={isActive ? 'page' : undefined}
              >
                <span className="dashboard-sidebar__icon">
                  <Icon size={14} />
                </span>
                <span className="dashboard-sidebar__link-title">{section.title}</span>
              </button>
            )
          })}
        </nav>
      </div>
    </aside>
  )
}

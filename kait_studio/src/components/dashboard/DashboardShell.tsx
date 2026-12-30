import { useEffect, useMemo, useState } from 'react'
import { UserCircle2 } from 'lucide-react'
import { shallow } from 'zustand/shallow'
import DashboardHeader from './DashboardHeader'
import DashboardSectionRenderer from './DashboardSectionRenderer'
import DashboardSidebar from './DashboardSidebar'
import { DashboardMetricsProvider } from './context/DashboardMetricsContext'
import {
  DASHBOARD_SECTIONS,
  DEFAULT_DASHBOARD_SECTION,
  isDashboardSectionId,
  type DashboardSectionId,
} from './config/dashboardSections'
import { useTranslation } from '../../locales'
import useStore from '../../stores/useStore'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'

interface DashboardShellProps {
  user: Record<string, unknown> | null
  onUserUpdated: (user: Record<string, unknown>) => void
  onLogout: () => void
}

const DASHBOARD_SECTION_STORAGE_KEY = 'kait-dashboard-section'

function getInitialSection(): DashboardSectionId {
  if (typeof window === 'undefined') return DEFAULT_DASHBOARD_SECTION
  const stored = localStorage.getItem(DASHBOARD_SECTION_STORAGE_KEY)
  if (isDashboardSectionId(stored)) return stored
  return DEFAULT_DASHBOARD_SECTION
}

function readText(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function DashboardShellView({ user, onUserUpdated, onLogout }: DashboardShellProps) {
  const { t } = useTranslation()
  const { theme, toggleTheme } = useStore((state) => ({
    theme: state.theme,
    toggleTheme: state.toggleTheme,
  }), shallow)
  const [activeSection, setActiveSection] = useState<DashboardSectionId>(getInitialSection)

  useEffect(() => {
    localStorage.setItem(DASHBOARD_SECTION_STORAGE_KEY, activeSection)
  }, [activeSection])

  const email = useMemo(() => {
    return readText(user?.email) || t('dashboard.identitySummary.unknownEmail')
  }, [t, user])

  const fullName = useMemo(() => {
    return readText(user?.full_name) || readText(user?.username) || t('dashboard.identitySummary.anonymous')
  }, [t, user])

  const userImageUrl = useMemo(
    () => toRenderableProfileImageUrl(user?.profile_image_url),
    [user?.profile_image_url]
  )

  const localizedSections = useMemo(
    () => DASHBOARD_SECTIONS.map((section) => ({
      ...section,
      title: t(section.titleKey),
      description: t(section.descriptionKey),
    })),
    [t]
  )

  const activeSectionLocalized = useMemo(
    () => localizedSections.find((section) => section.id === activeSection) ?? localizedSections[0]!,
    [activeSection, localizedSections]
  )

  const ActiveSectionIcon = activeSectionLocalized.icon

  return (
    <div className="dashboard-shell app-shell flex h-screen flex-col overflow-hidden">
      <DashboardHeader
        email={email}
        theme={theme}
        onToggleTheme={toggleTheme}
        onLogout={onLogout}
      />

      <main className="dashboard-shell__main">
        <div className="dashboard-stage">
          <DashboardSidebar
            sections={localizedSections}
            activeSection={activeSection}
            onSelectSection={setActiveSection}
            fullName={fullName}
            email={email}
            profileImageUrl={user?.profile_image_url}
          />

          <div className="dashboard-main">
            <header className="dashboard-masthead">
              <div className="dashboard-masthead__left">
                <div className="dashboard-masthead__avatar">
                  {userImageUrl ? (
                    <img
                      src={userImageUrl}
                      alt={t('dashboard.identitySummary.profileImageAlt')}
                      className="h-full w-full object-cover"
                      loading="lazy"
                      decoding="async"
                    />
                  ) : (
                    <div className="flex h-full w-full items-center justify-center text-ide-muted">
                      <UserCircle2 size={16} />
                    </div>
                  )}
                </div>

                <div className="min-w-0 flex-1">
                  <div className="flex min-w-0 items-center gap-2">
                    <span className="dashboard-masthead__section-chip">
                      <ActiveSectionIcon size={11} />
                    </span>
                    <h1 className="dashboard-masthead__title">{activeSectionLocalized.title}</h1>
                  </div>
                  <p className="dashboard-masthead__description">{activeSectionLocalized.description}</p>
                </div>
              </div>
            </header>

            <section className="dashboard-mobile-sections" aria-label={t('dashboard.sidebar.title')}>
              {localizedSections.map((section) => {
                const Icon = section.icon
                const isActive = section.id === activeSection
                return (
                  <button
                    key={section.id}
                    type="button"
                    onClick={() => setActiveSection(section.id)}
                    className={isActive ? 'dashboard-mobile-section-button dashboard-mobile-section-button--active' : 'dashboard-mobile-section-button'}
                    aria-current={isActive ? 'page' : undefined}
                  >
                    <Icon size={14} />
                    <span>{section.title}</span>
                  </button>
                )
              })}
            </section>

            <section className="dashboard-main__content">
              <DashboardMetricsProvider activeSection={activeSection}>
                <DashboardSectionRenderer
                  sectionId={activeSection}
                  user={user}
                  onUserUpdated={onUserUpdated}
                  onSelectSection={setActiveSection}
                />
              </DashboardMetricsProvider>
            </section>
          </div>
        </div>
      </main>
    </div>
  )
}

export default function DashboardShell(props: DashboardShellProps) {
  return <DashboardShellView {...props} />
}

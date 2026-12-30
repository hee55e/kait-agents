import { LogOut, Moon, Sun, Workflow } from 'lucide-react'
import { openWorkspaceInNewTab } from '../../utils/workspaceMode'
import { useTranslation } from '../../locales'

interface DashboardHeaderProps {
  email: string
  theme: 'dark' | 'light'
  onToggleTheme: () => void
  onLogout: () => void
}

export default function DashboardHeader({
  email,
  theme,
  onToggleTheme,
  onLogout,
}: DashboardHeaderProps) {
  const { t } = useTranslation()

  return (
    <header className="dashboard-topbar">
      <div className="dashboard-topbar__inner panel-surface">
        <a href="/?workspace=dashboard" className="dashboard-brand" aria-label="KAIT dashboard home">
          <span className="dashboard-brand__mark">K</span>
          <span className="dashboard-brand__title">KAIT</span>
        </a>

        <div className="dashboard-topbar__actions">
          <button
            type="button"
            className="toggle-btn"
            onClick={() => openWorkspaceInNewTab('studio')}
            title={t('dashboard.header.openStudioInNewTab')}
          >
            <Workflow size={14} />
            <span className="hidden sm:inline">{t('dashboard.header.openStudio')}</span>
          </button>

          <span className="dashboard-topbar__email hidden md:flex">{email}</span>

          <button
            onClick={onToggleTheme}
            className="btn-icon"
            title={theme === 'dark' ? t('app.header.switchToLightMode') : t('app.header.switchToDarkMode')}
          >
            {theme === 'dark' ? <Sun size={16} /> : <Moon size={16} />}
          </button>

          <button
            onClick={onLogout}
            className="btn-icon btn-icon-danger"
            title={t('app.header.logout')}
          >
            <LogOut size={16} />
          </button>
        </div>
      </div>
    </header>
  )
}

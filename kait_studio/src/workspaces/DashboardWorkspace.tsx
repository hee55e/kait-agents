import { Suspense, lazy, useCallback, useEffect, useState } from 'react'
import DashboardShell from '../components/dashboard/DashboardShell'
import { dashboardApi } from '../components/dashboard/services/dashboardApi'
import { useTranslation } from '../locales'
import { resolveStartupAuthState } from '../services/startupAuth'
import { clearStoredActiveAuthSelection } from '../stores/authAccountsStorage'
import '../styles/workspace-components.css'

const LoginPage = lazy(() => import('../components/auth/LoginPage'))

function DashboardWorkspace() {
  const { t } = useTranslation()
  const [initializing, setInitializing] = useState(true)
  const [user, setUser] = useState<Record<string, unknown> | null>(null)

  const validateSession = useCallback(async () => {
    const authState = await resolveStartupAuthState({
      readCurrentUser: () => dashboardApi.getCurrentUser(),
    })

    setUser(authState.user as Record<string, unknown> | null)
    setInitializing(false)
  }, [])

  useEffect(() => {
    validateSession()
  }, [validateSession])

  useEffect(() => {
    const root = document.documentElement
    const previousWorkspace = root.getAttribute('data-workspace')
    const previousQuality = root.getAttribute('data-quality')

    root.setAttribute('data-workspace', 'dashboard')
    root.setAttribute('data-quality', 'low')

    return () => {
      if (previousWorkspace) {
        root.setAttribute('data-workspace', previousWorkspace)
      } else {
        root.removeAttribute('data-workspace')
      }

      if (previousQuality) {
        root.setAttribute('data-quality', previousQuality)
      } else {
        root.removeAttribute('data-quality')
      }
    }
  }, [])

  useEffect(() => {
    const onAuthInvalid = () => {
      clearStoredActiveAuthSelection()
      setUser(null)
    }

    window.addEventListener('kait:auth-invalid', onAuthInvalid)
    return () => window.removeEventListener('kait:auth-invalid', onAuthInvalid)
  }, [])

  const handleLogout = useCallback(() => {
    clearStoredActiveAuthSelection()
    setUser(null)
  }, [])

  const handleLoginSuccess = useCallback(() => {
    window.location.reload()
  }, [])

  if (initializing) {
    return (
      <div className="h-screen w-screen flex items-center justify-center bg-ide-bg text-ide-muted">
        {t('common.loading')}
      </div>
    )
  }

  if (!user) {
    return (
      <Suspense fallback={<div className="h-screen w-screen flex items-center justify-center text-ide-muted">{t('common.loading')}</div>}>
        <LoginPage onLoginSuccess={handleLoginSuccess} />
      </Suspense>
    )
  }

  return (
    <DashboardShell
      user={user}
      onUserUpdated={(updated) => setUser((current) => current === user ? updated : current)}
      onLogout={handleLogout}
    />
  )
}

export default DashboardWorkspace

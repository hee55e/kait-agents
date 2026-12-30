import type { ReactNode } from 'react'
import { Fingerprint, KeyRound } from 'lucide-react'

import useTranslation from '../../../locales'
import KaitMark from '../../brand/KaitMark'
import type { AccessRoute } from './loginContent'
import { LoginUtilityBar } from './LoginUtilityBar'

interface LoginShellProps {
  fillParent?: boolean
  accessRoute: AccessRoute
  children: ReactNode
}

export function LoginShell({ fillParent = false, accessRoute, children }: LoginShellProps) {
  const { t } = useTranslation()

  return (
    <main
      className={fillParent ? 'auth-login-page auth-login-page--fill-parent' : 'auth-login-page'}
      data-access-route={accessRoute}
    >
      <a href="#auth-access-form" className="auth-skip-link">
        {t('authLogin.skipToForm')}
      </a>

      <div className="auth-canvas-backdrop" aria-hidden="true">
        <div className="auth-canvas-noise" />
      </div>

      <header className="auth-topbar" aria-label={t('authLogin.headerAria')}>
        <div className="auth-brand-lockup">
          <span className="auth-brand-mark" aria-hidden="true">
            <KaitMark className="auth-brand-mark__glyph" decorative />
          </span>
          <span className="auth-brand-copy">
            <span className="auth-brand-title">KAIT Studio</span>
            <span className="auth-brand-subtitle">{t('authLogin.brandSubtitle')}</span>
          </span>
        </div>

        <div className="auth-topbar__actions">
          <span className="auth-canvas-route">{t('authLogin.canvas.route')}</span>
          <LoginUtilityBar />
        </div>
      </header>

      <div className="auth-canvas-scale" aria-hidden="true" />
      <span className="auth-canvas-micro auth-canvas-micro--a" aria-hidden="true">X 024 / Y 118</span>
      <span className="auth-canvas-micro auth-canvas-micro--b" aria-hidden="true">FIELD / 01</span>

      <svg className="auth-worldline" viewBox="0 0 1920 1080" preserveAspectRatio="none" aria-hidden="true">
        <path className="auth-worldline__branch" d="M -40 245 C 245 245, 250 132, 505 132 S 740 275, 910 275" />
        <path className="auth-worldline__base" d="M -30 852 C 285 852, 312 706, 552 706 S 808 558, 1298 558" />
        <path className="auth-worldline__flow" d="M -30 852 C 285 852, 312 706, 552 706 S 808 558, 1298 558" />
        <path className="auth-worldline__branch" d="M 1485 550 C 1675 550, 1702 356, 1960 356" />
      </svg>

      {children}

      <footer className="auth-canvas-footer">
        <span className="auth-canvas-coordinate" aria-hidden="true">KAIT OS · {t('authLogin.canvas.secure')}</span>
        <span className="auth-route-indicator" aria-label={t('authLogin.routeIndicator.aria')}>
          {accessRoute === 'social' ? <Fingerprint size={13} strokeWidth={1.75} /> : <KeyRound size={13} strokeWidth={1.75} />}
          <span>{accessRoute === 'social' ? t('authLogin.routeIndicator.social') : t('authLogin.routeIndicator.form')}</span>
        </span>
      </footer>
    </main>
  )
}

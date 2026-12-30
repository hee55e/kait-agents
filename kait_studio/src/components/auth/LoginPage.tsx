import useTranslation from '../../locales'
import { LoginAccessForm } from './login/LoginAccessForm'
import { LoginShell } from './login/LoginShell'
import { useLoginAuthFlow } from './login/useLoginAuthFlow'
import type { LoginPageProps } from './login/loginContent'
import '../../styles/auth-login-entry.css'

function LoginPage({
  onLoginSuccess,
  fillParent = false,
  authError = null,
  onAuthErrorConsumed,
  onAuthenticated,
}: LoginPageProps) {
  const { t } = useTranslation()
  const auth = useLoginAuthFlow({
    authError,
    onAuthErrorConsumed,
    onAuthenticated,
    onLoginSuccess,
  })

  return (
    <LoginShell fillParent={fillParent} accessRoute={auth.accessRoute}>
      <section
        className="auth-canvas-stage"
        data-mode={auth.mode}
        aria-label={t('authLogin.pageAria')}
      >
        <div className="auth-field-copy">
          <div className="auth-field-index">{t('authLogin.canvas.fieldIndex')}</div>
          <h1>
            {t('authLogin.canvas.titleLead')}
            <span>{t('authLogin.canvas.titleTail')}</span>
          </h1>
          <p>{t('authLogin.canvas.copy')}</p>
          <div className="auth-field-signature" aria-hidden="true">
            <span className="auth-field-signature__glyph" />
            <span>
              {t('authLogin.canvas.signatureLead')}
              <br />
              {t('authLogin.canvas.signatureTail')}
            </span>
          </div>
        </div>

        <LoginAccessForm auth={auth} />
      </section>
    </LoginShell>
  )
}

export default LoginPage

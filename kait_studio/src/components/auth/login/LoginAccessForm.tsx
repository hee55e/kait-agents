import type { ChangeEvent, ReactNode } from 'react'
import { Eye, EyeOff, Link2, Loader2, RotateCcw, Zap } from 'lucide-react'

import useTranslation from '../../../locales'
import { AuthField } from './AuthField'
import { MODE_COPY, type AuthMode, type LoginAuthFlowState } from './loginContent'

interface LoginAccessFormProps {
  auth: LoginAuthFlowState
}

export function LoginAccessForm({ auth }: LoginAccessFormProps) {
  const { t } = useTranslation()
  const {
    mode,
    setAuthMode,
    email,
    setEmail,
    password,
    setPassword,
    fullName,
    setFullName,
    username,
    setUsername,
    showPassword,
    setShowPassword,
    loading,
    error,
    socialProviders,
    socialLoading,
    socialPendingProvider,
    hasQuickAccess,
    isBusy,
    hasSocialRoutes,
    emailInputRef,
    handleSubmit,
    handleSocialLogin,
    handleRecoverState,
    fillQuickAccessCredentials,
  } = auth
  const copy = MODE_COPY[mode]
  const emailIndex = mode === 'register' ? '03' : '01'
  const passwordIndex = mode === 'register' ? '04' : '02'

  return (
    <section
      className="auth-gateway"
      data-mode={mode}
      data-busy={isBusy ? 'true' : 'false'}
      aria-label={t('authLogin.form.aria')}
      aria-busy={isBusy}
    >
      <aside className="auth-identity-rail" aria-hidden="true">
        <span className="auth-identity-rail__code">{t('authLogin.canvas.railCode')}</span>
        <span className="auth-identity-rail__word">{t('authLogin.canvas.railWord')}</span>
        <span className="auth-identity-rail__port" />
        <span className="auth-identity-rail__index">00</span>
      </aside>

      <div className="auth-gateway-main">
        <header className="auth-object-header">
          <span className="auth-object-title">{t('authLogin.canvas.objectTitle')}</span>
          <span className="auth-object-state" aria-live="polite">
            {isBusy ? t('authLogin.canvas.routing') : t('authLogin.canvas.ready')}
          </span>
        </header>

        <form
          id="auth-access-form"
          onSubmit={handleSubmit}
          className="auth-access-panel"
          noValidate={false}
        >
          <div className="auth-mode-switch" role="tablist" aria-label={t('authLogin.form.modeSwitchAria')}>
            <ModeSwitchButton mode="login" currentMode={mode} onSelect={setAuthMode}>
              {t('authLogin.form.tabs.signIn')}
            </ModeSwitchButton>
            <ModeSwitchButton mode="register" currentMode={mode} onSelect={setAuthMode}>
              {t('authLogin.form.tabs.create')}
            </ModeSwitchButton>
          </div>

          <div className="auth-form-heading" key={mode}>
            <p className="auth-panel-eyebrow">{t(copy.eyebrowKey)}</p>
            <h1>{t(copy.titleKey)}</h1>
            <p>{t(copy.summaryKey)}</p>
          </div>

          {error ? (
            <div className="auth-alert" role="alert">
              {error}
            </div>
          ) : null}

          <div className="auth-form-fields">
            {mode === 'register' ? (
              <div className="auth-field-grid">
                <AuthField id="auth-full-name" index="01" label={t('authLogin.form.fields.name.label')} hint={t('authLogin.form.optional')}>
                  <input
                    id="auth-full-name"
                    type="text"
                    value={fullName}
                    onChange={(event: ChangeEvent<HTMLInputElement>) => setFullName(event.target.value)}
                    placeholder={t('authLogin.form.fields.name.placeholder')}
                    className="auth-input"
                    autoComplete="name"
                  />
                </AuthField>

                <AuthField id="auth-username" index="02" label={t('authLogin.form.fields.handle.label')} hint={t('authLogin.form.optional')}>
                  <input
                    id="auth-username"
                    type="text"
                    value={username}
                    onChange={(event: ChangeEvent<HTMLInputElement>) => setUsername(event.target.value)}
                    placeholder={t('authLogin.form.fields.handle.placeholder')}
                    className="auth-input"
                    autoComplete="username"
                  />
                </AuthField>
              </div>
            ) : null}

            <AuthField id="auth-email" index={emailIndex} label={t('authLogin.form.fields.email.label')}>
              <input
                id="auth-email"
                ref={emailInputRef}
                type="email"
                value={email}
                onChange={(event: ChangeEvent<HTMLInputElement>) => setEmail(event.target.value)}
                required
                placeholder={t('authLogin.form.fields.email.placeholder')}
                className="auth-input"
                autoComplete="email"
              />
            </AuthField>

            <AuthField
              id="auth-password"
              index={passwordIndex}
              label={t('authLogin.form.fields.password.label')}
              hint={mode === 'register' ? t('authLogin.form.fields.password.registerHint') : undefined}
            >
              <input
                id="auth-password"
                type={showPassword ? 'text' : 'password'}
                value={password}
                onChange={(event: ChangeEvent<HTMLInputElement>) => setPassword(event.target.value)}
                required
                minLength={mode === 'register' ? 8 : undefined}
                placeholder={t('authLogin.form.fields.password.placeholder')}
                className="auth-input auth-input--password"
                autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
              />
              <button
                type="button"
                onClick={() => setShowPassword((current) => !current)}
                className="auth-password-toggle"
                aria-label={showPassword ? t('authLogin.form.hidePassword') : t('authLogin.form.showPassword')}
              >
                {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
              </button>
            </AuthField>
          </div>

          <button type="submit" disabled={isBusy} className="auth-submit-button">
            <span>{loading ? t(copy.loadingKey) : t(copy.submitKey)}</span>
            <span className="auth-submit-button__status">
              {loading ? <Loader2 size={13} className="auth-spinner" /> : <span className="auth-submit-button__status-dot" />}
              <span>{loading ? t('authLogin.form.status.routing') : t('authLogin.form.status.current')}</span>
            </span>
          </button>

          <div className="auth-form-actions">
            <button type="button" className="auth-inline-action" onClick={handleRecoverState}>
              <RotateCcw size={13} />
              <span>{t('authLogin.form.resetForm')}</span>
            </button>

            {hasQuickAccess ? (
              <button type="button" onClick={fillQuickAccessCredentials} className="auth-inline-action">
                <Zap size={13} />
                <span>{t('authLogin.form.useQuickCredentials')}</span>
              </button>
            ) : null}
          </div>

          {hasSocialRoutes ? (
            <div className="auth-provider-section" aria-label={t('authLogin.form.socialRoutesAria')}>
              <div className="auth-provider-label">{t('authLogin.form.continueWith')}</div>
              <div className="auth-provider-list">
                {socialLoading && socialProviders.length === 0 ? (
                  <div className="auth-provider-skeleton" aria-label={t('authLogin.form.loadingSocialProviders')}>
                    <span />
                    <span />
                  </div>
                ) : (
                  socialProviders.map((provider) => {
                    const pending = socialPendingProvider === provider.provider
                    return (
                      <button
                        key={provider.provider}
                        type="button"
                        onClick={() => void handleSocialLogin(provider.provider)}
                        disabled={isBusy}
                        className="auth-provider-button"
                      >
                        {pending ? <Loader2 size={13} className="auth-spinner" /> : <Link2 size={13} />}
                        <span>
                          {pending
                            ? t('authLogin.form.socialConnecting')
                            : provider.display_name}
                        </span>
                      </button>
                    )
                  })
                )}
              </div>
            </div>
          ) : null}

          <div className="auth-panel-foot">
            <p className="auth-mode-footnote">
              <span>{t(copy.switchPromptKey)}</span>
              <button type="button" onClick={() => setAuthMode(mode === 'login' ? 'register' : 'login')}>
                {t(copy.switchActionKey)}
              </button>
            </p>
            <span className="auth-secure-status">{t('authLogin.canvas.secure')}</span>
          </div>

          <p className="auth-panel-note">{t('authLogin.form.panelNote')}</p>
        </form>
      </div>
    </section>
  )
}

function ModeSwitchButton({
  mode,
  currentMode,
  onSelect,
  children,
}: {
  mode: AuthMode
  currentMode: AuthMode
  onSelect: (mode: AuthMode) => void
  children: ReactNode
}) {
  const isActive = currentMode === mode
  return (
    <button
      type="button"
      role="tab"
      className={`auth-mode-switch__button${isActive ? ' is-active' : ''}`}
      onClick={() => onSelect(mode)}
      aria-selected={isActive}
    >
      {children}
    </button>
  )
}

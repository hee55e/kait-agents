import type { SocialAuthCallbackMessage, SocialAuthProviderInfo } from '../../../api/client'
import type { TranslationKey } from '../../../locales'

export type AuthMode = 'login' | 'register'
export type AccessRoute = 'form' | 'social'

export interface AuthState {
  token: string
  user: Record<string, unknown>
  isAuthenticated: boolean
}

export interface LoginPageProps {
  onLoginSuccess?: () => void
  fillParent?: boolean
  authError?: string | null
  onAuthErrorConsumed?: () => void
  onAuthenticated?: (auth: AuthState) => void
}

export interface ApiErrorDetail {
  msg?: string
  message?: string
  detail?: string
}

export interface ApiError {
  response?: {
    data?: {
      detail?: string | ApiErrorDetail[] | { message?: string }
    }
  }
}

export interface LoginAuthFlowState {
  mode: AuthMode
  setAuthMode: (nextMode: AuthMode) => void
  email: string
  setEmail: (email: string) => void
  password: string
  setPassword: (password: string) => void
  fullName: string
  setFullName: (fullName: string) => void
  username: string
  setUsername: (username: string) => void
  showPassword: boolean
  setShowPassword: (showPassword: boolean | ((current: boolean) => boolean)) => void
  loading: boolean
  error: string
  socialProviders: SocialAuthProviderInfo[]
  socialLoading: boolean
  socialPendingProvider: string | null
  hasQuickAccess: boolean
  isBusy: boolean
  hasSocialRoutes: boolean
  accessRoute: AccessRoute
  emailInputRef: React.RefObject<HTMLInputElement | null>
  handleSubmit: (event: React.FormEvent<HTMLFormElement>) => Promise<void>
  handleSocialLogin: (provider: string) => Promise<void>
  handleRecoverState: () => void
  fillQuickAccessCredentials: () => void
}

export const SOCIAL_CALLBACK_EVENT_TYPE: SocialAuthCallbackMessage['type'] = 'kait_social_auth_callback'
export const SOCIAL_POPUP_NAME_PREFIX = 'kait-social-login'

interface AuthModeCopy {
  eyebrowKey: TranslationKey
  titleKey: TranslationKey
  summaryKey: TranslationKey
  submitKey: TranslationKey
  loadingKey: TranslationKey
  switchPromptKey: TranslationKey
  switchActionKey: TranslationKey
}

export const MODE_COPY: Record<AuthMode, AuthModeCopy> = {
  login: {
    eyebrowKey: 'authLogin.form.modes.login.eyebrow',
    titleKey: 'authLogin.form.modes.login.title',
    summaryKey: 'authLogin.form.modes.login.summary',
    submitKey: 'authLogin.form.modes.login.submit',
    loadingKey: 'authLogin.form.modes.login.loading',
    switchPromptKey: 'authLogin.form.modes.login.switchPrompt',
    switchActionKey: 'authLogin.form.modes.login.switchAction',
  },
  register: {
    eyebrowKey: 'authLogin.form.modes.register.eyebrow',
    titleKey: 'authLogin.form.modes.register.title',
    summaryKey: 'authLogin.form.modes.register.summary',
    submitKey: 'authLogin.form.modes.register.submit',
    loadingKey: 'authLogin.form.modes.register.loading',
    switchPromptKey: 'authLogin.form.modes.register.switchPrompt',
    switchActionKey: 'authLogin.form.modes.register.switchAction',
  },
}

export function buildPopupFeatures(width = 520, height = 700): string {
  const left = Math.max(0, Math.floor((window.screen.width - width) / 2))
  const top = Math.max(0, Math.floor((window.screen.height - height) / 2))
  return `popup=yes,width=${width},height=${height},left=${left},top=${top},resizable=yes,scrollbars=yes`
}

export function formatApiError(err: ApiError, fallback: string): string {
  const detail = err?.response?.data?.detail
  if (!detail) return fallback

  if (typeof detail === 'string') return detail

  if (Array.isArray(detail)) {
    const first = detail[0]
    if (first && typeof first === 'object') {
      const message = first.msg || first.message || first.detail
      if (typeof message === 'string') return message
    }
    return 'Invalid input value.'
  }

  if (typeof detail === 'object') {
    return (detail as { message?: string }).message || 'An error occurred while processing the request.'
  }

  return fallback
}

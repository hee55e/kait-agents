import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import useTranslation from '../../../locales'

import type { SocialAuthCallbackMessage, SocialAuthProviderInfo } from '../../../api/client'
import { schedulePostPaintIdle } from '../../../utils/postPaintIdle'
import {
  buildPopupFeatures,
  formatApiError,
  SOCIAL_CALLBACK_EVENT_TYPE,
  SOCIAL_POPUP_NAME_PREFIX,
  type ApiError,
  type AuthMode,
  type AuthState,
  type LoginAuthFlowState,
} from './loginContent'

type ApiClient = typeof import('../../../api/client').default

let apiClientPromise: Promise<ApiClient> | null = null

function loadApiClient(): Promise<ApiClient> {
  apiClientPromise ??= import('../../../api/client').then((module) => module.default)
  return apiClientPromise
}

interface UseLoginAuthFlowOptions {
  authError?: string | null
  onAuthErrorConsumed?: () => void
  onAuthenticated?: (auth: AuthState) => void
  onLoginSuccess?: () => void
}

export function useLoginAuthFlow({
  authError = null,
  onAuthErrorConsumed,
  onAuthenticated,
  onLoginSuccess,
}: UseLoginAuthFlowOptions): LoginAuthFlowState {
  const { t } = useTranslation()
  const [mode, setMode] = useState<AuthMode>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [fullName, setFullName] = useState('')
  const [username, setUsername] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [socialProviders, setSocialProviders] = useState<SocialAuthProviderInfo[]>([])
  const [socialLoading, setSocialLoading] = useState(false)
  const [socialPendingProvider, setSocialPendingProvider] = useState<string | null>(null)

  const emailInputRef = useRef<HTMLInputElement | null>(null)
  const popupRef = useRef<Window | null>(null)
  const popupWatcherRef = useRef<number | null>(null)
  const pendingSocialProviderRef = useRef<string | null>(null)
  const allowedSocialCallbackOriginsRef = useRef<Set<string>>(new Set())

  const quickAccessEmail = import.meta.env.VITE_KAIT_QUICK_LOGIN_EMAIL
  const quickAccessPassword = import.meta.env.VITE_KAIT_QUICK_LOGIN_PASSWORD
  const hasQuickAccess = Boolean(quickAccessEmail && quickAccessPassword)
  const isBusy = loading || Boolean(socialPendingProvider)
  const hasSocialRoutes = socialProviders.length > 0 || socialLoading
  const accessRoute = hasSocialRoutes ? 'social' : 'form'

  useEffect(() => {
    if (!authError) return
    setError(authError)
    onAuthErrorConsumed?.()
  }, [authError, onAuthErrorConsumed])

  const clearPopupWatcher = useCallback(() => {
    if (popupWatcherRef.current !== null) {
      window.clearInterval(popupWatcherRef.current)
      popupWatcherRef.current = null
    }
  }, [])

  const closePopup = useCallback(() => {
    clearPopupWatcher()
    const popup = popupRef.current
    popupRef.current = null
    if (popup && !popup.closed) {
      popup.close()
    }
  }, [clearPopupWatcher])

  const loadSocialProviders = useCallback(async () => {
    try {
      setSocialLoading(true)
      const client = await loadApiClient()
      const providers = await client.listSocialAuthProviders()
      setSocialProviders(providers)
    } catch {
      setSocialProviders([])
    } finally {
      setSocialLoading(false)
    }
  }, [])

  useEffect(() => {
    return schedulePostPaintIdle(() => {
      void loadSocialProviders()
    })
  }, [loadSocialProviders])

  useEffect(() => {
    allowedSocialCallbackOriginsRef.current = new Set([window.location.origin])

    const resolveAllowedOrigins = async () => {
      if (window.kaitDesktop?.isElectron !== true) return
      try {
        const appInfo = await window.kaitDesktop.getAppInfo()
        const engineUrl = String(appInfo?.engineUrl || '').trim()
        if (!engineUrl) return
        const engineOrigin = new URL(engineUrl).origin
        allowedSocialCallbackOriginsRef.current.add(engineOrigin)
      } catch {
        // Keep same-origin only when the desktop bridge is unavailable.
      }
    }

    void resolveAllowedOrigins()
  }, [])

  useEffect(() => {
    const handleMessage = (event: MessageEvent<SocialAuthCallbackMessage>) => {
      if (!allowedSocialCallbackOriginsRef.current.has(event.origin)) return
      const payload = event.data
      if (!payload || typeof payload !== 'object') return
      if (payload.type !== SOCIAL_CALLBACK_EVENT_TYPE) return
      if (pendingSocialProviderRef.current && payload.provider !== pendingSocialProviderRef.current) return

      closePopup()
      pendingSocialProviderRef.current = null
      setSocialPendingProvider(null)

      const finalizeSocialLogin = async () => {
        if (payload.status !== 'success') {
          setError(payload.message || t('authLogin.errors.socialSignInFailed'))
          return
        }

        const token = String(payload.access_token || '').trim()
        if (!token) {
          setError(t('authLogin.errors.socialTokenMissing'))
          return
        }

        localStorage.setItem('kait_token', token)
        const client = await loadApiClient()
        const user = await client.getCurrentUser()
        onAuthenticated?.({
          token,
          user: user as unknown as Record<string, unknown>,
          isAuthenticated: true,
        })
        onLoginSuccess?.()
      }

      void finalizeSocialLogin().catch((err: unknown) => {
        const message = err instanceof Error ? err.message : t('authLogin.errors.socialCompleteFailed')
        setError(message)
      })
    }

    window.addEventListener('message', handleMessage)
    return () => {
      window.removeEventListener('message', handleMessage)
      closePopup()
    }
  }, [closePopup, onAuthenticated, onLoginSuccess, t])

  const setAuthMode = useCallback((nextMode: AuthMode) => {
    setError('')
    setMode(nextMode)
  }, [])

  const focusIdentityField = useCallback(() => {
    emailInputRef.current?.focus()
  }, [])

  const handleRecoverState = useCallback(() => {
    setError('')
    setMode('login')
    setShowPassword(false)
    focusIdentityField()
  }, [focusIdentityField])

  const handleSubmit = useCallback(
    async (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault()
      setError('')
      setLoading(true)
      onAuthErrorConsumed?.()

      try {
        const client = await loadApiClient()
        if (mode === 'register') {
          await client.register({
            email,
            password,
            full_name: fullName || null,
            username: username || undefined,
          })
        }

        const data = await client.login(email, password)
        const token = data.access_token

        localStorage.setItem('kait_token', token)

        const user = await client.getCurrentUser()

        onAuthenticated?.({
          token,
          user: user as unknown as Record<string, unknown>,
          isAuthenticated: true,
        })

        onLoginSuccess?.()
      } catch (err) {
        setError(formatApiError(err as ApiError, mode === 'register' ? t('authLogin.errors.createAccessFailed') : t('authLogin.errors.initializeSessionFailed')))
      } finally {
        setLoading(false)
      }
    },
    [email, fullName, mode, onAuthErrorConsumed, onAuthenticated, onLoginSuccess, password, t, username]
  )

  const handleSocialLogin = useCallback(
    async (provider: string) => {
      setError('')
      onAuthErrorConsumed?.()
      setSocialPendingProvider(provider)

      try {
        const client = await loadApiClient()
        const start = await client.startSocialAuthLogin(provider, {
          source: 'studio_login_page',
        })

        const popup = window.open(
          start.authorization_url,
          `${SOCIAL_POPUP_NAME_PREFIX}-${provider}`,
          buildPopupFeatures()
        )

        if (!popup) {
          throw new Error(t('authLogin.errors.popupBlocked'))
        }

        popupRef.current = popup
        pendingSocialProviderRef.current = provider
        popup.focus()

        clearPopupWatcher()
        popupWatcherRef.current = window.setInterval(() => {
          const activePopup = popupRef.current
          if (!activePopup || activePopup.closed) {
            clearPopupWatcher()
            popupRef.current = null
            if (pendingSocialProviderRef.current) {
              pendingSocialProviderRef.current = null
              setSocialPendingProvider(null)
              setError(t('authLogin.errors.oauthPopupClosed'))
            }
          }
        }, 500)
      } catch (err: unknown) {
        pendingSocialProviderRef.current = null
        setSocialPendingProvider(null)
        const message = formatApiError(err as ApiError, t('authLogin.errors.socialStartFailed', { provider }))
        setError(message)
      }
    },
    [clearPopupWatcher, onAuthErrorConsumed, t]
  )

  const fillQuickAccessCredentials = useCallback(() => {
    setEmail(String(quickAccessEmail))
    setPassword(String(quickAccessPassword))
    setMode('login')
    focusIdentityField()
  }, [focusIdentityField, quickAccessEmail, quickAccessPassword])

  return {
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
    accessRoute,
    emailInputRef,
    handleSubmit,
    handleSocialLogin,
    handleRecoverState,
    fillQuickAccessCredentials,
  }
}

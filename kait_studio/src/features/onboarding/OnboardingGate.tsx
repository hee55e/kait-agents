import { Suspense, lazy, useEffect, useMemo, useState, type ReactNode } from 'react'

import { isAxiosError } from 'axios'
import { AlertTriangle, Loader2, RefreshCw } from 'lucide-react'
import useStore from '../../stores/useStore'
import type { OnboardingResourceState, OnboardingStorageState } from './onboarding.contract'
import { readOnboardingStorage, writeOnboardingStorage } from './onboardingStorage'
import { DirectApprovalRequired, onboardingJourney, resetOnboardingJourney, type DirectApprovalRequest } from './onboardingApproval'
import OnboardingApprovalReview from './OnboardingApprovalReview'
import { translate, useLocaleStore, useTranslation } from '../../locales'

const OnboardingWorkspace = lazy(() => import('./OnboardingWorkspace'))
const StudioSignupFlow = lazy(() => import('./StudioSignupFlow'))

interface OnboardingGateProps {
  children: ReactNode
}

function getUserAccountKey(authUser: Record<string, unknown> | null, accountId: string | null | undefined): string | null {
  if (accountId) return accountId
  const candidates = [authUser?.user_id, authUser?.id, authUser?.email, authUser?.username]
  for (const candidate of candidates) {
    if (typeof candidate === 'string' && candidate.trim()) return candidate.trim()
  }
  return null
}

function shouldForceOnboarding(): boolean {
  if (typeof window === 'undefined') return false
  try {
    return new URLSearchParams(window.location.search).get('onboarding') === '1'
  } catch {
    return false
  }
}

function isOnboardingDismissed(storageState: OnboardingStorageState | null): boolean {
  return storageState?.status === 'completed' || storageState?.status === 'skipped'
}

type GateResources = OnboardingResourceState | { shouldShow: true; reason: 'first_run' }

function OnboardingLoadingFrame({ legacy = false }: { legacy?: boolean }) {
  const { t } = useTranslation()
  return (
    <div className="flex h-full min-h-[100dvh] w-full items-center justify-center bg-ide-bg text-ide-muted">
      <div className="flex items-center gap-3 rounded-2xl bg-ide-panel px-4 py-3 text-sm">
        <Loader2 size={16} className="loading-spinner text-ide-accent" />
        {legacy ? t('onboardingGate.loadingRuntime') : t('onboardingGate.loadingStudio')}
      </div>
    </div>
  )
}

export default function OnboardingGate({ children }: OnboardingGateProps) {
  const { t } = useTranslation()
  const auth = useStore((state) => state.auth)
  const accountKey = useMemo(() => getUserAccountKey(auth.user, auth.accountId), [auth.user, auth.accountId])
  const forceOnboarding = shouldForceOnboarding()
  const initialStorage = useMemo(() => readOnboardingStorage(accountKey), [accountKey, forceOnboarding])
  const storedDismissed = !forceOnboarding && isOnboardingDismissed(initialStorage)
  const unfinished = initialStorage?.status === 'in_progress' || forceOnboarding ? initialStorage?.workflow : undefined
  const legacyWorkflow = Boolean(unfinished && !unfinished.sample && !unfinished.signup)
  const dismissalOwnerKey = accountKey || 'anonymous'
  const boundaryOwnerKey = `${dismissalOwnerKey}:${forceOnboarding ? 'forced' : 'default'}`
  const [resourceState, setResourceState] = useState<GateResources | null>(null)
  const [loading, setLoading] = useState(!storedDismissed)
  const [dismissedBoundaryKey, setDismissedBoundaryKey] = useState<string | null>(
    storedDismissed ? boundaryOwnerKey : null,
  )
  const [resolvedBoundaryOwnerKey, setResolvedBoundaryOwnerKey] = useState(boundaryOwnerKey)
  const [preflightError, setPreflightError] = useState<string | null>(null)
  const [approval, setApproval] = useState<DirectApprovalRequest | null>(null)
  const [reloadToken, setReloadToken] = useState(0)
  // A forced visit ignores prior durable dismissal, not the explicit decision
  // made in this visit. Otherwise Skip writes storage but keeps the gate mounted.
  const bypassOnboarding = storedDismissed || dismissedBoundaryKey === boundaryOwnerKey
  const boundaryStateIsCurrent = resolvedBoundaryOwnerKey === boundaryOwnerKey

  useEffect(() => {
    setResolvedBoundaryOwnerKey(boundaryOwnerKey)
    setApproval(null)
    if (storedDismissed && !forceOnboarding) {
      setDismissedBoundaryKey(boundaryOwnerKey)
      setLoading(false)
      setPreflightError(null)
      setResourceState(null)
      return
    }

    let cancelled = false
    setDismissedBoundaryKey(null)
    setLoading(true)
    setPreflightError(null)
    setResourceState(null)

    import('./onboardingApi')
      .then(async ({ loadOnboardingResources, loadProjectResearchResources }): Promise<GateResources | null> => {
        if (cancelled) return null
        return legacyWorkflow ? loadOnboardingResources(false, onboardingJourney(accountKey))
          : loadProjectResearchResources(forceOnboarding || Boolean(unfinished))
      })
      .then((nextState) => {
        if (cancelled) return
        if (!nextState || (nextState.reason === 'complete' && !forceOnboarding && !unfinished)) {
          writeOnboardingStorage(accountKey, 'completed')
        }
        if (!nextState) return
        setResourceState(forceOnboarding || unfinished ? { ...nextState, shouldShow: true, reason: 'first_run' } : nextState)
      })
      .catch((error: unknown) => {
        if (cancelled) return
        setResourceState(null)
        if (legacyWorkflow && error instanceof DirectApprovalRequired) {
          setApproval(error.request)
          return
        }
        const detail: unknown = isAxiosError(error) ? error.response?.data?.detail : null
        setPreflightError(typeof detail === 'string' && detail.trim()
          ? detail
          : error instanceof Error ? error.message : translate('onboardingGate.checkFailed', useLocaleStore.getState().locale))
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [accountKey, boundaryOwnerKey, dismissalOwnerKey, forceOnboarding, reloadToken, storedDismissed, legacyWorkflow, unfinished])

  const handleComplete = () => {
    writeOnboardingStorage(accountKey, 'completed')
    setDismissedBoundaryKey(boundaryOwnerKey)
    setResourceState(null)
  }

  const handleSkip = () => {
    writeOnboardingStorage(accountKey, 'skipped', readOnboardingStorage(accountKey)?.workflow)
    setDismissedBoundaryKey(boundaryOwnerKey)
    setResourceState(null)
  }

  if (!boundaryStateIsCurrent) {
    return <OnboardingLoadingFrame />
  }

  if (bypassOnboarding) {
    return <>{children}</>
  }

  if (approval) {
    return <OnboardingApprovalReview key={`${boundaryOwnerKey}:${approval.request_id}`} request={approval}
      onResolved={() => { setApproval(null); setReloadToken((value) => value + 1) }}
      onBack={() => { setApproval(null); setPreflightError(t('onboardingGate.approvalIncomplete')) }} />
  }

  if (loading && !resourceState) {
    return <OnboardingLoadingFrame legacy={legacyWorkflow} />
  }

  if (preflightError) {
    return (
      <div className="flex min-h-[100dvh] w-full items-center justify-center bg-ide-bg px-5 text-ide-text">
        <section className="w-full max-w-xl rounded-[2rem] bg-ide-panel p-8">
          <AlertTriangle size={24} className="mb-5 text-amber-400" />
          <p className="mb-2 text-xs font-semibold uppercase tracking-[0.18em] text-ide-muted">{t('onboardingGate.blockedEyebrow')}</p>
          <h1 className="mb-3 text-2xl font-semibold">{legacyWorkflow ? t('onboardingGate.blockedLegacyTitle') : t('onboardingGate.blockedTitle')}</h1>
          <p className="mb-6 text-sm leading-6 text-ide-muted">{preflightError}</p>
          <div className="flex flex-wrap gap-3">
            <button className="rounded-xl bg-ide-accent px-4 py-2 text-sm font-semibold text-[color:var(--on-accent-fill)]" type="button" onClick={() => setReloadToken((value) => value + 1)}>
              <RefreshCw size={15} className="mr-2 inline" /> {legacyWorkflow ? t('onboardingGate.retryLegacy') : t('onboardingGate.retry')}
            </button>
            {legacyWorkflow && <button className="px-4 py-2 text-sm" type="button" onClick={() => { resetOnboardingJourney(accountKey); setReloadToken((value) => value + 1) }}>{t('onboardingGate.startNewPreflight')}</button>}
            <button className="rounded-xl bg-ide-bg px-4 py-2 text-sm font-semibold" type="button" onClick={handleSkip}>{t('onboardingGate.enterStudio')}</button>
          </div>
        </section>
      </div>
    )
  }

  if (resourceState?.shouldShow) {
    const props = { accountKey, onComplete: handleComplete, onSkip: handleSkip }
    return (
      <Suspense fallback={<OnboardingLoadingFrame legacy={legacyWorkflow} />}>
        {'preflight' in resourceState
          ? <OnboardingWorkspace key={boundaryOwnerKey} {...props} initialResources={resourceState} />
          : <StudioSignupFlow key={boundaryOwnerKey} {...props} />}
      </Suspense>
    )
  }

  return <>{children}</>
}

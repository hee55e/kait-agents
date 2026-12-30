import { useEffect, useRef, useState } from 'react'
import { useTranslation } from '../../locales'
import KaitMark from '../../components/brand/KaitMark'
import useStore from '../../stores/useStore'
import type { CognitivePipeline } from '../../stores/graphStore'
import type { ActivatedOnboardingResources, OnboardingStoredWorkflow } from './onboarding.contract'
import {
  activateProvisionedAI, createOnboardingIdempotencyKey, provisionProjectResearchAI, workflowIsVerified,
} from './onboardingApi'
import { DirectApprovalRequired, type DirectApprovalRequest } from './onboardingApproval'
import OnboardingApprovalReview from './OnboardingApprovalReview'
import { readOnboardingStorage, writeOnboardingStorage } from './onboardingStorage'
import { PROJECT_RESEARCH_ROLE, PROJECT_RESEARCH_SOURCES, readProjectResearchResult, type ProjectResearchResult } from './projectResearchSample'
import { loadSampleModels, loadSampleProviders, type SampleProvider } from './projectResearchSetup'
import './OnboardingWorkspace.css'

interface Props {
  accountKey: string | null
  onComplete: () => void
  onSkip: () => void
  onBack?: () => void
}

export default function ProjectResearchOnboarding({ accountKey, onComplete, onSkip, onBack }: Props) {
  const { t } = useTranslation()
  const [attempt, setAttempt] = useState(() => {
    const saved = readOnboardingStorage(accountKey)
    return saved?.workflow?.sample?.version === 1 ? saved.workflow : null
  })
  const [providers, setProviders] = useState<SampleProvider[]>([])
  const [providerId, setProviderId] = useState('')
  const [models, setModels] = useState<Awaited<ReturnType<typeof loadSampleModels>>>([])
  const [modelId, setModelId] = useState('')
  const [approval, setApproval] = useState<DirectApprovalRequest | null>(null)
  const [busy, setBusy] = useState<'setup' | 'run' | null>(null)
  const busyRef = useRef(false)
  const [error, setError] = useState<string | null>(null)
  const [activated, setActivated] = useState<ActivatedOnboardingResources | null>(null)
  const [result, setResult] = useState<ProjectResearchResult | null>(null)
  const mounted = useRef(false)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])

  const selectedProvider = providers.find((provider) => provider.id === providerId)
  const ready = selectedProvider?.connected === true && models.some((model) => model.id === modelId)
  const authMode = selectedProvider?.authMode
  const authLabel = selectedProvider?.authLabel
  const openProviderSettings = () => useStore.getState().openUserSettings({ initialTab: 'providers' })

  async function refresh(requestedProvider?: string) {
    if (busyRef.current || attempt) return
    busyRef.current = true
    setBusy('setup')
    setError(null)
    setModels([])
    const preferredModel = requestedProvider && requestedProvider !== providerId ? '' : modelId
    setModelId('')
    try {
      const next = await loadSampleProviders()
      if (!mounted.current) return
      const selected = next.find(({ id }) => id === (requestedProvider ?? providerId))
        ?? next.find(({ connected }) => connected) ?? next[0]
      setProviders(next)
      setProviderId(selected?.id ?? '')
      if (!selected?.connected) return
      const nextModels = await loadSampleModels(selected)
      if (!mounted.current) return
      setModels(nextModels)
      setModelId(nextModels.find(({ id }) => id === preferredModel)?.id ?? nextModels[0]?.id ?? '')
    } catch (caught) {
      if (!mounted.current) return
      setError(caught instanceof Error ? caught.message : t('projectResearch.errorCheckConnection'))
    } finally {
      busyRef.current = false
      if (mounted.current) setBusy(null)
    }
  }

  async function run(saved = attempt) {
    if (busyRef.current || activated || (!saved && !ready)) return
    const current: OnboardingStoredWorkflow = saved ?? {
      idempotencyKey: createOnboardingIdempotencyKey(accountKey, 'project-research-v1'),
      sample: { version: 1, providerId, modelId, authMode },
    }
    if (!current.sample) return
    busyRef.current = true
    setBusy('run')
    setError(null)
    setAttempt(current)
    writeOnboardingStorage(accountKey, 'in_progress', current)
    try {
      const receipt = await provisionProjectResearchAI({ ...current.sample, idempotencyKey: current.idempotencyKey, requestDigest: current.requestDigest })
      if (!mounted.current) return
      if (receipt.idempotency_key !== current.idempotencyKey || !receipt.request_digest) throw new Error(t('projectResearch.errorReceiptMismatch'))
      const next = { ...current, requestDigest: receipt.request_digest, aiInstanceId: receipt.receipt?.ai_instance_id, processorId: receipt.receipt?.processor_id }
      setAttempt(next)
      writeOnboardingStorage(accountKey, 'in_progress', next)
      const research = workflowIsVerified(receipt) ? readProjectResearchResult(receipt) : null
      if (receipt.mutation_state === 'applied' && next.aiInstanceId) {
        const resources = await activateProvisionedAI(receipt)
        if (!mounted.current) return
        setActivated(resources)
        setResult(research)
      }
      if (!research) setError(receipt.failure?.message ?? t('projectResearch.errorNoBrief'))
    } catch (caught) {
      if (!mounted.current) return
      if (caught instanceof DirectApprovalRequired) setApproval(caught.request)
      else setError(caught instanceof Error ? caught.message : t('projectResearch.errorRecover'))
    } finally {
      busyRef.current = false
      if (mounted.current) setBusy(null)
    }
  }

  function openEditor() {
    if (!activated || !attempt?.aiInstanceId) return
    const studio = useStore.getState()
    studio.setAiInstances(activated.aiInstances)
    studio.setProcessors(activated.processors)
    studio.setCurrentAI(activated.ai)
    studio.loadGraph((activated.ai.cognitive_pipeline as CognitivePipeline | null | undefined) ?? null)
    studio.openAIInstanceEditor(attempt.aiInstanceId)
    if (result) onComplete()
    else onSkip()
  }

  if (approval) return <OnboardingApprovalReview key={approval.request_id} request={approval}
    onResolved={() => { setApproval(null); void run() }}
    onBack={(request) => {
      setApproval(null)
      if (['rejected', 'cancelled', 'expired'].includes(request.status)) {
        setAttempt(null)
        writeOnboardingStorage(accountKey, 'in_progress')
      }
    }} />

  return (
    <div className="activation-screen">
      <main className="activation-shell !grid-rows-[auto_1fr]">
        <header className="activation-header">
          <div className="activation-brand">
            <span className="activation-brand__mark"><KaitMark decorative /></span>
            <div><p>{t('projectResearch.kicker')}</p><h1>{t('projectResearch.title')}</h1><p>{t('projectResearch.subtitle')}</p></div>
          </div>
          {onBack && !attempt && <button type="button" className="activation-quiet-button" onClick={onBack} disabled={Boolean(busy)}>{t('signupOnboarding.back')}</button>}
          <button type="button" className="activation-quiet-button" onClick={onSkip} disabled={Boolean(busy)}>{t('projectResearch.skipSample')}</button>
        </header>
        <section className="activation-stage space-y-6">
          <section aria-labelledby="sample-model-heading" className="space-y-3">
            <h2 id="sample-model-heading" className="!max-w-none !text-xl !leading-snug !tracking-normal">{t('projectResearch.step1Title')}</h2>
            {attempt ? <p>{t('projectResearch.savedSelection', { providerId: attempt.sample?.providerId ?? '', modelId: attempt.sample?.modelId ?? '' })}</p> : <>
              <p>{authLabel ? t('projectResearch.chooseModelLeadAuth', { authLabel }) : t('projectResearch.chooseModelLead')}</p>
              <div className="activation-actions">
                <button type="button" className="activation-secondary" onClick={openProviderSettings} disabled={Boolean(busy)}>{t('projectResearch.openProviders')}</button>
                <button type="button" className="activation-secondary" onClick={() => void refresh()} disabled={Boolean(busy)}>{providers.length ? t('projectResearch.checkConnection') : t('projectResearch.chooseModel')}</button>
              </div>
              {providers.length > 0 && <div className="grid min-w-0 gap-3 sm:grid-cols-2">
                <label className="grid min-w-0 gap-1 text-sm">{t('projectResearch.provider')}<select className="min-w-0 rounded-lg bg-ide-bg p-2" value={providerId} disabled={Boolean(busy)} onChange={(event) => void refresh(event.target.value)}>
                  {providers.map((item) => <option key={item.id} value={item.id}>{item.connected ? t('projectResearch.connectedOption', { name: item.name }) : item.name}</option>)}
                </select></label>
                <label className="grid min-w-0 gap-1 text-sm">{t('projectResearch.model')}<select className="min-w-0 rounded-lg bg-ide-bg p-2" value={modelId} disabled={Boolean(busy) || !models.length} onChange={(event) => setModelId(event.target.value)}>
                  {!models.length && <option value="">{t('projectResearch.noModelSelected')}</option>}
                  {models.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
                </select></label>
              </div>}
              <p role="status">{busy === 'setup' ? t('projectResearch.statusChecking') : ready ? t('projectResearch.statusReady') : t('projectResearch.statusNeedModel')}</p>
            </>}
          </section>
          <section aria-labelledby="sample-run-heading" className="space-y-3">
            <h2 id="sample-run-heading" className="!max-w-none !text-xl !leading-snug !tracking-normal">{t('projectResearch.step2Title')}</h2>
            <p>{t('projectResearch.step2Body', { roleName: PROJECT_RESEARCH_ROLE.defaultName })}</p>
            <details><summary>{t('projectResearch.sourcesSummary')}</summary>
              <dl className="mt-3 space-y-2">{PROJECT_RESEARCH_SOURCES.map(({ name, content }) => <div key={name}><dt className="font-semibold">{name}</dt><dd>{content}</dd></div>)}</dl>
            </details>
            {!activated && <button type="button" className="activation-primary" disabled={Boolean(busy) || (!attempt && !ready)} onClick={() => void run()}>{attempt ? t('projectResearch.checkSavedRequest') : t('projectResearch.createAndRun')}</button>}
            {busy === 'run' && <p role="status">{t('projectResearch.waitingRun')}</p>}
            {error && <p role="alert" className="activation-inline-error">{error}</p>}
          </section>
          {activated && <section aria-labelledby="sample-result-heading" className="space-y-3">
            <h2 id="sample-result-heading" className="!max-w-none !text-xl !leading-snug !tracking-normal">{result ? t('projectResearch.resultTitle') : t('projectResearch.resultFailedTitle')}</h2>
            {result && <>
              <p><strong>{t('projectResearch.resultHeadline', { proposedDate: result.proposedDate })}</strong> {t('projectResearch.resultDetail', { sessionsCompleted: result.sessionsCompleted, sessionsRequired: result.sessionsRequired, heldDate: result.heldDate })}</p>
              <p><strong>{t('projectResearch.resultNextStep')}</strong> {result.nextStep}</p>
              <p>{t('projectResearch.resultSources', { sources: result.sources.join(', ') })}</p>
            </>}
            <p>{t('projectResearch.resultEditorNote')}</p>
            <button type="button" className="activation-primary" onClick={openEditor}>{t('projectResearch.openEditor')}</button>
          </section>}
        </section>
      </main>
    </div>
  )
}

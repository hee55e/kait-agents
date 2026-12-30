import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { extractMessageText } from '../../components/chat/utils/messageText'
import { useTranslation } from '../../locales'
import useStore from '../../stores/useStore'
import type { CognitivePipeline } from '../../stores/graphStore'
import StudioSignup from './StudioSignup'
import { SignupFrame } from './SignupFrame'
import { loadSignupEffort, loadSignupModels, type SignupConnection } from './studioSignupSources'
import { applyExplicitSignup, planExplicitSignup, loadCreatedAI, activateProvisionedAI, createOnboardingIdempotencyKey, provisionStudioSignup, workflowIsVerified } from './onboardingApi'
import { DirectApprovalRequired, type DirectApprovalRequest } from './onboardingApproval'
import OnboardingApprovalReview from './OnboardingApprovalReview'
import { readOnboardingStorage, writeOnboardingStorage } from './onboardingStorage'
import type { ActivatedOnboardingResources, AIManagerWorkflowReceipt, OnboardingStoredWorkflow, SignupSelection } from './onboarding.contract'

const Sample = lazy(() => import('./ProjectResearchOnboarding'))
type FlowProps = { accountKey: string | null; onComplete: () => void; onSkip: () => void }

export default function StudioSignupFlow(props: FlowProps) {
  const { t } = useTranslation()
  const [saved] = useState(() => readOnboardingStorage(props.accountKey)?.workflow)
  const [sample, setSample] = useState(Boolean(saved?.sample))
  const [selection, setSelection] = useState<SignupSelection | null>(null)
  const [recovering, setRecovering] = useState(Boolean(saved?.signup))
  const selectionBase = () => ({ version: 1 as const, name: t('signupOnboarding.aiName'), purpose: t('signupOnboarding.aiPurpose'), description: t('signupOnboarding.aiDescription') })
  if (sample) return <Suspense fallback={<SignupFrame title={t('signupOnboarding.start')} step={1}>{t('signupOnboarding.checking')}</SignupFrame>}>
    <Sample {...props} onBack={() => setSample(false)} />
  </Suspense>
  if (recovering && saved?.signup) return <SignupValidate {...props} selection={saved.signup} saved={saved} onReset={() => setRecovering(false)} />
  return <><div hidden={Boolean(selection)}>
    <StudioSignup accountKey={props.accountKey} onExplicit={(runtime, modelId) => setSelection({
      ...selectionBase(), runtime, modelId, providerId: runtime.kind === 'siwc' ? 'openai-siwc' : 'custom',
      authMode: runtime.kind === 'siwc' ? 'siwc' : 'managed',
    })} onSkip={props.onSkip} onSample={() => setSample(true)} renderNext={(connection, back) =>
      <SignupModels connection={connection} onBack={back} onSkip={props.onSkip} onNext={setSelection} active={!selection} />
    } />
  </div>{selection && <SignupValidate {...props} selection={selection} onReset={() => setSelection(null)}
    onBack={() => setSelection(null)} />}</>
}

function SignupModels({ connection, onBack, onNext, onSkip, active }: { connection: SignupConnection; onBack: () => void; onSkip: () => void; onNext: (selection: SignupSelection) => void; active: boolean }) {
  const { t } = useTranslation()
  const [catalog, setCatalog] = useState<Awaited<ReturnType<typeof loadSignupModels>> | null>(null)
  const [model, setModel] = useState('')
  const [effort, setEffort] = useState('')
  const [options, setOptions] = useState<{ model: string; values: string[] } | null>(null)
  const [error, setError] = useState<'catalog' | 'details' | null>(null)
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    let current = true
    void loadSignupModels(connection).then(data => {
      if (!current) return
      setCatalog(data)
      setModel(data.recommended)
    }, () => { if (current) setError('catalog') })
    return () => { current = false }
  }, [connection, retry])
  useEffect(() => {
    if (!model) return
    let current = true
    void loadSignupEffort(connection, model).then(values => { if (current) setOptions({ model, values }) }, () => { if (current) setError('details') })
    return () => { current = false }
  }, [connection, model, retry])
  const selectedOptions = options?.model === model ? options.values : []
  const canProceed = Boolean(model) && (options?.model === model || error === 'details')
  const exact = catalog?.rows.find(row => row.id === model)
  return <SignupFrame title={t('signupOnboarding.modelTitle')} step={3} onBack={onBack}>
    <p className="studio-signup__lead">{t('signupOnboarding.modelBody')}</p>
    <p className="studio-signup__status">{connection.name} · {connection.authLabel}</p>
    {catalog?.rows.length ? <fieldset className="studio-signup__rows"><legend>{t('signupOnboarding.model')}</legend>
      {catalog.rows.map(row => <label key={row.id} className="studio-signup__model"><input type="radio" name="studio-signup-model" value={row.id} checked={model === row.id} onChange={() => { setError(null); setModel(row.id); setEffort(''); setOptions(null) }} />
        <span><strong>{row.name}</strong>{row.name !== row.id && <small>{row.id}</small>}</span>
        {catalog.recommended === row.id && <small>{t('signupOnboarding.recommended')}</small>}
      </label>)}
    </fieldset> : !error && <p role="status" className="studio-signup__status">{t(catalog ? 'signupOnboarding.modelsMissing' : 'signupOnboarding.modelsLoading')}</p>}
    {exact && <p className="studio-signup__status" aria-live="polite"><strong>{t('signupOnboarding.model')}:</strong> {exact.id}{effort ? ` · ${effort}` : ''}</p>}
    {selectedOptions.length > 0 && <details>
      <summary>{t('signupOnboarding.effort')} · {effort || t('signupOnboarding.effortDefault')}</summary>
      <label className="studio-signup__effort">{t('signupOnboarding.effort')}
        <select value={effort} onChange={event => setEffort(event.target.value)}><option value="">{t('signupOnboarding.effortDefault')}</option>{selectedOptions.map(value => <option key={value}>{value}</option>)}</select>
      </label>
    </details>}
    {error && <div><p className="studio-signup__error" role="alert">{t('signupOnboarding.modelsError')}</p><button type="button" className="studio-signup__quiet" onClick={() => { setError(null); setOptions(null); setEffort(''); setRetry(value => value + 1) }}>{t('signupOnboarding.retry')}</button></div>}
    <div className="studio-signup__choices studio-signup__step-actions">
      <button type="button" className="studio-signup__primary" disabled={!active || !canProceed} onClick={() => onNext({ version: 1, name: t('signupOnboarding.aiName'), purpose: t('signupOnboarding.aiPurpose'), description: t('signupOnboarding.aiDescription'), providerId: connection.provider, authMode: connection.authMode, modelId: model, ...(selectedOptions.includes(effort) ? { effort } : {}) })}>{t('signupOnboarding.next')}</button>
      <button type="button" className="studio-signup__quiet studio-signup__later" onClick={onSkip}>{t('signupOnboarding.later')}</button>
    </div>
  </SignupFrame>
}

export function firstVerifiedResult(receipt: AIManagerWorkflowReceipt): string | null {
  if (!workflowIsVerified(receipt)) return null
  const check = receipt.verification?.checks.find(item => item.kind === 'smoke' && item.name === 'studio_first_result')
  const test = check?.test as { status?: string; terminal?: boolean; admission?: string; output_summary?: unknown } | undefined
  if (check?.status !== 'passed' || test?.status !== 'completed' || test.terminal !== true || test.admission !== 'accepted' || typeof test.output_summary !== 'string') return null
  return visibleResultText(test.output_summary)
}

function visibleResultText(summary: string): string | null {
  function read(value: unknown, depth = 0): string {
    if (depth > 3) return ''
    if (typeof value === 'string') {
      const text = value.trim()
      if (!['{', '[', '"'].includes(text[0] ?? '')) return text
      try { return read(JSON.parse(text), depth + 1) }
      catch { return '' } // A truncated structured projection must not leak other fields.
    }
    if (Array.isArray(value)) {
      return extractMessageText({ content: value.filter(part => part && typeof part === 'object' && part.type === 'text') }).trim()
    }
    if (value && typeof value === 'object' && 'message' in value) return read(value.message, depth + 1)
    return ''
  }
  return read(summary) || null
}

function SignupValidate({ selection, saved, accountKey, onComplete, onSkip, onReset, onBack }: FlowProps & { selection: SignupSelection; saved?: OnboardingStoredWorkflow; onReset: () => void; onBack?: () => void }) {
  const { t } = useTranslation()
  const [attempt, setAttempt] = useState(saved)
  const [approval, setApproval] = useState<DirectApprovalRequest | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<'verifyFailed' | 'requestFailed' | null>(null)
  const [activated, setActivated] = useState<Omit<ActivatedOnboardingResources, 'workflow'> | null>(null)
  const [result, setResult] = useState<string | null>(null)
  const running = useRef(false)
  const mounted = useRef(false)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])

  const explicit = selection.runtime
  const legacyChatGPT = !explicit && (selection.providerId === 'openai-codex' || (selection.providerId === 'openai' && selection.authMode !== 'api_key'))
  const stage = explicit ? (attempt?.plan ? 'apply' : 'plan') : 'provision'

  async function run() {
    if (running.current || activated) return
    running.current = true
    const request = attempt ?? { idempotencyKey: createOnboardingIdempotencyKey(accountKey, 'studio-signup'), signup: selection }
    setAttempt(request)
    writeOnboardingStorage(accountKey, 'in_progress', request)
    setBusy(true)
    setError(null)
    try {
      if (explicit) {
        if (!request.plan) {
          const plan = await planExplicitSignup(selection, request.idempotencyKey)
          if (!mounted.current) return
          const persisted = { ...request, plan }
          writeOnboardingStorage(accountKey, 'in_progress', persisted)
          setAttempt(persisted)
          return // Planning or recovery never submits apply; the Owner reviews first.
        }
        const receipt = await applyExplicitSignup(request.plan, request.idempotencyKey)
        if (!mounted.current || !receipt.ai_instance_id) return
        const persisted = { ...request, aiInstanceId: receipt.ai_instance_id, processorId: receipt.processor_id }
        writeOnboardingStorage(accountKey, 'in_progress', persisted)
        setAttempt(persisted)
        const resources = await loadCreatedAI(receipt.ai_instance_id)
        if (mounted.current) setActivated(resources)
        return
      }
      const receipt = await provisionStudioSignup(selection, request.idempotencyKey, request.requestDigest)
      if (!mounted.current) return
      if (receipt.idempotency_key !== request.idempotencyKey || !receipt.request_digest || (request.requestDigest && receipt.request_digest !== request.requestDigest)) throw new Error('Receipt mismatch')
      const persisted = { ...request, requestDigest: receipt.request_digest, aiInstanceId: receipt.receipt?.ai_instance_id, processorId: receipt.receipt?.processor_id }
      writeOnboardingStorage(accountKey, 'in_progress', persisted)
      setAttempt(persisted)
      const output = firstVerifiedResult(receipt)
      if (receipt.mutation_state === 'applied' && persisted.aiInstanceId) {
        const resources = await activateProvisionedAI(receipt)
        if (!mounted.current) return
        setActivated(resources)
        setResult(output)
      }
      if (!output) setError('verifyFailed')
    } catch (cause) {
      if (!mounted.current) return
      if (cause instanceof DirectApprovalRequired) setApproval(cause.request)
      else setError('requestFailed')
    } finally {
      running.current = false
      if (mounted.current) setBusy(false)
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
    onBack={request => {
      setApproval(null)
      if (['rejected', 'cancelled', 'expired'].includes(request.status)) {
        writeOnboardingStorage(accountKey, 'in_progress')
        onReset()
      }
    }} />
  const title = explicit && activated ? 'signupProvider.createdTitle' : result ? 'signupOnboarding.doneTitle' : 'signupOnboarding.verifyTitle'
  return <SignupFrame title={t(title)} step={4} onBack={!attempt && !busy ? onBack : undefined}>
    {!activated && <p className="studio-signup__lead">{t(explicit ? (attempt?.plan ? 'signupProvider.applyGuide' : 'signupProvider.planGuide') : attempt ? 'signupOnboarding.recoveryBody' : 'signupOnboarding.verifyBody')}</p>}
    <p className="studio-signup__status">{selection.providerId} · {selection.modelId}{selection.effort ? ` · ${selection.effort}` : ''}</p>
    {explicit?.kind === 'siwc' && <p className="studio-signup__status">{t('signupProvider.accountId')}: {explicit.accountId}</p>}
    {explicit?.kind === 'managed' && <p className="studio-signup__status">{t('signupProvider.endpoint')}: {explicit.baseUrl}<br />{t('signupProvider.credential')}: {explicit.keyAlias ?? t('signupProvider.noCredential')}</p>}
    {explicit && activated && <p role="status">{t('signupProvider.createdUnverified')}</p>}
    {legacyChatGPT && attempt && !activated && <button type="button" className="studio-signup__quiet" disabled={busy} onClick={() => { writeOnboardingStorage(accountKey, 'in_progress'); onReset() }}>{t('signupProvider.chooseAgain')}</button>}
    {result && <section className="studio-signup__result"><h2>{t('signupOnboarding.firstResult')}</h2><p>{result}</p></section>}
    {error && <p className="studio-signup__error" role="alert">{t(`signupOnboarding.${error}`)}</p>}
    {busy && <p className="studio-signup__status" role="status">{t('signupOnboarding.pending')}</p>}
    {activated
      ? <button type="button" className="studio-signup__primary" onClick={openEditor}>{t('signupOnboarding.editor')}</button>
      : <div className="studio-signup__choices"><button type="button" className="studio-signup__primary" disabled={busy} onClick={() => void run()}>{t(stage === 'plan' ? 'signupProvider.planButton' : stage === 'apply' ? 'signupProvider.applyButton' : attempt ? 'signupOnboarding.recover' : 'signupOnboarding.verify')}</button>
        <button type="button" className="studio-signup__quiet studio-signup__later" disabled={busy} onClick={onSkip}>{t('signupOnboarding.later')}</button></div>}
  </SignupFrame>
}

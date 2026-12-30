import { useEffect, useMemo, useRef, useState } from 'react'
import clsx from 'clsx'
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Bot,
  Check,
  CheckCircle2,
  CircleDashed,
  Cpu,
  ExternalLink,
  Loader2,
  Network,
  Plug,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Wrench,
} from 'lucide-react'
import useStore from '../../stores/useStore'
import KaitMark from '../../components/brand/KaitMark'
import type { AIInstance } from '../../api/aiCore.contract'
import {
  activateProvisionedAI,
  authModeForProvider,
  createOnboardingIdempotencyKey,
  defaultModelForProvider,
  getCatalogItems,
  providerIdForModel,
  provisionOnboardingAI,
  workflowIsVerified,
} from './onboardingApi'
import type {
  AIManagerCatalogItem,
  AIManagerWorkflowReceipt,
  OnboardingResourceState,
  OnboardingRoleId,
  OnboardingStepId,
  OnboardingStoredWorkflow,
} from './onboarding.contract'
import { compileRoleCapabilitySelection, getRoleById, ONBOARDING_ROLE_ORDER, ONBOARDING_ROLES } from './onboardingRoles'
import { readOnboardingStorage, writeOnboardingStorage } from './onboardingStorage'
import { DirectApprovalRequired, findApprovalRequest, type DirectApprovalRequest } from './onboardingApproval'
import OnboardingApprovalReview from './OnboardingApprovalReview'
import './OnboardingWorkspace.css'

interface OnboardingWorkspaceProps {
  initialResources: OnboardingResourceState
  accountKey: string | null
  onComplete: () => void
  onSkip: () => void
}

interface StoreActions {
  setAiInstances: (instances: AIInstance[]) => void
  setProcessors: (processors: unknown[]) => void
  setCurrentAI: (ai: AIInstance | null) => void
  loadGraph: (pipeline: unknown) => void
  openChatPanel: () => void
  openConnectorsModal: () => void
}

const STEP_ORDER: OnboardingStepId[] = ['define', 'assemble', 'connect', 'prove', 'complete']
const STEP_COPY: Array<{ id: OnboardingStepId; label: string; caption: string }> = [
  { id: 'define', label: 'Define', caption: 'identity' },
  { id: 'assemble', label: 'Assemble', caption: 'runtime' },
  { id: 'connect', label: 'Connect', caption: 'reach' },
  { id: 'prove', label: 'Prove', caption: 'receipt' },
  { id: 'complete', label: 'Ready', caption: 'launch' },
]

function itemId(item: AIManagerCatalogItem): string {
  return item.id || item.name
}

function summarizeCatalogItem(item: AIManagerCatalogItem): string {
  if (item.summary) return item.summary.replace(/\s*·\s*/g, ' · ')
  if (item.tags?.length) return item.tags.slice(0, 3).join(' · ')
  return item.kind
}

function roleIcon(roleId: OnboardingRoleId) {
  if (roleId === 'orchestrator') return Network
  if (roleId === 'worker') return Wrench
  if (roleId === 'designer') return Sparkles
  if (roleId === 'assistant') return CheckCircle2
  if (roleId === 'custom') return CircleDashed
  return Bot
}

function currentStepIndex(step: OnboardingStepId): number {
  return Math.max(0, STEP_ORDER.indexOf(step))
}

function buildStoredWorkflow(workflow: AIManagerWorkflowReceipt): OnboardingStoredWorkflow {
  return {
    idempotencyKey: workflow.idempotency_key,
    requestDigest: workflow.request_digest,
    aiInstanceId: workflow.receipt?.ai_instance_id,
    processorId: workflow.receipt?.processor_id,
  }
}

function ActivationGraph({ step, workflow }: { step: OnboardingStepId; workflow: AIManagerWorkflowReceipt | null }) {
  const stepIndex = currentStepIndex(step)
  const nodes = [
    { id: 'identity', label: 'Identity', note: 'name + mission' },
    { id: 'processor', label: 'Processor', note: 'provider + model' },
    { id: 'reach', label: 'Reach', note: 'tools + accounts' },
    { id: 'proof', label: 'Proof', note: 'inspect + smoke' },
  ]
  return (
    <div className="activation-graph" aria-label="AI activation graph">
      {nodes.map((node, index) => {
        const passed = index < stepIndex || (node.id === 'proof' && workflowIsVerified(workflow))
        const active = index === Math.min(stepIndex, 3)
        return (
          <div className="activation-graph__segment" key={node.id}>
            <div className={clsx('activation-graph__node', passed && 'is-passed', active && 'is-active')}>
              <span className="activation-graph__index">0{index + 1}</span>
              <strong>{node.label}</strong>
              <small>{node.note}</small>
              <span className="activation-graph__state">
                {passed ? <Check size={13} /> : active ? <Loader2 size={13} className={step === 'prove' ? 'loading-spinner' : undefined} /> : <CircleDashed size={13} />}
              </span>
            </div>
            {index < nodes.length - 1 && <span className={clsx('activation-graph__line', index < stepIndex && 'is-passed')} />}
          </div>
        )
      })}
    </div>
  )
}

function StepRail({ step }: { step: OnboardingStepId }) {
  const activeIndex = currentStepIndex(step)
  return (
    <nav className="activation-rail" aria-label="Activation progress">
      {STEP_COPY.map((item, index) => (
        <div key={item.id} className={clsx('activation-rail__item', index === activeIndex && 'is-active', index < activeIndex && 'is-passed')}>
          <span>{index < activeIndex ? <Check size={12} /> : index + 1}</span>
          <div><strong>{item.label}</strong><small>{item.caption}</small></div>
        </div>
      ))}
    </nav>
  )
}

function ReceiptPanel({ workflow }: { workflow: AIManagerWorkflowReceipt | null }) {
  const verification = workflow?.verification
  const rows = [
    { label: 'Plan', value: workflow?.plan ? 'recorded' : 'waiting', pass: Boolean(workflow?.plan) },
    { label: 'Mutation', value: workflow?.mutation_state || 'not started', pass: workflow?.mutation_state === 'applied' },
    { label: 'Inspection', value: verification ? `${verification.passed}/${verification.total} passed` : 'waiting', pass: verification?.status === 'passed' },
    { label: 'Smoke', value: verification ? `${verification.smoke_identities_reserved} execution identity` : 'waiting', pass: verification?.status === 'passed' },
  ]
  return (
    <aside className="activation-receipt">
      <div className="activation-receipt__head">
        <ShieldCheck size={18} />
        <div><span>Verification receipt</span><strong>{workflow?.stage || 'Not started'}</strong></div>
      </div>
      <div className="activation-receipt__rows">
        {rows.map((row) => (
          <div key={row.label} className={clsx('activation-receipt__row', row.pass && 'is-passed')}>
            <span>{row.pass ? <Check size={13} /> : <CircleDashed size={13} />}</span>
            <strong>{row.label}</strong>
            <small>{row.value}</small>
          </div>
        ))}
      </div>
      {workflow?.failure?.message && (
        <div className="activation-inline-error"><AlertTriangle size={15} /> {workflow.failure.message}</div>
      )}
      {workflow?.request_digest && <code>{workflow.request_digest.slice(0, 22)}…</code>}
    </aside>
  )
}

export default function OnboardingWorkspace({ initialResources, accountKey, onComplete, onSkip }: OnboardingWorkspaceProps) {
  const storeActions = useStore((state) => ({
    setAiInstances: state.setAiInstances as StoreActions['setAiInstances'],
    setProcessors: state.setProcessors as StoreActions['setProcessors'],
    setCurrentAI: state.setCurrentAI as StoreActions['setCurrentAI'],
    loadGraph: state.loadGraph as StoreActions['loadGraph'],
    openChatPanel: state.openChatPanel as StoreActions['openChatPanel'],
    openConnectorsModal: state.openConnectorsModal as StoreActions['openConnectorsModal'],
  }))

  const catalog = initialResources.preflight.catalog
  const providers = useMemo(() => getCatalogItems(catalog, 'provider'), [catalog])
  const models = useMemo(() => getCatalogItems(catalog, 'model'), [catalog])
  const tools = useMemo(() => getCatalogItems(catalog, 'tool'), [catalog])
  const skills = useMemo(() => getCatalogItems(catalog, 'skill'), [catalog])
  const initialProvider = providers.find((provider) => {
    if (provider.readiness !== 'ready') return false
    return Boolean(defaultModelForProvider(catalog, itemId(provider))?.readiness === 'ready')
  }) || providers[0] || null
  const initialModel = initialProvider ? defaultModelForProvider(catalog, itemId(initialProvider)) : models[0] || null
  const storedWorkflow = readOnboardingStorage(accountKey)?.workflow

  const [step, setStep] = useState<OnboardingStepId>(storedWorkflow?.requestDigest ? 'prove' : 'define')
  const [selectedRoleId, setSelectedRoleId] = useState<OnboardingRoleId>('partner')
  const [name, setName] = useState(ONBOARDING_ROLES.partner.defaultName)
  const [purpose, setPurpose] = useState(ONBOARDING_ROLES.partner.purposePlaceholder)
  const [providerId, setProviderId] = useState(initialProvider ? itemId(initialProvider) : '')
  const [modelId, setModelId] = useState(initialModel ? itemId(initialModel) : '')
  const [selectedToolNames, setSelectedToolNames] = useState<string[]>(() => compileRoleCapabilitySelection(ONBOARDING_ROLES.partner, catalog))
  const [selectedSkillNames, setSelectedSkillNames] = useState<string[]>([])
  const [workflow, setWorkflow] = useState<AIManagerWorkflowReceipt | null>(null)
  const [provisioning, setProvisioning] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [approval, setApproval] = useState<DirectApprovalRequest | null>(null)
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  const [activatedAI, setActivatedAI] = useState<AIInstance | null>(null)
  const [idempotencyKey, setIdempotencyKey] = useState(() => storedWorkflow?.idempotencyKey || createOnboardingIdempotencyKey(accountKey, 'partner'))
  useEffect(() => {
    if (!storedWorkflow?.idempotencyKey) return
    let active = true
    void findApprovalRequest(`create:${storedWorkflow.idempotencyKey}`).then((request) => {
      if (active && request && request.status !== 'completed') setApproval(request)
    }).catch(() => { /* User may explicitly retry the saved request. */ })
    return () => { active = false }
  }, [storedWorkflow?.idempotencyKey])

  const selectedRole = getRoleById(selectedRoleId)
  const providerModels = models.filter((item) => providerIdForModel(item) === providerId)
  const selectedProvider = providers.find((item) => itemId(item) === providerId) || null
  const selectedModel = providerModels.find((item) => itemId(item) === modelId) || null
  const canAdvanceDefine = name.trim().length > 1 && purpose.trim().length > 8
  const runtimeReady = selectedProvider?.readiness === 'ready' && selectedModel?.readiness === 'ready'
  const visibleTools = [
    ...tools.filter((tool) => selectedToolNames.includes(itemId(tool))),
    ...tools.filter((tool) => !selectedToolNames.includes(itemId(tool))),
  ].slice(0, 18)

  const selectRole = (roleId: OnboardingRoleId) => {
    const role = getRoleById(roleId)
    setSelectedRoleId(roleId)
    setName(role.defaultName)
    setPurpose(role.purposePlaceholder)
    setSelectedToolNames(compileRoleCapabilitySelection(role, catalog))
    setIdempotencyKey(createOnboardingIdempotencyKey(accountKey, roleId))
  }

  const selectProvider = (nextProviderId: string) => {
    setProviderId(nextProviderId)
    const nextModel = defaultModelForProvider(catalog, nextProviderId)
    setModelId(nextModel ? itemId(nextModel) : '')
  }

  const toggleSelection = (value: string, current: string[], setter: (next: string[]) => void) => {
    setter(current.includes(value) ? current.filter((item) => item !== value) : [...current, value])
  }

  const syncActivatedResources = async (nextWorkflow: AIManagerWorkflowReceipt) => {
    const resources = await activateProvisionedAI(nextWorkflow)
    if (!mounted.current) return
    storeActions.setAiInstances(resources.aiInstances)
    storeActions.setProcessors(resources.processors as unknown[])
    storeActions.setCurrentAI(resources.ai)
    storeActions.loadGraph((resources.ai.cognitive_pipeline ?? null) as unknown)
    setActivatedAI(resources.ai)
  }

  const runProvision = async () => {
    if (!providerId || !modelId) return
    setStep('prove')
    setProvisioning(true)
    setError(null)
    writeOnboardingStorage(accountKey, 'in_progress', {
      idempotencyKey,
      requestDigest: workflow?.request_digest || storedWorkflow?.requestDigest,
      aiInstanceId: workflow?.receipt?.ai_instance_id || storedWorkflow?.aiInstanceId,
      processorId: workflow?.receipt?.processor_id || storedWorkflow?.processorId,
    })
    try {
      const nextWorkflow = await provisionOnboardingAI({
        role: selectedRole,
        name: name.trim(),
        purpose: purpose.trim(),
        providerId,
        modelId,
        authMode: authModeForProvider(catalog, providerId),
        toolNames: selectedToolNames,
        skillNames: selectedSkillNames,
        idempotencyKey,
        requestDigest: workflow?.request_digest || storedWorkflow?.requestDigest,
      })
      if (!mounted.current) return
      setWorkflow(nextWorkflow)
      writeOnboardingStorage(accountKey, 'in_progress', buildStoredWorkflow(nextWorkflow))
      if (workflowIsVerified(nextWorkflow)) {
        await syncActivatedResources(nextWorkflow)
        setStep('complete')
        writeOnboardingStorage(accountKey, 'completed', buildStoredWorkflow(nextWorkflow))
      } else {
        setError(nextWorkflow.failure?.message || 'The AI was not fully verified. The receipt is preserved so Retry can safely continue it.')
      }
    } catch (caught) {
      if (!mounted.current) return
      if (caught instanceof DirectApprovalRequired) setApproval(caught.request)
      else setError(caught instanceof Error ? caught.message : 'AI activation failed.')
    } finally {
      if (mounted.current) setProvisioning(false)
    }
  }

  if (approval) {
    return <OnboardingApprovalReview key={approval.request_id} request={approval}
      onResolved={() => { setApproval(null); void runProvision() }}
      onBack={() => { setApproval(null); setStep('connect'); setError('The saved request was not completed. Retry reviews that request; it does not execute it automatically.') }} />
  }

  const launchChat = () => {
    storeActions.openChatPanel()
    onComplete()
  }

  return (
    <div className="activation-screen">
      <main className="activation-shell">
        <header className="activation-header">
          <div className="activation-brand">
            <span className="activation-brand__mark"><KaitMark decorative /></span>
            <div>
              <p>KAIT · First AI activation</p>
              <h1>Build a working AI, then prove it.</h1>
            </div>
          </div>
          <button type="button" className="activation-quiet-button" onClick={onSkip}>Enter Studio without activation</button>
        </header>

        <StepRail step={step} />
        <ActivationGraph step={step} workflow={workflow} />

        <section className="activation-stage" data-step={step}>
          {step === 'define' && (
            <>
              <div className="activation-stage__copy">
                <p className="activation-kicker">01 · Define</p>
                <h2>Give the AI one identity and one job.</h2>
                <p>These presets are thin compilers, not separate templates. They translate into the real AI profile and purpose that KAIT owns.</p>
              </div>
              <div className="activation-role-grid" role="listbox" aria-label="AI roles">
                {ONBOARDING_ROLE_ORDER.map((roleId) => {
                  const role = getRoleById(roleId)
                  const Icon = roleIcon(roleId)
                  const selected = selectedRoleId === roleId
                  return (
                    <button type="button" role="option" aria-selected={selected} key={roleId} className={clsx('activation-role', selected && 'is-selected')} onClick={() => selectRole(roleId)}>
                      <Icon size={18} />
                      <span><strong>{role.shortTitle}</strong><small>{role.fit}</small></span>
                      {selected && <Check size={16} />}
                    </button>
                  )
                })}
              </div>
              <div className="activation-form">
                <label><span>AI name</span><input value={name} onChange={(event) => setName(event.target.value)} /></label>
                <label><span>First mission</span><textarea value={purpose} onChange={(event) => setPurpose(event.target.value)} /></label>
              </div>
              <div className="activation-actions is-end">
                <button type="button" className="activation-primary" disabled={!canAdvanceDefine} onClick={() => setStep('assemble')}>Choose runtime <ArrowRight size={16} /></button>
              </div>
            </>
          )}

          {step === 'assemble' && (
            <>
              <div className="activation-stage__copy">
                <p className="activation-kicker">02 · Assemble</p>
                <h2>Select from the live runtime catalog.</h2>
                <p>Provider and model IDs come directly from AI Manager. A setup-required runtime stays visibly blocked instead of being treated as empty or ready.</p>
              </div>
              {initialResources.preflight.handshake.restart_required && (
                <div className="activation-warning"><AlertTriangle size={17} /><span>Backend restart required: {initialResources.preflight.handshake.restart_reasons.join(', ') || 'contract identity changed'}</span></div>
              )}
              <div className="activation-runtime-layout">
                <div className="activation-selector-list" role="listbox" aria-label="Providers">
                  {providers.map((provider) => {
                    const id = itemId(provider)
                    return (
                      <button key={id} type="button" role="option" aria-selected={providerId === id} className={clsx('activation-catalog-row', providerId === id && 'is-selected')} onClick={() => selectProvider(id)}>
                        <Cpu size={17} /><span><strong>{provider.name}</strong><small>{summarizeCatalogItem(provider)}</small></span><em data-readiness={provider.readiness}>{provider.readiness || 'unknown'}</em>
                      </button>
                    )
                  })}
                </div>
                <div className="activation-selector-list" role="listbox" aria-label="Models">
                  {providerModels.length ? providerModels.map((model) => {
                    const id = itemId(model)
                    return (
                      <button key={id} type="button" role="option" aria-selected={modelId === id} className={clsx('activation-catalog-row', modelId === id && 'is-selected')} onClick={() => setModelId(id)}>
                        <Sparkles size={17} /><span><strong>{model.name}</strong><small>{summarizeCatalogItem(model)}</small></span><em data-readiness={model.readiness}>{model.readiness || 'unknown'}</em>
                      </button>
                    )
                  }) : <div className="activation-empty">No compatible models were returned for this provider.</div>}
                </div>
              </div>
              {!runtimeReady && <div className="activation-warning"><Plug size={17} /><span>This runtime is not ready. Configure its declared authentication owner in Studio, then return to activation.</span></div>}
              <div className="activation-actions">
                <button type="button" className="activation-secondary" onClick={() => setStep('define')}><ArrowLeft size={16} /> Back</button>
                <button type="button" className="activation-primary" disabled={!providerId || !modelId} onClick={() => setStep('connect')}>Choose reach <ArrowRight size={16} /></button>
              </div>
            </>
          )}

          {step === 'connect' && (
            <>
              <div className="activation-stage__copy">
                <p className="activation-kicker">03 · Connect</p>
                <h2>Capabilities are not accounts.</h2>
                <p>Tools and Skills compile into the processor. External account connections remain owned by Connector Profiles and Connection bindings, and are never claimed as connected here.</p>
              </div>
              <div className="activation-connect-layout">
                <section className="activation-capability-panel">
                  <header><Wrench size={17} /><div><strong>Runtime tools</strong><small>{selectedToolNames.length} selected</small></div></header>
                  <div className="activation-chip-grid">
                    {visibleTools.map((tool) => {
                      const id = itemId(tool)
                      return <button key={id} type="button" className={clsx(selectedToolNames.includes(id) && 'is-selected')} onClick={() => toggleSelection(id, selectedToolNames, setSelectedToolNames)}>{tool.name}{selectedToolNames.includes(id) && <Check size={12} />}</button>
                    })}
                  </div>
                </section>
                <section className="activation-capability-panel">
                  <header><Sparkles size={17} /><div><strong>Owned Skills</strong><small>{selectedSkillNames.length} selected</small></div></header>
                  {skills.length ? (
                    <div className="activation-chip-grid">
                      {skills.slice(0, 18).map((skill) => {
                        const id = itemId(skill)
                        return <button key={id} type="button" className={clsx(selectedSkillNames.includes(id) && 'is-selected')} onClick={() => toggleSelection(id, selectedSkillNames, setSelectedSkillNames)}>{skill.name}{selectedSkillNames.includes(id) && <Check size={12} />}</button>
                      })}
                    </div>
                  ) : <p className="activation-empty">No active user-owned Skills are available. The AI can still be provisioned without them.</p>}
                </section>
                <section className="activation-account-panel">
                  <div><Plug size={18} /><span><strong>External accounts</strong><small>Separate owner · not bound yet</small></span></div>
                  <p>Mail, calendar, storage, and other account sessions use ConnectorInstance binding after the AI exists. Skipping those bindings means limited reach, not a fake connected state.</p>
                  <button type="button" onClick={storeActions.openConnectorsModal}>Review account connections <ExternalLink size={14} /></button>
                </section>
              </div>
              <div className="activation-actions">
                <button type="button" className="activation-secondary" onClick={() => setStep('assemble')}><ArrowLeft size={16} /> Back</button>
                <button type="button" className="activation-primary" disabled={!runtimeReady} onClick={() => void runProvision()}>Provision and prove <ShieldCheck size={16} /></button>
              </div>
            </>
          )}

          {step === 'prove' && (
            <div className="activation-proof-layout">
              <div className="activation-stage__copy">
                <p className="activation-kicker">04 · Prove</p>
                <h2>{provisioning ? 'KAIT is applying the real assembly.' : workflowIsVerified(workflow) ? 'The activation receipt passed.' : 'Activation needs evidence.'}</h2>
                <p>No timed animation advances this screen. Plan, mutation, inspection, readiness, and smoke states move only when AI Manager returns their receipts.</p>
                {provisioning && <div className="activation-working"><Loader2 size={19} className="loading-spinner" /><span>Waiting for canonical provision and smoke verification…</span></div>}
                {error && <div className="activation-inline-error"><AlertTriangle size={16} /> {error}</div>}
                {!provisioning && !workflowIsVerified(workflow) && (
                  <div className="activation-actions">
                    <button type="button" className="activation-secondary" onClick={() => setStep('connect')}><ArrowLeft size={16} /> Review setup</button>
                    <button type="button" className="activation-primary" onClick={() => void runProvision()}><RefreshCw size={16} /> Continue receipt</button>
                  </div>
                )}
              </div>
              <ReceiptPanel workflow={workflow} />
            </div>
          )}

          {step === 'complete' && workflowIsVerified(workflow) && (
            <div className="activation-complete">
              <div className="activation-complete__mark"><Check size={30} /></div>
              <p className="activation-kicker">Core runtime verified</p>
              <h2>{activatedAI?.name || name} is ready to work in Studio.</h2>
              <p>The AI exists, its processor was applied, and the required inspect/readiness/smoke checks passed. External account reach remains limited until its ConnectorInstance bindings are added. Smoke verification may leave a retained personal session in history; this flow does not promise automatic cleanup.</p>
              <ReceiptPanel workflow={workflow} />
              <div className="activation-actions is-centered">
                <button type="button" className="activation-primary" onClick={launchChat}>Open this AI in Chat <ArrowRight size={16} /></button>
                <button type="button" className="activation-secondary" onClick={onComplete}>Enter Studio</button>
              </div>
            </div>
          )}
        </section>
      </main>
    </div>
  )
}

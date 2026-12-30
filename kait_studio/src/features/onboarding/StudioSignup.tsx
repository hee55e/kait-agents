import { useEffect, useState, type ReactNode } from 'react'
import { ArrowRight, ChevronRight } from 'lucide-react'
import apiClient from '../../api/client'
import useStore from '../../stores/useStore'
import { SignupFrame } from './SignupFrame'
import { useTranslation } from '../../locales'
import { SignupSiwc } from './SignupSiwc'
import { SignupManaged } from './SignupManaged'
import type { SignupRuntime } from './onboarding.contract'
import { loadSignupConnections, type ModelSource, type SignupConnection } from './studioSignupSources'

interface Props {
  accountKey: string | null
  onExplicit: (runtime: SignupRuntime, model: string) => void
  onSkip: () => void
  onSample?: () => void
  renderNext?: (connection: SignupConnection, back: () => void) => ReactNode
}

export default function StudioSignup({ accountKey, onExplicit, onSkip, onSample, renderNext }: Props) {
  const { t } = useTranslation()
  const [source, setSource] = useState<ModelSource | null>(null)
  const [connection, setConnection] = useState<SignupConnection | null>(null)
  // The public edition ships with ChatGPT sign-in off. Ask the runtime before
  // leading with that button: a primary action that can only report unavailable
  // is a dead end on the first click. Unknown stays unknown (older backends).
  const [siwcAvailable, setSiwcAvailable] = useState(true)
  useEffect(() => {
    const read = apiClient.getRuntimeFlags
    if (typeof read !== 'function') return
    let current = true
    void Promise.resolve(read.call(apiClient)).then(flags => {
      if (current && flags?.openai_siwc_available === false) setSiwcAvailable(false)
    }).catch(() => { /* Unknown stays unknown; the SIWC screen still reports it. */ })
    return () => { current = false }
  }, [])
  const later = <button type="button" className="studio-signup__quiet studio-signup__later" onClick={onSkip}>{t('signupOnboarding.later')}</button>
  if (connection && renderNext) return renderNext(connection, () => setConnection(null))
  const back = () => setSource(null)
  if (source === 'chatgpt') return <SignupSiwc owner={accountKey} onBack={back} onNext={onExplicit} later={later} />
  if (source === 'custom' || source === 'local') return <SignupManaged key={source} local={source === 'local'} onBack={back} onNext={onExplicit} later={later} />
  if (source === 'other') return <SignupOther onBack={back} onReady={setConnection} later={later} />
  const primary: ModelSource = siwcAvailable ? 'chatgpt' : 'other'
  return <SignupFrame title={t('signupOnboarding.start')} step={1}>
    <p className="studio-signup__lead">{t('signupOnboarding.welcome')}</p>
    <button type="button" className="studio-signup__primary" onClick={() => setSource(primary)}>{t(`signupOnboarding.${primary}`)} <ArrowRight aria-hidden size={17} /></button>
    <div className="studio-signup__alternatives">
      {(['chatgpt', 'other', 'custom', 'local'] as const).filter(id => id !== primary).map(id => <button key={id} type="button" className="studio-signup__row" onClick={() => setSource(id)}>{t(`signupOnboarding.${id}`)}<ChevronRight aria-hidden size={17} /></button>)}
    </div>
    {later}
    {onSample && <details><summary>{t('signupOnboarding.sampleOptional')}</summary><button type="button" className="studio-signup__quiet" onClick={onSample}>{t('signupOnboarding.next')}</button></details>}
  </SignupFrame>
}

function SignupOther({ onBack, onReady, later }: { onBack: () => void; onReady: (connection: SignupConnection) => void; later: ReactNode }) {
  const { t } = useTranslation()
  const [connections, setConnections] = useState<SignupConnection[] | null>(null)
  const [error, setError] = useState(false)
  const [revision, refresh] = useState(0)
  useEffect(() => {
    let current = true
    setError(false)
    setConnections(null)
    void loadSignupConnections().then(rows => { if (current) setConnections(rows) }, () => { if (current) setError(true) })
    return () => { current = false }
  }, [revision])
  return <SignupFrame title={t('signupOnboarding.chooseOther')} step={2} onBack={onBack}>
    <p className="studio-signup__lead">{t('signupOnboarding.otherBody')}</p>
    <div className="studio-signup__choices">
      <button type="button" className="studio-signup__quiet" disabled={!connections && !error} onClick={() => refresh(n => n + 1)}>{t('signupOnboarding.check')}</button>
      <button type="button" className="studio-signup__quiet" onClick={() => useStore.getState().openUserSettings({ initialTab: 'providers', inSignup: true })}>{t('signupOnboarding.settings')}</button>
    </div>
    {error ? <p role="alert" className="studio-signup__error">{t('signupOnboarding.connectionError')}</p>
      : !connections?.length && <p role="status">{t(connections ? 'signupOnboarding.unavailable' : 'signupOnboarding.checking')}</p>}
    <div className="studio-signup__rows" aria-label={t('signupOnboarding.provider')}>
      {connections?.map(row => <button type="button" className="studio-signup__row" key={`${row.provider}:${row.authMode}`} disabled={!row.ready} onClick={() => onReady(row)}><span>{row.name} · {row.authLabel}</span><span>{t(row.ready ? 'signupOnboarding.connected' : 'signupOnboarding.notReady')}</span></button>)}
    </div>
    {later}
  </SignupFrame>
}

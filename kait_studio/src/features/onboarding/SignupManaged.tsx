import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import apiClient from '../../api/client'
import { useTranslation } from '../../locales'
import { USER_ENV_CATEGORY } from '../../api/userEnv.contract'
import type { SignupRuntime } from './onboarding.contract'
import { SignupFrame } from './SignupFrame'
import { SIGNUP_KEY_ALIAS, signupBaseUrl, validManagedModel } from './signupManagedConnection'

type SavedBinding = { alias: string; url: string }

export function SignupManaged({ local, onBack, onNext, later }: { local: boolean; onBack: () => void; onNext: (runtime: SignupRuntime, model: string) => void; later: ReactNode }) {
  const { t } = useTranslation()
  const [bindings, setBindings] = useState<SavedBinding[] | null>(null)
  const [loadError, setLoadError] = useState(false)
  const [revision, refresh] = useState(0)
  const [manualUrl, setManualUrl] = useState('')
  const [alias, setAlias] = useState('')
  const [model, setModel] = useState('')
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState(false)
  const [bindingToSelect, setBindingToSelect] = useState<SavedBinding | null>(null)
  const [unavailable, setUnavailable] = useState(false)
  const mounted = useRef(false)
  const saveLock = useRef(false)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  useEffect(() => {
    let current = true
    // The backend admits loopback endpoints only in the installed client_local
    // runtime, and hosted endpoints only when the HTTPS allowlist is configured.
    // Ask before the owner fills the form: the same rules are published here,
    // and the backend still enforces them on approval.
    const read = apiClient.getRuntimeFlags
    if (typeof read !== 'function') return
    void read.call(apiClient).then(flags => {
      if (!current) return
      setUnavailable(local
        ? flags?.loopback_custom_connection_available === false
        : flags?.hosted_custom_connection_allowlist_configured === false)
    }).catch(() => { /* Unknown stays unknown; approval still decides. */ })
    return () => { current = false }
  }, [local])
  const binding = bindings?.find(item => item.alias === alias)
  const endpoint = alias ? binding?.url : signupBaseUrl(manualUrl.trim(), local)
  const valid = Boolean(endpoint) && validManagedModel(model.trim())
  useEffect(() => {
    let current = true
    setBindings(null); setLoadError(false); setAlias('')
    void apiClient.listUserEnv().then(rows => {
      if (!current) return
      // Do not retain values (including the server's masked projection).
      const scoped = rows.flatMap(row => {
        const url = row.base_url && signupBaseUrl(row.base_url, local)
        return row.is_secret === true && SIGNUP_KEY_ALIAS.test(row.key) && url ? [{ alias: row.key, url }] : []
      })
      setBindings(scoped)
      if (bindingToSelect && scoped.some(row => row.alias === bindingToSelect.alias && row.url === bindingToSelect.url)) setAlias(bindingToSelect.alias)
      else if (bindingToSelect) setSaveError(true)
    }).catch(() => { if (current) setLoadError(true) })
    return () => { current = false }
  }, [local, revision, bindingToSelect])

  async function saveBinding(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (saveLock.current) return
    const form = event.currentTarget
    const aliasInput = form.elements.namedItem('alias') as HTMLInputElement
    const secretInput = form.elements.namedItem('credential') as HTMLInputElement
    const nextAlias = aliasInput.value.trim()
    const value = secretInput.value
    secretInput.value = '' // Never put a raw key in state, storage, review, or an error.
    const url = signupBaseUrl(manualUrl.trim(), local)
    setSaveError(false)
    if (!url || !SIGNUP_KEY_ALIAS.test(nextAlias) || !/^[!-~]+$/.test(value) || value.length > 4096 || !bindings || bindings.some(row => row.alias === nextAlias)) {
      setSaveError(true)
      return
    }
    saveLock.current = true
    setSaving(true)
    try {
      await apiClient.createUserEnv({ key: nextAlias, value, is_secret: true, category: USER_ENV_CATEGORY.LLM_PROVIDERS, base_url: url })
      if (!mounted.current) return
      aliasInput.value = ''
      // Trust only a fresh owner-scoped encrypted alias/URL projection.
      setBindings(null)
      setBindingToSelect({ alias: nextAlias, url })
    } catch { if (mounted.current) setSaveError(true) }
    finally { saveLock.current = false; if (mounted.current) setSaving(false) }
  }

  if (unavailable) return <SignupFrame title={t(local ? 'signupOnboarding.chooseLocal' : 'signupOnboarding.chooseCustom')} step={2} onBack={onBack}>
    <p className="studio-signup__lead">{t(local ? 'signupProvider.localGuide' : 'signupProvider.customGuide')}</p>
    <p role="status">{t(local ? 'signupProvider.localUnavailable' : 'signupProvider.customUnavailable')}</p>
    {later}
  </SignupFrame>

  return <SignupFrame title={t(local ? 'signupOnboarding.chooseLocal' : 'signupOnboarding.chooseCustom')} step={2} onBack={saving ? undefined : onBack}>
    <p className="studio-signup__lead">{t(local ? 'signupProvider.localGuide' : 'signupProvider.customGuide')}</p>
    <p>{t('signupProvider.secretGuide')}</p>
    <div className="studio-signup__choices">
      <button type="button" className="studio-signup__quiet" disabled={saving} onClick={() => { setBindingToSelect(null); refresh(n => n + 1) }}>{t('signupProvider.refreshBindings')}</button>
    </div>
    {loadError && <p role="alert">{t('signupProvider.bindingsError')}</p>}
    <form className="studio-signup__manual" autoComplete="off" onSubmit={e => {
      e.preventDefault()
      if (!saveLock.current && valid && endpoint) onNext({ kind: 'managed', baseUrl: endpoint, local, ...(binding ? { keyAlias: binding.alias } : {}) }, model.trim())
    }}>
      <label>{t('signupProvider.credential')}<select disabled={saving} value={alias} onChange={e => setAlias(e.target.value)}>
        <option value="">{t('signupProvider.noCredential')}</option>
        {bindings?.map(row => <option value={row.alias} key={row.alias}>{row.alias}</option>)}
      </select></label>
      {alias ? <p className="studio-signup__status">{t('signupProvider.endpoint')}: <strong>{endpoint}</strong></p> : <label>{t('signupProvider.endpoint')}
        <input disabled={saving} type="url" autoComplete="off" spellCheck={false} value={manualUrl} onChange={e => setManualUrl(e.target.value)} placeholder={local ? 'http://127.0.0.1:PORT/v1' : 'https://api.example.com/v1'} />
      </label>}
      {!alias && manualUrl && !endpoint && <p className="studio-signup__error">{t('signupProvider.invalidEndpoint')}</p>}
      <label>{t('signupProvider.manualModel')}<input value={model} autoComplete="off" spellCheck={false} maxLength={200} onChange={e => setModel(e.target.value)} /></label>
      <div className="studio-signup__cta">
        <button type="submit" className="studio-signup__primary" disabled={saving || !valid}>{t('signupOnboarding.next')}</button>
        {!saving && later}
      </div>
    </form>
    {!alias && <details>
      <summary>{t('signupProvider.saveBinding')}</summary>
      <form className="studio-signup__manual" autoComplete="off" onSubmit={e => void saveBinding(e)}>
        <p>{t('signupProvider.bindingGuide')}</p>
        <label>{t('signupProvider.newAlias')}<input name="alias" autoComplete="off" spellCheck={false} maxLength={128} /></label>
        <label>{t('signupProvider.apiKey')}<input name="credential" type="password" autoComplete="new-password" spellCheck={false} maxLength={4096} /></label>
        <button type="submit" className="studio-signup__quiet" disabled={saving || !bindings || !endpoint}>{t('signupProvider.saveKey')}</button>
        {saveError && <p role="alert">{t('signupProvider.saveError')}</p>}
      </form>
    </details>}
  </SignupFrame>
}

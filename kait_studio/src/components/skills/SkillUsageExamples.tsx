import { useEffect, useState } from 'react'
import { loadAvailableSkillDetailCached } from '../../resources/skillDiscoveryResource'
import type { SkillUsageExample } from '../../api/skills.contract'
import { useTranslation } from '../../locales'

// Top-level API projection is authoritative; do not invent examples from body text.
export function readSkillUsageExamples(value: unknown): SkillUsageExample[] {
  if (!Array.isArray(value)) return []
  return value.filter((item): item is SkillUsageExample => Boolean(item)
    && typeof item.title === 'string' && typeof item.prompt === 'string' && Boolean(item.prompt.trim()))
}

export default function SkillUsageExamples({ name, projectRoot, processorId }: {
  name: string
  projectRoot?: string | null
  processorId?: string
}) {
  const { t } = useTranslation()
  const [state, setState] = useState<{ examples: SkillUsageExample[]; loading: boolean; error: boolean }>({ examples: [], loading: true, error: false })
  const [copyStatus, setCopyStatus] = useState<'copied' | 'copyFailed' | null>(null)
  useEffect(() => {
    const controller = new AbortController()
    setState({ examples: [], loading: true, error: false })
    setCopyStatus(null)
    loadAvailableSkillDetailCached(name, projectRoot || null, { force: true, processorId, signal: controller.signal }).then((skill) => {
      if (!controller.signal.aborted) setState({ examples: readSkillUsageExamples(skill.usage_examples), loading: false, error: false })
    }).catch(() => {
      if (!controller.signal.aborted) setState({ examples: [], loading: false, error: true })
    })
    return () => controller.abort()
  }, [name, projectRoot, processorId])
  return <section className="space-y-3 text-sm leading-relaxed text-ide-text">
    <h4 className="font-semibold">{t('skills.author.examples')}</h4>
    <p className="text-ide-muted">{t('skills.author.examplesHint')}</p>
    {state.loading ? <p role="status">{t('skills.author.loading')}</p> : state.error ? <p role="alert">{t('skills.author.loadFailed')}</p> : state.examples.length === 0 ? <p className="text-ide-muted">{t('skills.author.noExamples')}</p> : state.examples.map((example, index) => <article key={index} className="space-y-2 rounded-xl bg-ide-panel p-3">
      <h5 className="break-words font-semibold">{example.title || t('skills.author.exampleNumber', { number: index + 1 })}</h5>
      <p className="whitespace-pre-wrap break-words">{example.prompt}</p>
      <button type="button" className="min-h-9 rounded-lg px-3 hover:bg-ide-hover" onClick={async () => {
        try { await navigator.clipboard.writeText(example.prompt); setCopyStatus('copied') }
        catch { setCopyStatus('copyFailed') }
      }}>{t('skills.author.copy')}</button>
    </article>)}
    {copyStatus && <p role="status">{t(`skills.author.${copyStatus}`)}</p>}
  </section>
}

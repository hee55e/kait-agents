import { Image as ImageIcon, Copy } from 'lucide-react'
import { useState } from 'react'
import { PortfolioCover, PortfolioArtifactLink } from './PortfolioMedia'
import type { PortfolioApi } from '../../api/portfolioApi'
import useTranslation from '../../locales'
import { safePortfolioUrl, type PublicPortfolio } from './portfolioModel'

function ExamplePrompt({ text }: { text: string }) {
  const { t } = useTranslation()
  const [status, setStatus] = useState<'idle' | 'copied' | 'failed'>('idle')
  return <details><summary>{t('portfolio.prompt')}</summary><p className="portfolio-artifact-text">{text}</p><button type="button" onClick={async () => {
    try { await navigator.clipboard.writeText(text); setStatus('copied') } catch { setStatus('failed') }
  }}><Copy size={14} aria-hidden />{t('portfolio.copyPrompt')}</button>{status !== 'idle' && <p role="status">{t(status === 'copied' ? 'portfolio.promptCopied' : 'portfolio.promptCopyError')}</p>}</details>
}

interface Props { portfolio: PublicPortfolio; name: string; description: string; profileImage?: string | null; api?: PortfolioApi }
export default function PortfolioPublicPreview({ portfolio, name, profileImage, api }: Props) {
  const { t } = useTranslation()
  return <section className="portfolio-public" aria-label={t('portfolio.preview')}>
    <header className="portfolio-public-identity">
      {profileImage ? <img src={profileImage} alt="" className="portfolio-avatar" /> : <ImageIcon aria-hidden size={36} />}
      <div><h3>{name}</h3></div>
    </header>
    {!portfolio.enabled ? <p className="portfolio-empty-preview">{t('portfolio.disabledPreview')}</p>
      : portfolio.works.length === 0 ? <p className="portfolio-empty-preview">{t('portfolio.noPublic')}</p>
      : <div className="portfolio-preview-grid">{portfolio.works.map(work => <article key={work.id}>
          <PortfolioCover url={work.cover_url} api={api} />
          {portfolio.featured_work_id === work.id && <span className="portfolio-preview-featured">{t('portfolio.featured')}</span>}
          <h4>{work.title}</h4><p>{work.summary}</p>
          {work.artifacts.map((artifact, index) => artifact.url && safePortfolioUrl(artifact.url) ? <PortfolioArtifactLink key={index} url={artifact.url} label={artifact.label} api={api} /> : artifact.kind === 'text' ? <p key={index} className="portfolio-artifact-text">{artifact.text}</p> : null)}
          {!!work.credits.length && <p className="portfolio-credit-roles">{t('portfolio.credits')}: {work.credits.map(c => c.role).join(' · ')}</p>}
          {!!work.example_prompt && <ExamplePrompt text={work.example_prompt} />}
        </article>)}</div>}
  </section>
}

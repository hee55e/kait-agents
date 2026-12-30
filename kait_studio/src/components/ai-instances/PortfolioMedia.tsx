import { useEffect, useState } from 'react'
import { Download, Image as ImageIcon } from 'lucide-react'
import { isPortfolioAssetPath, portfolioApi, type PortfolioApi } from '../../api/portfolioApi'
import { safePortfolioUrl } from './portfolioModel'
import useTranslation from '../../locales'

// Private assets need authenticated transport, not an <img> request without credentials.
// Only canonical scoped asset paths reach the auth client. External URLs never do.
export function PortfolioCover({ url, api = portfolioApi }: { url: string | null; api?: PortfolioApi }) {
  const [source, setSource] = useState<string | null>(null)
  useEffect(() => {
    let alive = true
    let owned: string | null = null
    setSource(null)
    if (url && isPortfolioAssetPath(url)) {
      void api.assetBlob(url).then(blob => {
        if (!alive || !blob.type.startsWith('image/')) return
        owned = URL.createObjectURL(blob); setSource(owned)
      }).catch(() => { if (alive) setSource(null) })
    }
    return () => { alive = false; if (owned) URL.revokeObjectURL(owned) }
  }, [url, api])
  return source ? <img className="portfolio-cover" src={source} alt="" /> : <div className="portfolio-cover portfolio-cover-empty"><ImageIcon size={28} aria-hidden /></div>
}
export function PortfolioArtifactLink({ url, label, api = portfolioApi }: { url: string; label: string; api?: PortfolioApi }) {
  const [failed, setFailed] = useState(false)
  const { t } = useTranslation()
  if (isPortfolioAssetPath(url)) return <><button type="button" onClick={async () => {
    setFailed(false)
    try {
      const blob = await api.assetBlob(url)
      const objectUrl = URL.createObjectURL(blob)
      const link = document.createElement('a'); link.href = objectUrl; link.download = label.replace(/[\\/:*?"<>|]/g, '_') || 'artifact'; link.click()
      setTimeout(() => URL.revokeObjectURL(objectUrl), 30000)
    } catch { setFailed(true) }
  }}><Download size={14} aria-hidden />{label}</button>{failed && <p role="alert">{t('portfolio.downloadError')}</p>}</>
  return safePortfolioUrl(url, false) ? <a href={url} rel="noopener noreferrer nofollow" target="_blank">{label}</a> : null
}

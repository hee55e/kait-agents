import { useMemo, useState } from 'react'
import { Check, Copy, Eye, EyeOff, KeyRound } from 'lucide-react'
import { dashboardApi } from '../services/dashboardApi'
import { useTranslation } from '../../../locales'

function maskToken(token: string): string {
  if (token.length <= 12) return `${token.slice(0, 4)}...${token.slice(-2)}`
  return `${token.slice(0, 8)}...${token.slice(-6)}`
}

export default function TokenCard() {
  const { t } = useTranslation()
  const [isVisible, setIsVisible] = useState(false)
  const [copied, setCopied] = useState(false)
  const token = dashboardApi.getToken()

  const displayToken = useMemo(() => {
    if (!token) return t('dashboard.tokenCard.noActiveToken')
    return isVisible ? token : maskToken(token)
  }, [isVisible, t, token])

  const handleCopy = async () => {
    if (!token) return
    try {
      await navigator.clipboard.writeText(token)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1200)
    } catch {
      setCopied(false)
    }
  }

  return (
    <section className="dashboard-feature-card dashboard-feature-card--dense panel-surface rounded-2xl border border-ide-border">
      <header className="mb-3 flex items-center gap-2">
        <KeyRound size={16} className="text-ide-accent" />
        <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.tokenCard.title')}</h2>
      </header>

      <p className="mb-2 dashboard-support-copy">{t('dashboard.tokenCard.description')}</p>

      <div className="rounded-lg border border-ide-border px-3 py-2 font-mono text-xs text-ide-text break-all">
        {displayToken}
      </div>

      <div className="mt-2.5 flex items-center gap-2">
        <button
          type="button"
          className="btn-icon"
          onClick={() => setIsVisible((prev) => !prev)}
          title={t('dashboard.tokenCard.toggleVisibility')}
        >
          {isVisible ? <EyeOff size={14} /> : <Eye size={14} />}
        </button>
        <button
          type="button"
          className="btn-icon"
          onClick={handleCopy}
          disabled={!token}
          title={t('dashboard.tokenCard.copyToken')}
        >
          {copied ? <Check size={14} /> : <Copy size={14} />}
        </button>
        <span className="text-xs text-ide-muted">
          {token ? t('dashboard.tokenCard.authenticated') : t('dashboard.tokenCard.unauthenticated')}
        </span>
      </div>
    </section>
  )
}

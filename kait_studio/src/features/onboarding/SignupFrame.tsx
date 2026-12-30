import { useEffect, useRef, type ReactNode } from 'react'
import { ArrowLeft } from 'lucide-react'
import KaitMark from '../../components/brand/KaitMark'
import { useTranslation } from '../../locales'
import './StudioSignup.css'

export function SignupFrame({ title, step, onBack, children }: { title: string; step: number; onBack?: () => void; children: ReactNode }) {
  const { t, locale } = useTranslation()
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => { heading.current?.focus() }, [title, step])
  return <div lang={locale} className="studio-signup">
    <header className="studio-signup__header"><div className="studio-signup__header-inner">
      <span className="studio-signup__brand"><KaitMark decorative /> KAIT Studio</span>
      <span className="studio-signup__progress">{t('signupOnboarding.progress', { step: String(step) })}</span>
    </div></header>
    <main className="studio-signup__main">
      {onBack && <button type="button" className="studio-signup__quiet studio-signup__back" onClick={onBack}><ArrowLeft aria-hidden size={16} />{t('signupOnboarding.back')}</button>}
      <h1 tabIndex={-1} ref={heading}>{title}</h1>
      {children}
    </main>
  </div>
}

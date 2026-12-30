import { memo, type CSSProperties } from 'react'
import KaitMark from '../brand/KaitMark'

// Startup fallback must stay out of the locale bundle; memoryBudget.test enforces that import boundary.
const KO_STARTUP_LOADING_MESSAGE = String.fromCharCode(0xb85c, 0xb529)

export interface StudioLoadingScreenProps {
  label?: string
  message?: string
  transparent?: boolean
  fillParent?: boolean
}

function StudioLoadingScreen({
  label = 'KAIT',
  message,
  transparent = false,
  fillParent = false,
}: StudioLoadingScreenProps) {
  const documentLang = typeof document === 'undefined' ? 'en' : document.documentElement.lang
  const loadingMessage = message || (documentLang.toLowerCase().startsWith('ko') ? KO_STARTUP_LOADING_MESSAGE : 'Loading')
  const rootClassName = [
    'studio-loading-screen',
    transparent ? 'studio-loading-screen--transparent' : null,
    fillParent ? 'studio-loading-screen--fill-parent' : null,
  ].filter(Boolean).join(' ')
  const rootStyle: CSSProperties = {
    position: 'relative',
    width: '100%',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    overflow: 'hidden',
    isolation: 'isolate',
    ...(fillParent
      ? {
          minHeight: 0,
          height: '100%',
          flex: '1 1 auto',
        }
      : {
          minHeight: '100dvh',
        }),
    ...(transparent ? { background: 'transparent' } : {}),
  }

  return (
    <div className={rootClassName} style={rootStyle} role="status" aria-live="polite" aria-busy="true">
      <div className="studio-loading-screen__ambient" aria-hidden />

      <div className="studio-loading-screen__content">
        <div className="studio-loading-screen__mark-lockup" aria-hidden>
          <KaitMark className="studio-loading-screen__mark" decorative />
        </div>

        <div className="studio-loading-screen__text">
          <div className="studio-loading-screen__label">{label}</div>
          <div className="studio-loading-screen__message">
            <span className="studio-loading-screen__message-text">{loadingMessage}</span>
            <span className="studio-loading-screen__ellipsis" aria-hidden="true">
              <span className="studio-loading-screen__dot" />
              <span className="studio-loading-screen__dot" />
              <span className="studio-loading-screen__dot" />
            </span>
          </div>
        </div>
      </div>
    </div>
  )
}

export default memo(StudioLoadingScreen)

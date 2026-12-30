import { Suspense, lazy, memo, type CSSProperties } from 'react'

import { isElectronRuntime } from '../../utils/platform'
import StudioLoadingScreen, { type StudioLoadingScreenProps } from './StudioLoadingScreen'

const CustomTitleBar = lazy(() => import('../shell/CustomTitleBar'))

const shellFrameStyle: CSSProperties = {
  height: '100vh',
  display: 'flex',
  flexDirection: 'column',
  overflow: 'hidden',
}

const shellBodyStyle: CSSProperties = {
  minHeight: 0,
  flex: '1 1 auto',
  display: 'flex',
  flexDirection: 'column',
}

const shellHeaderPlaceholderStyle: CSSProperties = {
  // Workspace styles arrive later; keep the very first desktop paint compact.
  display: 'none',
}

const shellLoadingRegionStyle: CSSProperties = {
  minHeight: 0,
  flex: '1 1 auto',
  display: 'flex',
}

function StudioShellLoadingFrame(loadingProps: StudioLoadingScreenProps) {
  if (!isElectronRuntime()) {
    return <StudioLoadingScreen {...loadingProps} />
  }

  return (
    <div
      className="h-screen app-shell electron-app flex flex-col overflow-hidden"
      data-top-chrome-collapsed="true"
      style={shellFrameStyle}
    >
      <div className="top-chrome-shell top-chrome-shell--loading" data-top-chrome-owner>
        <Suspense fallback={null}>
          <CustomTitleBar />
        </Suspense>
        <div
          aria-hidden="true"
          data-testid="shell-loading-header-placeholder"
          className="top-chrome-shell__header-placeholder studio-shell-loading-frame__header-placeholder shrink-0"
          style={shellHeaderPlaceholderStyle}
        />
      </div>
      <div className="min-h-0 flex-1 flex flex-col" style={shellBodyStyle}>
        <div className="min-h-0 flex-1" style={shellLoadingRegionStyle}>
          <StudioLoadingScreen {...loadingProps} fillParent />
        </div>
      </div>
    </div>
  )
}

export default memo(StudioShellLoadingFrame)

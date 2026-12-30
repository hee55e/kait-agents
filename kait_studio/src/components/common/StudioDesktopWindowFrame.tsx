import { Suspense, lazy, memo, type ReactNode } from 'react'

import { isElectronRuntime } from '../../utils/platform'

const CustomTitleBar = lazy(() => import('../shell/CustomTitleBar'))

interface StudioDesktopWindowFrameProps {
  children: ReactNode
}

function StudioDesktopWindowFrame({ children }: StudioDesktopWindowFrameProps) {
  if (!isElectronRuntime()) return <>{children}</>

  return (
    <div
      className="h-screen electron-app standalone-desktop-frame flex flex-col overflow-hidden"
      data-testid="studio-desktop-window-frame"
      style={{
        height: '100vh',
        display: 'flex',
        flexDirection: 'column',
        overflow: 'hidden',
      }}
    >
      <Suspense fallback={null}>
        <CustomTitleBar />
      </Suspense>
      <div className="min-h-0 flex-1" style={{ minHeight: 0, flex: '1 1 0%' }}>
        {children}
      </div>
    </div>
  )
}

export default memo(StudioDesktopWindowFrame)

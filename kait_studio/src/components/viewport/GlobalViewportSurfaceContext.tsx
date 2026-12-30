import {
  createContext,
  useCallback,
  useContext,
  useLayoutEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react'

export interface GlobalViewportSurfaceContextValue {
  dockHost: HTMLDivElement | null
  dockOverlayHost: HTMLDivElement | null
  registerDockOverlayHost: (node: HTMLDivElement | null) => void
  chatFullHost: HTMLElement | null
  shellPortalRoot: HTMLDivElement | null
  blockingSurfaceOpen: boolean
  registerDockHost: (node: HTMLDivElement | null) => void
  registerChatFullHost: (node: HTMLElement | null) => void
  setBlockingSurfaceOpen: (open: boolean) => void
}

const GlobalViewportSurfaceContext = createContext<GlobalViewportSurfaceContextValue | null>(null)

const createShellPortalRoot = (): HTMLDivElement | null => {
  if (typeof document === 'undefined') return null
  const node = document.createElement('div')
  node.className = 'global-viewport-portal-root'
  node.dataset.globalViewportPortalRoot = 'true'
  return node
}

export function GlobalViewportSurfaceProvider({ children }: { children: ReactNode }) {
  const [dockHost, setDockHost] = useState<HTMLDivElement | null>(null)
  const [dockOverlayHost, registerDockOverlayHost] = useState<HTMLDivElement | null>(null)
  const [chatFullHost, setChatFullHost] = useState<HTMLElement | null>(null)
  const [shellPortalRoot, setShellPortalRoot] = useState<HTMLDivElement | null>(createShellPortalRoot)
  const [blockingSurfaceOpen, setBlockingSurfaceOpenState] = useState(false)

  useLayoutEffect(() => {
    let portalRoot = shellPortalRoot
    if (!portalRoot && typeof document !== 'undefined') {
      portalRoot = createShellPortalRoot()
      setShellPortalRoot(portalRoot)
    }
    if (!portalRoot || typeof document === 'undefined') return

    document.body.appendChild(portalRoot)
    return () => {
      portalRoot?.remove()
    }
  }, [shellPortalRoot])

  const registerDockHost = useCallback((node: HTMLDivElement | null) => {
    setDockHost((current) => current === node ? current : node)
  }, [])

  const registerChatFullHost = useCallback((node: HTMLElement | null) => {
    setChatFullHost((current) => current === node ? current : node)
  }, [])

  const setBlockingSurfaceOpen = useCallback((open: boolean) => {
    setBlockingSurfaceOpenState((current) => current === open ? current : open)
  }, [])

  const value = useMemo<GlobalViewportSurfaceContextValue>(() => ({
    dockHost,
    dockOverlayHost,
    registerDockOverlayHost,
    chatFullHost,
    shellPortalRoot,
    blockingSurfaceOpen,
    registerDockHost,
    registerChatFullHost,
    setBlockingSurfaceOpen,
  }), [
    blockingSurfaceOpen,
    chatFullHost,
    dockHost,
    dockOverlayHost,
    registerChatFullHost,
    registerDockHost,
    setBlockingSurfaceOpen,
    shellPortalRoot,
  ])

  return (
    <GlobalViewportSurfaceContext.Provider value={value}>
      {children}
    </GlobalViewportSurfaceContext.Provider>
  )
}

export const useGlobalViewportSurfaceContext = (): GlobalViewportSurfaceContextValue | null => (
  useContext(GlobalViewportSurfaceContext)
)

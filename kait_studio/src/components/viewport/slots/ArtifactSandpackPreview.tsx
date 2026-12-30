import { memo, useCallback, useEffect, useMemo, useRef } from 'react'
import {
  SandpackLayout,
  SandpackPreview,
  SandpackProvider,
  useSandpack,
  useSandpackClient,
} from '@codesandbox/sandpack-react'

import useStore from '../../../stores/useStore'
import { injectPreviewNavigationGuardHtml, type SandpackArtifactConfig } from '../../../utils/preview'
import { TAILWIND_BROWSER_CDN_URL } from '../../../utils/preview/cdnScripts'
import type { ArtifactCaptureControls, ArtifactCaptureResult } from './artifactCapture.contract'

interface ArtifactSandpackPreviewProps extends ArtifactCaptureControls {
  config: SandpackArtifactConfig
  title: string
  previewId?: string
}

const DEFAULT_SANDBOX_INDEX_HTML = `<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>Artifact Preview</title>
  </head>
  <body>
    <div id="root"></div>
  </body>
</html>`

function SandpackCaptureObserver({
  captureTimeoutMs = 15_000,
  onCaptureStateChange,
}: Pick<ArtifactCaptureControls, 'captureTimeoutMs' | 'onCaptureStateChange'>) {
  const { sandpack, listen } = useSandpack()
  const { iframe } = useSandpackClient()
  const terminalRef = useRef<ArtifactCaptureResult | null>(null)

  const report = useCallback((result: ArtifactCaptureResult) => {
    if (terminalRef.current) return
    terminalRef.current = result
    onCaptureStateChange?.(result)
  }, [onCaptureStateChange])

  useEffect(() => {
    if (sandpack.error) {
      report({ state: 'error', error: sandpack.error.message || 'Sandpack preview failed to compile.' })
    }
  }, [sandpack.error, report])

  useEffect(() => {
    const unsubscribe = listen((message) => {
      if (message.type === 'done') {
        report(message.compilatonError
          ? { state: 'error', error: 'Sandpack preview compilation failed.' }
          : { state: 'ready' })
        return
      }
      if (message.type === 'action' && message.action === 'show-error') {
        report({ state: 'error', error: message.message || message.title || 'Sandpack preview failed.' })
        return
      }
      if (message.type === 'status' && message.status === 'done') {
        report({ state: 'ready' })
      }
    })
    return unsubscribe
  }, [listen, report])

  useEffect(() => {
    const frame = iframe.current
    if (!frame) return
    const handleLoad = () => {
      requestAnimationFrame(() => requestAnimationFrame(() => report({ state: 'ready' })))
    }
    frame.addEventListener('load', handleLoad)
    return () => frame.removeEventListener('load', handleLoad)
  }, [iframe, report])

  useEffect(() => {
    const timeout = window.setTimeout(() => {
      report({ state: 'timeout', error: 'Timed out waiting for Sandpack preview readiness.' })
    }, Math.max(1, captureTimeoutMs))
    return () => window.clearTimeout(timeout)
  }, [captureTimeoutMs, report])

  return null
}

function ArtifactSandpackPreview({
  config,
  title,
  previewId,
  captureMode = false,
  captureTimeoutMs = 15_000,
  onCaptureStateChange,
}: ArtifactSandpackPreviewProps) {
  const currentTheme = useStore((store) => store.theme)
  const guardedFiles = useMemo(() => {
    const nextFiles = { ...config.files }
    const indexHtmlPath = '/public/index.html'
    const rawIndexHtml = typeof nextFiles[indexHtmlPath] === 'string'
      ? nextFiles[indexHtmlPath]
      : DEFAULT_SANDBOX_INDEX_HTML

    nextFiles[indexHtmlPath] = injectPreviewNavigationGuardHtml(rawIndexHtml, previewId)
    return nextFiles
  }, [config.files, previewId])

  return (
    <div className="h-full w-full overflow-hidden" style={{ backgroundColor: 'var(--viewport-surface)' }}>
      <SandpackProvider
        key={`${title}:${config.entry}:${previewId ?? 'default'}`}
        theme={currentTheme === 'light' ? 'light' : 'dark'}
        files={guardedFiles}
        options={{
          activeFile: config.activeFile,
          visibleFiles: Object.keys(config.files),
          externalResources: [TAILWIND_BROWSER_CDN_URL],
          classes: {
            'sp-wrapper': '!h-full !flex !flex-col',
            'sp-layout': '!h-full !border-none !rounded-none !bg-transparent',
          },
        }}
        customSetup={{
          dependencies: config.dependencies,
          environment: config.environment,
          entry: config.entry,
        }}
      >
        {captureMode && (
          <SandpackCaptureObserver
            captureTimeoutMs={captureTimeoutMs}
            onCaptureStateChange={onCaptureStateChange}
          />
        )}
        <SandpackLayout className="!h-full !border-none !rounded-none !bg-transparent">
          <SandpackPreview
            showNavigator={!captureMode}
            showRefreshButton={!captureMode}
            showOpenInCodeSandbox={false}
            showSandpackErrorOverlay
            style={{ height: '100%' }}
          />
        </SandpackLayout>
      </SandpackProvider>
    </div>
  )
}

export default memo(ArtifactSandpackPreview)

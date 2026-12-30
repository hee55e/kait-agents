import { createContext, useContext, useEffect, useRef, useState } from 'react'

import apiClient from '../../api/client'
import { useTranslation } from '../../locales'
import { isMiniNativeActivityBridgeAvailable } from '../../services/miniNativeActivityBridge'
import type { ChatMessage } from './core/types'

const inlineRasterTypes = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif'])

function mediaType(value: string) {
  return value.split(';', 1)[0].trim().toLowerCase()
}

function previewKind(type: string): 'image' | 'text' | 'download' {
  if (inlineRasterTypes.has(type)) return 'image'
  if (type === 'text/html' || type === 'text/svg' || type === 'text/svg+xml') return 'download'
  if (type.startsWith('text/') || type === 'application/json' || type.endsWith('+json') || type === 'application/xml') return 'text'
  return 'download'
}

function downloadBlob(blob: Blob, filename: string) {
  // A downloaded artifact is never a navigable HTML/SVG preview on our origin.
  const url = URL.createObjectURL(blob.slice(0, blob.size, 'application/octet-stream'))
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.append(link)
  try {
    link.click()
  } finally {
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
  }
}

// Android WebView drops a `blob:` download silently: the host only accepts
// hierarchical trusted-host URLs, so nothing happens and nothing is reported.
// There a top-level navigation to a signed ticket URL is the only path the host
// will actually download, because it cannot carry an Authorization header.
export function prefersTopLevelDownload(): boolean {
  if (typeof navigator !== 'undefined' && /Android/i.test(navigator.userAgent)) return true
  return isMiniNativeActivityBridgeAvailable()
}

export function triggerTopLevelDownload(url: string) {
  const link = document.createElement('a')
  link.href = url
  link.rel = 'noopener'
  document.body.append(link)
  try {
    link.click()
  } finally {
    link.remove()
  }
}

export const ConversationResultFollowupContext = createContext<((result: NonNullable<ChatMessage['result']>) => void) | null>(null)

type LoadedResult = { blob: Blob } & ({ kind: 'text'; text: string } | { kind: 'image'; url: string } | { kind: 'download' })

export default function ConversationResultPreview({ result }: { result: NonNullable<ChatMessage['result']> }) {
  const { t } = useTranslation()
  const [loaded, setLoaded] = useState<LoadedResult | null>(null)
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(false)
  const request = useRef<AbortController | null>(null)
  const imageUrl = useRef<string | null>(null)
  const followup = useContext(ConversationResultFollowupContext)
  const { messageId, descriptor } = result
  const declaredType = mediaType(descriptor.media_type)
  const declaredKind = previewKind(declaredType)
  const downloadOnly = (loaded?.kind ?? declaredKind) === 'download'

  useEffect(() => () => {
    request.current?.abort()
    if (imageUrl.current) URL.revokeObjectURL(imageUrl.current)
  }, [])

  async function downloadArtifact(): Promise<boolean> {
    if (!prefersTopLevelDownload()) return false
    try {
      const link = await apiClient.createConversationResultDownloadLink(messageId, descriptor.id)
      triggerTopLevelDownload(link.url)
      return true
    } catch {
      // No ticket means no header-free URL; fall back to the in-page blob path.
      return false
    }
  }

  async function downloadLoaded() {
    // Keep the desktop path synchronous: a ticket round-trip would move the
    // download out of the tap's own task, which browsers can block.
    if (prefersTopLevelDownload() && (await downloadArtifact())) return
    if (loaded?.blob) downloadBlob(loaded.blob, descriptor.filename)
    else setError(true)
  }

  async function showOrDownload() {
    if (request.current) return
    if (loaded) {
      if (loaded.kind === 'download') await downloadLoaded()
      else setOpen(!open)
      return
    }
    // A mobile host silently drops `blob:` downloads, so ask for the signed URL
    // before spending a fetch the device could never save.
    if (declaredKind === 'download' && prefersTopLevelDownload()) {
      request.current = new AbortController()
      setBusy(true)
      setError(false)
      try {
        if (!(await downloadArtifact())) setError(true)
      } finally {
        request.current = null
        setBusy(false)
      }
      return
    }
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setError(false)
    try {
      const blob = await apiClient.readConversationResultBlob(messageId, descriptor.id, controller.signal)
      if (controller.signal.aborted) return
      const receivedType = mediaType(blob.type)
      if (declaredKind === 'text' && (!receivedType || previewKind(receivedType) === 'text')) {
        const text = await blob.text()
        if (controller.signal.aborted) return
        setLoaded({ blob, kind: 'text', text })
        setOpen(true)
      } else if (declaredKind === 'image' && receivedType === declaredType) {
        const url = URL.createObjectURL(blob)
        imageUrl.current = url
        setLoaded({ blob, kind: 'image', url })
        setOpen(true)
      } else {
        setLoaded({ blob, kind: 'download' })
        // Cached bytes make a subsequent tap synchronous if the browser blocks an async download.
        downloadBlob(blob, descriptor.filename)
      }
    } catch {
      if (!controller.signal.aborted) setError(true)
    } finally {
      if (!controller.signal.aborted) {
        request.current = null
        setBusy(false)
      }
    }
  }

  const actionClass = 'rounded px-2 text-sm font-medium text-ide-accent hover:underline focus-visible:outline focus-visible:outline-2 disabled:opacity-60'
  return (
    <section className="my-2 min-w-0 max-w-full" aria-label={t('chat.conversationResult.title')}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2">
        <span className="min-w-0 max-w-full text-sm font-semibold" style={{ overflowWrap: 'anywhere' }}>{descriptor.filename}</span>
        <button className={actionClass} style={{ minHeight: 44 }} type="button" aria-expanded={downloadOnly ? undefined : open}
          disabled={busy} onClick={() => void showOrDownload()}>
          {t(busy ? 'chat.conversationResult.loading' : downloadOnly ? 'chat.conversationResult.download' : open ? 'chat.conversationResult.close' : 'chat.conversationResult.open')}
        </button>
        {open && loaded && <button className={actionClass} style={{ minHeight: 44 }} type="button"
          onClick={() => void downloadLoaded()}>{t('chat.conversationResult.download')}</button>}
        {followup && declaredKind === 'text' && <button className={actionClass} style={{ minHeight: 44 }} type="button"
          onClick={() => followup(result)}>{t('chat.conversationResult.followup')}</button>}
      </div>
      {error && <p className="text-sm text-ide-muted" role="alert">{t('chat.conversationResult.error')}</p>}
      {open && loaded?.kind === 'text' && <div className="py-2 text-base leading-relaxed" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{loaded.text}</div>}
      {open && loaded?.kind === 'image' && <img className="my-2 h-auto max-w-full" src={loaded.url} alt={descriptor.filename} onError={() => {
        URL.revokeObjectURL(loaded.url)
        imageUrl.current = null
        setOpen(false)
        setLoaded({ blob: loaded.blob, kind: 'download' })
      }} />}
    </section>
  )
}

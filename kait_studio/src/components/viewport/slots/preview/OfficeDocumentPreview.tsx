import { useEffect, useRef, useState, type ReactNode } from 'react'
import { AlertTriangle, Download, FileText, Loader2 } from 'lucide-react'

import { readPreviewBinaryBlob, readPreviewPdfBlob } from '../../services/fileBrowserRawApi'
import { formatOfficePreviewKind } from './officePreview'

interface OfficeDocumentPreviewProps {
  fileName: string
  filePath: string | null
  mediaSrc: string | null
  reloadVersion: number
}

type PreviewState =
  | { status: 'loading' }
  | { status: 'ready'; pdfUrl: string }
  | { status: 'unavailable'; message: string }

function normalizeErrorMessage(error: unknown): string {
  if (error instanceof Error && error.message.trim()) return error.message
  if (typeof error === 'string' && error.trim()) return error
  return 'Office document preview conversion is unavailable.'
}

function OfficeDocumentStatusShell({
  children,
  icon,
  tone = 'neutral',
}: {
  children: ReactNode
  icon: React.ReactNode
  tone?: 'neutral' | 'warning'
}) {
  return (
    <div className="flex h-full w-full items-center justify-center p-6">
      <div
        className="w-full max-w-xl rounded-2xl border px-5 py-6 text-center"
        style={{
          backgroundColor: 'var(--viewport-surface)',
          borderColor: tone === 'warning' ? 'var(--viewport-accent)' : 'var(--viewport-divider)',
        }}
      >
        <div
          className="mx-auto mb-3 flex h-11 w-11 items-center justify-center rounded-full"
          style={{ backgroundColor: 'var(--viewport-muted-surface)' }}
        >
          {icon}
        </div>
        {children}
      </div>
    </div>
  )
}

function OfficeDocumentPreview({ fileName, filePath, mediaSrc, reloadVersion }: OfficeDocumentPreviewProps) {
  const [previewState, setPreviewState] = useState<PreviewState>({ status: 'loading' })
  const currentPdfUrlRef = useRef<string | null>(null)
  const previewKind = formatOfficePreviewKind(fileName)

  useEffect(() => {
    let cancelled = false

    if (currentPdfUrlRef.current) {
      URL.revokeObjectURL(currentPdfUrlRef.current)
      currentPdfUrlRef.current = null
    }

    setPreviewState({ status: 'loading' })

    readPreviewPdfBlob({ filePath, noCache: true })
      .then((blob) => {
        if (cancelled) return
        const pdfUrl = URL.createObjectURL(blob)
        currentPdfUrlRef.current = pdfUrl
        setPreviewState({ status: 'ready', pdfUrl })
      })
      .catch((error: unknown) => {
        if (cancelled) return
        setPreviewState({ status: 'unavailable', message: normalizeErrorMessage(error) })
      })

    return () => {
      cancelled = true
      if (currentPdfUrlRef.current) {
        URL.revokeObjectURL(currentPdfUrlRef.current)
        currentPdfUrlRef.current = null
      }
    }
  }, [filePath, reloadVersion])

  const downloadOriginal = async () => {
    const blob = await readPreviewBinaryBlob({ filePath, mediaSrc, noCache: true })
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = fileName || 'office-document'
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 0)
  }

  if (previewState.status === 'loading') {
    return (
      <OfficeDocumentStatusShell icon={<Loader2 className="h-5 w-5 animate-spin text-ide-accent" />}>
        <div className="text-sm font-medium text-ide-text">Preparing document preview</div>
        <p className="mt-2 text-sm text-ide-muted">
          Rendering the {previewKind} through the backend office converter and opening the PDF artifact.
        </p>
      </OfficeDocumentStatusShell>
    )
  }

  if (previewState.status === 'unavailable') {
    return (
      <OfficeDocumentStatusShell icon={<AlertTriangle className="h-5 w-5 text-ide-accent" />} tone="warning">
        <div className="text-sm font-medium text-ide-text">Document preview renderer is not available</div>
        <p className="mt-2 text-sm text-ide-muted">{previewState.message}</p>
        <p className="mt-3 text-xs text-ide-muted">
          This viewport does not reconstruct DOCX, XLSX, PPTX, HWP, or related office files in the browser.
          It uses a real converter when available, otherwise it fails honestly to avoid missing text or distorted layout.
        </p>
        <button
          type="button"
          onClick={() => void downloadOriginal()}
          className="mt-4 inline-flex items-center gap-2 rounded-lg border px-3 py-2 text-xs font-medium text-ide-text transition-colors hover:bg-ide-hover"
          style={{ borderColor: 'var(--viewport-divider)' }}
        >
          <Download className="h-3.5 w-3.5" />
          Download original file
        </button>
      </OfficeDocumentStatusShell>
    )
  }

  return (
    <div className="flex h-full min-h-0 w-full flex-col" style={{ backgroundColor: 'var(--viewport-muted-surface)' }}>
      <div
        className="flex min-h-10 items-center justify-between gap-3 border-b px-3 py-2"
        style={{
          backgroundColor: 'var(--viewport-surface)',
          borderColor: 'var(--viewport-divider)',
        }}
      >
        <div className="flex min-w-0 items-center gap-2">
          <FileText className="h-4 w-4 shrink-0 text-ide-accent" />
          <div className="min-w-0">
            <div className="truncate text-sm font-medium text-ide-text">{fileName}</div>
            <div className="text-[11px] text-ide-muted">Rendered PDF preview from {previewKind} source</div>
          </div>
        </div>
        <button
          type="button"
          onClick={() => void downloadOriginal()}
          className="inline-flex shrink-0 items-center gap-1 rounded px-2 py-1 text-xs text-ide-text transition-colors hover:bg-ide-hover"
        >
          <FileText className="h-3.5 w-3.5" />
          Original
        </button>
      </div>
      <iframe
        key={`${previewState.pdfUrl}:${reloadVersion}`}
        src={previewState.pdfUrl}
        title={`${fileName} preview`}
        className="min-h-0 flex-1"
        style={{ backgroundColor: 'var(--viewport-surface)', border: 0 }}
      />
    </div>
  )
}

export default OfficeDocumentPreview

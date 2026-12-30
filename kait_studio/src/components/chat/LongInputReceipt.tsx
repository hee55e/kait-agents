import { useEffect, useId, useState } from 'react'
import { Check, Copy, Loader2, X } from 'lucide-react'
import { Modal, ModalBody, ModalFooter } from '../ui/Modal'
import { useTranslation } from '../../locales'
import { copyTextToClipboard } from '../../utils/clipboard'
import type { ParsedLongInputMessage } from './longInputManifest'
import type { LongInputSource } from './useLongInputSource'

interface LongInputReceiptProps {
  messageId?: string
  parsed: ParsedLongInputMessage
  source: LongInputSource
}

function sourceErrorKey(error: unknown) {
  const detail = (error as { response?: { data?: { detail?: { code?: string } } } })?.response?.data?.detail
  if (detail?.code === 'long_input_unavailable') return 'chat.longInput.unavailable'
  if (detail?.code === 'long_input_integrity_failed' || (error instanceof Error && error.message === 'long_input_manifest_mismatch')) {
    return 'chat.longInput.integrityFailed'
  }
  return 'chat.longInput.loadFailed'
}

export function LongInputIntegrityReceipt() {
  const { t } = useTranslation()
  return (
    <p role="alert" className="min-w-0 text-sm text-ide-error" data-testid="long-input-invalid-receipt">
      {t('chat.longInput.integrityFailed')}
    </p>
  )
}

export default function LongInputReceipt({ messageId, parsed, source }: LongInputReceiptProps) {
  const { t } = useTranslation()
  const titleId = useId()
  const [open, setOpen] = useState(false)
  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const [copying, setCopying] = useState(false)
  useEffect(() => { setOpen(false); setCopyState('idle') }, [messageId, parsed.manifest.handle, parsed.manifest.revision])
  useEffect(() => {
    if (copyState !== 'copied') return
    const timer = setTimeout(() => setCopyState('idle'), 2000)
    return () => clearTimeout(timer)
  }, [copyState])

  // Only the actual opening text, never a stitched head/tail or fabricated summary.
  const head = parsed.projection.projected_ranges[0]
  const preview = head?.start === 0 ? Array.from(head.text).slice(0, 600).join('') : ''
  const openReader = () => {
    setOpen(true)
    void source.load().catch(() => { /* source owns the actionable error */ })
  }
  const copy = async () => {
    if (source.text === null || copying) return
    setCopying(true)
    try {
      await copyTextToClipboard(source.text)
      setCopyState('copied')
    } catch { setCopyState('failed') }
    finally { setCopying(false) }
  }

  return (
    <div className="min-w-0 max-w-full" data-testid="long-input-receipt">
      {preview && (
        <div className="line-clamp-6 whitespace-pre-wrap text-sm leading-relaxed [overflow-wrap:anywhere]" data-testid="long-input-preview">
          {preview}
        </div>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1">
        <button type="button" className="min-h-9 rounded px-1 text-sm font-medium text-ide-accent hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-ide-accent disabled:opacity-50"
          aria-haspopup="dialog" disabled={!messageId} onClick={openReader} data-testid="long-input-open">
          {t('chat.longInput.viewFull')}
        </button>
        <span className="text-xs text-ide-muted">{t('chat.longInput.length', { characters: parsed.manifest.total_chars.toLocaleString() })}</span>
      </div>
      {!open && source.error ? <p role="alert" className="mt-2 text-xs text-ide-error">{t(sourceErrorKey(source.error))}</p> : null}
      <Modal open={open} onClose={() => setOpen(false)} aria-labelledby={titleId} size="xl" trapFocus mobileLayout="fullscreen"
        transitionType="none" className="h-[min(80dvh,800px)]" data-testid="long-input-reader">
        <header className="flex shrink-0 items-center justify-between gap-3 px-4 py-4 sm:px-5">
          <div className="min-w-0">
            <h2 id={titleId} className="text-base font-semibold text-ide-text">{t('chat.longInput.title')}</h2>
            <p className="mt-1 text-xs text-ide-muted">{t('chat.longInput.length', { characters: parsed.manifest.total_chars.toLocaleString() })}</p>
          </div>
          <button type="button" aria-label={t('chat.longInput.close')} onClick={() => setOpen(false)}
            className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg hover:bg-ide-hover focus-visible:outline focus-visible:outline-2 focus-visible:outline-ide-accent">
            <X size={18} aria-hidden="true" />
          </button>
        </header>
        <ModalBody tabIndex={0} aria-label={t('chat.longInput.title')} aria-busy={source.loading} className="overscroll-contain focus-visible:outline focus-visible:outline-2 focus-visible:outline-ide-accent" data-testid="long-input-reader-scroll">
          {source.loading ? <p role="status" className="flex items-center gap-2 text-sm text-ide-muted"><Loader2 size={16} className="animate-spin" aria-hidden="true" />{t('chat.longInput.loading')}</p> : null}
          {source.error ? <div role="alert" className="space-y-3 text-sm">
            <p className="text-ide-error">{t(sourceErrorKey(source.error))}</p>
            <button type="button" className="btn-secondary min-h-10 px-3" onClick={() => void source.load().catch(() => {})}>{t('chat.longInput.retry')}</button>
          </div> : null}
          {source.text !== null ? <div className="whitespace-pre-wrap text-sm leading-relaxed text-ide-text [overflow-wrap:anywhere]" data-testid="long-input-full-text">{source.text}</div> : null}
        </ModalBody>
        <ModalFooter>
          {copyState === 'failed' ? <p role="alert" className="text-xs text-ide-error">{t('chat.longInput.copyFailed')}</p> : null}
          <button type="button" className="btn-secondary min-h-10 px-3 text-sm" disabled={source.text === null || copying} onClick={() => void copy()} data-testid="long-input-copy-full">
            {copyState === 'copied' ? <Check size={15} aria-hidden="true" /> : <Copy size={15} aria-hidden="true" />}
            <span role="status">{t(copyState === 'copied' ? 'chat.longInput.copied' : 'chat.longInput.copyFull')}</span>
          </button>
        </ModalFooter>
      </Modal>
    </div>
  )
}

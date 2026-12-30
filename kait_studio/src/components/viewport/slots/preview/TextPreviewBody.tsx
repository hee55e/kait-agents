import { FileText, Loader2 } from 'lucide-react'

import MarkdownRenderer from '../../../common/MarkdownRenderer'
import type { TrimmedPreviewText } from './types'
import { useTranslation } from '../../../../locales'

interface TextPreviewBodyProps {
  textLoading: boolean
  textError: string | null
  hasTextContent: boolean
  canRenderMarkdown: boolean
  textPreview: TrimmedPreviewText
}

function TextPreviewBody({
  textLoading,
  textError,
  hasTextContent,
  canRenderMarkdown,
  textPreview,
}: TextPreviewBodyProps) {
  const { t } = useTranslation()

  if (textLoading) {
    return (
      <div className="h-full w-full flex items-center justify-center text-ide-muted">
        <Loader2 size={18} className="animate-spin mr-2" />
        <span>{t('preview.text.loading')}</span>
      </div>
    )
  }

  if (textError) {
    return (
      <div className="max-w-3xl mx-auto text-center text-ide-muted px-6">
        <FileText className="w-12 h-12 mx-auto mb-3 opacity-50" />
        <div className="text-sm">{textError}</div>
      </div>
    )
  }

  if (!hasTextContent) {
    return (
      <div className="max-w-3xl mx-auto text-center text-ide-muted px-6">
        <FileText className="w-12 h-12 mx-auto mb-3 opacity-50" />
        <div>{t('preview.text.empty')}</div>
      </div>
    )
  }

  if (canRenderMarkdown) {
    return (
      <div className="w-full max-w-4xl mx-auto p-5">
        <div className="rounded-lg border p-5" style={{ borderColor: 'var(--viewport-divider)', backgroundColor: 'var(--viewport-surface)' }}>
          <MarkdownRenderer content={textPreview.preview} className="text-sm text-ide-text" />
        </div>
        {textPreview.truncated && (
          <p className="mt-3 text-xs text-amber-400">
            {t('preview.text.truncated')}
          </p>
        )}
      </div>
    )
  }

  return (
    <div className="w-full max-w-5xl mx-auto p-5">
      <pre className="rounded-lg border p-4 text-xs leading-5 text-ide-text whitespace-pre-wrap break-words overflow-auto" style={{ borderColor: 'var(--viewport-divider)', backgroundColor: 'var(--viewport-surface)' }}>
        {textPreview.preview}
      </pre>
      {textPreview.truncated && (
        <p className="mt-3 text-xs text-amber-400">
          {t('preview.text.truncated')}
        </p>
      )}
    </div>
  )
}

export default TextPreviewBody

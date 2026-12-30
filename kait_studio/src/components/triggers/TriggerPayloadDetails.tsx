import { memo, useMemo, useState, type SyntheticEvent } from 'react'
import { Braces, ChevronDown, Copy, FileText, Paperclip } from 'lucide-react'

import { useTranslation, type TranslationKey } from '../../locales'
import MarkdownRenderer from '../common/MarkdownRenderer'
import {
  serializeTriggerPayload,
  type TriggerPayloadPresentation,
} from './triggerPayloadPresentation'

interface TriggerPayloadContentProps {
  presentation: TriggerPayloadPresentation
}

interface TriggerRawPayloadDisclosureProps {
  presentation: TriggerPayloadPresentation
}

const resolveEmptyMessageKey = (presentation: TriggerPayloadPresentation): TranslationKey => {
  if (presentation.state === 'invalid') return 'triggerPanel.item.content.invalid'
  if (presentation.state === 'raw-only') return 'triggerPanel.item.content.rawOnly'
  return 'triggerPanel.item.content.empty'
}

export const TriggerPayloadContent = memo(function TriggerPayloadContent({
  presentation,
}: TriggerPayloadContentProps) {
  const { t } = useTranslation()
  const hasSupportMetadata = Boolean(
    presentation.inputType || presentation.attachmentCount > 0 || presentation.extraFieldCount > 0
  )

  return (
    <section className="trigger-content-section" data-testid="trigger-content-section">
      <div className="trigger-content-heading">
        <span className="trigger-content-icon" aria-hidden="true">
          <FileText size={15} />
        </span>
        <div className="trigger-content-heading-copy">
          <div className="trigger-content-title">{t('triggerPanel.item.content.title')}</div>
          <div className="trigger-content-description">{t('triggerPanel.item.content.description')}</div>
        </div>
        {presentation.state === 'content' && (
          <span className="trigger-content-format">{t('triggerPanel.item.content.markdown')}</span>
        )}
      </div>

      {presentation.state === 'content' ? (
        <div className="trigger-content-markdown">
          <MarkdownRenderer
            content={presentation.userInput}
            disableCustomProfile
            disableSemanticSections
            showLinkCards={false}
          />
        </div>
      ) : (
        <div
          className={`trigger-content-empty ${presentation.state === 'invalid' ? 'is-invalid' : ''}`}
          role={presentation.state === 'invalid' ? 'alert' : undefined}
        >
          {t(resolveEmptyMessageKey(presentation))}
        </div>
      )}

      {hasSupportMetadata && (
        <div className="trigger-content-support" aria-label={t('triggerPanel.item.content.supportingData')}>
          {presentation.inputType && (
            <span className="trigger-content-support-chip">
              {t('triggerPanel.item.content.inputType', { value: presentation.inputType })}
            </span>
          )}
          {presentation.attachmentCount > 0 && (
            <span className="trigger-content-support-chip">
              <Paperclip size={11} aria-hidden="true" />
              {t('triggerPanel.item.content.attachments', { count: presentation.attachmentCount })}
            </span>
          )}
          {presentation.extraFieldCount > 0 && (
            <span className="trigger-content-support-chip">
              {t('triggerPanel.item.content.extraFields', { count: presentation.extraFieldCount })}
            </span>
          )}
        </div>
      )}
    </section>
  )
})

export const TriggerRawPayloadDisclosure = memo(function TriggerRawPayloadDisclosure({
  presentation,
}: TriggerRawPayloadDisclosureProps) {
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState(false)
  const rawPayloadText = useMemo(
    () => (expanded ? serializeTriggerPayload(presentation.rawPayload) : ''),
    [expanded, presentation.rawPayload]
  )

  if (!presentation.hasRawPayload) return null

  const handleToggle = (event: SyntheticEvent<HTMLDetailsElement>) => {
    setExpanded(event.currentTarget.open)
  }

  const handleCopy = () => {
    if (typeof navigator === 'undefined' || !navigator.clipboard) return
    void navigator.clipboard.writeText(serializeTriggerPayload(presentation.rawPayload))
  }

  return (
    <details
      className="trigger-raw-payload"
      data-testid="trigger-raw-payload"
      onToggle={handleToggle}
    >
      <summary className="trigger-raw-payload-summary">
        <span className="trigger-raw-payload-icon" aria-hidden="true">
          <Braces size={14} />
        </span>
        <span className="trigger-raw-payload-copy">
          <span className="trigger-raw-payload-title">{t('triggerPanel.item.rawPayload.title')}</span>
          <span className="trigger-raw-payload-description">{t('triggerPanel.item.rawPayload.description')}</span>
        </span>
        <ChevronDown className="trigger-raw-payload-chevron" size={14} aria-hidden="true" />
      </summary>
      {expanded && (
        <div className="trigger-raw-payload-body">
          <div className="trigger-raw-payload-toolbar">
            <button type="button" className="trigger-raw-payload-copy-btn" onClick={handleCopy}>
              <Copy size={12} />
              {t('triggerPanel.item.rawPayload.copy')}
            </button>
          </div>
          <pre className="trigger-payload-pre trigger-raw-payload-pre">{rawPayloadText}</pre>
        </div>
      )}
    </details>
  )
})

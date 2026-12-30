import { FileText, Paperclip } from 'lucide-react'
import clsx from 'clsx'

import type { AttachmentSchema, ExecutorConfig } from '../../../api/client'
import { useTranslation } from '../../../locales'
import { SettingsToggleRow } from '../shared/SettingsSwitch'
import { ExecutorInlineBadge, ExecutorNumberField, ExecutorSectionCard } from './ExecutorSettingPrimitives'

interface ExecutorAttachmentsSectionProps {
  executorConfig: ExecutorConfig
  executorAttachmentSchema: AttachmentSchema | null
  updateExecutorField: <K extends keyof ExecutorConfig>(field: K, value: ExecutorConfig[K]) => void
  updateExecutorAttachmentMaxChars: (value: number | null) => void
  updateExecutorParserSetting: (key: string, value: boolean) => void
}

export default function ExecutorAttachmentsSection({
  executorConfig,
  executorAttachmentSchema,
  updateExecutorField,
  updateExecutorAttachmentMaxChars,
  updateExecutorParserSetting,
}: ExecutorAttachmentsSectionProps) {
  const { t } = useTranslation()
  const persistEnabled = executorConfig.persist_attachments ?? true
  const customSettings = (executorConfig.custom_settings || {}) as Record<string, unknown>
  const attachmentParsingRaw = customSettings.attachment_parsing
  const attachmentParsing = (
    attachmentParsingRaw &&
    typeof attachmentParsingRaw === 'object' &&
    !Array.isArray(attachmentParsingRaw)
  )
    ? (attachmentParsingRaw as Record<string, unknown>)
    : {}
  const textLimitMin = executorAttachmentSchema?.text_limit?.min ?? 1000
  const maxCharsRaw = attachmentParsing.max_chars
  const maxChars = (
    typeof maxCharsRaw === 'number' &&
    Number.isFinite(maxCharsRaw) &&
    maxCharsRaw >= textLimitMin
  )
    ? Math.floor(maxCharsRaw)
    : null

  const parserSettings = (executorConfig?.custom_settings?.parser_settings || {}) as Record<string, boolean | undefined>
  const schemaFields = executorAttachmentSchema?.fields || []
  const fileAttachmentFields = schemaFields.filter((field) => (field.field_group ?? 'file_attachment') !== 'link_input')
  const linkInputFields = schemaFields.filter((field) => (field.field_group ?? 'file_attachment') === 'link_input')

  return (
    <ExecutorSectionCard
      icon={Paperclip}
      eyebrow={t('userSettings.executor.eyebrowInput')}
      title={t('userSettings.executor.sections.attachments')}
      description={t('userSettings.executor.attachmentsDescription')}
      aside={(
        <ExecutorInlineBadge tone={persistEnabled ? 'accent' : 'neutral'}>
          {persistEnabled ? t('userSettings.executor.statusEnabled') : t('userSettings.executor.statusDisabled')}
        </ExecutorInlineBadge>
      )}
    >
      <div className="space-y-3">
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-[minmax(0,1fr)_minmax(220px,0.68fr)]">
          <SettingsToggleRow
            title={t('userSettings.executor.fields.persistAttachments.label')}
            description={t('userSettings.executor.fields.persistAttachments.help')}
            checked={persistEnabled}
            onChange={(checked) => updateExecutorField('persist_attachments', checked)}
          />
          <SettingsToggleRow
            title={t('userSettings.executor.fields.saveParsedToHistory.label')}
            description={t('userSettings.executor.fields.saveParsedToHistory.help')}
            checked={executorConfig.save_parsed_to_history ?? false}
            onChange={(checked) => updateExecutorField('save_parsed_to_history', checked)}
            disabled={!persistEnabled}
          />
        </div>

        <ExecutorNumberField
          label={t('userSettings.executor.fields.attachmentParsedTextLimit.label')}
          value={maxChars}

          emptyCommitValue={null}
          min={textLimitMin}
          placeholder={t('userSettings.executor.fields.attachmentParsedTextLimit.placeholder')}
          help={t('userSettings.executor.fields.attachmentParsedTextLimit.help')}
          onCommit={updateExecutorAttachmentMaxChars}
        />

        {schemaFields.length > 0 ? (
          <div className={clsx('rounded-[22px] border border-ide-border/60 p-3.5', !persistEnabled && 'opacity-65')}>
            <div className="mb-3 flex items-center gap-2 text-sm font-medium text-ide-text">
              <FileText size={13} className="text-ide-muted" />
              {t('userSettings.executor.parserMatrixTitle')}
            </div>
            <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
              {fileAttachmentFields.length > 0 ? (
                <ParserGroup
                  title={t('userSettings.executor.fields.parserByFileType.label')}
                  fields={fileAttachmentFields}
                  parserSettings={parserSettings}
                  disabled={!persistEnabled}
                  onChange={updateExecutorParserSetting}
                />
              ) : null}
              {linkInputFields.length > 0 ? (
                <ParserGroup
                  title={t('userSettings.executor.fields.parserByLinkInput.label')}
                  fields={linkInputFields}
                  parserSettings={parserSettings}
                  disabled={!persistEnabled}
                  onChange={updateExecutorParserSetting}
                />
              ) : null}
            </div>
          </div>
        ) : null}
      </div>
    </ExecutorSectionCard>
  )
}

interface ParserGroupProps {
  title: string
  fields: AttachmentSchema['fields']
  parserSettings: Record<string, boolean | undefined>
  disabled: boolean
  onChange: (key: string, value: boolean) => void
}

function ParserGroup({ title, fields, parserSettings, disabled, onChange }: ParserGroupProps) {
  return (
    <div className="rounded-[18px] border border-ide-border/50 p-3">
      <div className="mb-2 text-sm font-medium text-ide-text">{title}</div>
      <div className="space-y-2">
        {fields.map((field) => {
          const currentValue = parserSettings[field.key]
          const checked = (currentValue ?? field.default) ?? false
          return (
            <SettingsToggleRow
              key={field.key}
              title={field.label}
              description={field.description}
              checked={checked}
              disabled={disabled}
              compact
              onChange={(value) => onChange(field.key, value)}
            />
          )
        })}
      </div>
    </div>
  )
}

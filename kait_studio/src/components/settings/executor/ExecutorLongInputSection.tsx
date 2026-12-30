import { FileText } from 'lucide-react'

import type { ExecutorConfig, LongInputExternalizationSchema } from '../../../api/client'
import { useTranslation } from '../../../locales'
import { SettingsToggleRow } from '../shared/SettingsSwitch'
import {
  ExecutorInlineBadge,
  ExecutorMetric,
  ExecutorNumberField,
  ExecutorSectionCard,
} from './ExecutorSettingPrimitives'
import {
  readLongInputExternalizationSettings,
  type LongInputExternalizationEditableField,
} from './longInputSettings'

interface ExecutorLongInputSectionProps {
  executorConfig: ExecutorConfig
  schema: LongInputExternalizationSchema
  updateSetting: (
    field: LongInputExternalizationEditableField,
    value: boolean | number | null,
  ) => void
}

function formatBytes(value: number): string {
  if (value >= 1024 * 1024) {
    return `${(value / (1024 * 1024)).toLocaleString(undefined, { maximumFractionDigits: 2 })} MiB`
  }
  if (value >= 1024) {
    return `${(value / 1024).toLocaleString(undefined, { maximumFractionDigits: 2 })} KiB`
  }
  return `${value.toLocaleString()} B`
}

export default function ExecutorLongInputSection({
  executorConfig,
  schema,
  updateSetting,
}: ExecutorLongInputSectionProps) {
  const { t } = useTranslation()
  const settings = readLongInputExternalizationSettings(executorConfig, schema)

  return (
    <ExecutorSectionCard
      icon={FileText}
      eyebrow={t('userSettings.executor.eyebrowInput')}
      title={t('userSettings.executor.sections.longInput')}
      description={t('userSettings.executor.longInput.description')}
      aside={(
        <ExecutorInlineBadge tone={settings.enabled ? 'accent' : 'neutral'}>
          {settings.enabled
            ? t('userSettings.executor.statusEnabled')
            : t('userSettings.executor.statusDisabled')}
        </ExecutorInlineBadge>
      )}
    >
      <div className="space-y-4">
        <SettingsToggleRow
          title={t('userSettings.executor.longInput.enabledLabel')}
          description={t('userSettings.executor.longInput.enabledHelp')}
          checked={settings.enabled}
          onChange={(checked) => updateSetting('enabled', checked)}
        />

        <fieldset disabled={!settings.enabled} className="min-w-0 space-y-2 disabled:opacity-50">
          <ExecutorNumberField
            label={t('userSettings.executor.longInput.thresholdLabel')}
            value={settings.thresholdBytes}
            emptyCommitValue={schema.threshold_bytes.default}
            min={schema.threshold_bytes.min}
            max={schema.threshold_bytes.max}
            help={t('userSettings.executor.longInput.thresholdHelp', {
              currentValue: formatBytes(settings.thresholdBytes),
              defaultValue: formatBytes(schema.threshold_bytes.default),
            })}
            onCommit={(value) => updateSetting('threshold_bytes', value)}
          />
          <button type="button" className="text-xs text-ide-accent hover:underline disabled:cursor-default disabled:text-ide-muted"
            disabled={!settings.thresholdOverridden} onClick={() => updateSetting('threshold_bytes', null)}>
            {t('userSettings.executor.longInput.resetThreshold')}
          </button>
        </fieldset>

        <div>
          <ExecutorMetric
            label={t('userSettings.executor.longInput.hardCapLabel')}
            value={formatBytes(schema.hard_cap_bytes.default)}
            helper={t('userSettings.executor.longInput.hardCapHelp')}
          />
        </div>

        <p className="text-xs leading-5 text-ide-muted">
          {t('userSettings.executor.longInput.backendAuthority')}
        </p>
      </div>
    </ExecutorSectionCard>
  )
}

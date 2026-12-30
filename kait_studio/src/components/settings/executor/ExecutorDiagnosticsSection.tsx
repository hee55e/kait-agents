import { Bug } from 'lucide-react'

import type { ExecutorConfig } from '../../../api/client'
import { useTranslation } from '../../../locales'
import { SettingsToggleRow } from '../shared/SettingsSwitch'
import { ExecutorInlineBadge, ExecutorSectionCard } from './ExecutorSettingPrimitives'

interface ExecutorDiagnosticsSectionProps {
  executorConfig: ExecutorConfig
  updateExecutorField: <K extends keyof ExecutorConfig>(field: K, value: ExecutorConfig[K]) => void
}

export default function ExecutorDiagnosticsSection({
  executorConfig,
  updateExecutorField,
}: ExecutorDiagnosticsSectionProps) {
  const { t } = useTranslation()
  const enabledCount = [
    executorConfig.debug_messages,
    executorConfig.debug_tool_calls,
    executorConfig.debug_execution_logs,
  ].filter(Boolean).length

  return (
    <ExecutorSectionCard
      icon={Bug}
      eyebrow={t('userSettings.executor.eyebrowDiagnostics')}
      title={t('userSettings.executor.sections.debugging')}
      description={t('userSettings.executor.debuggingDescription')}
      aside={(
        <ExecutorInlineBadge tone={enabledCount > 0 ? 'accent' : 'neutral'}>
          {t('userSettings.executor.debugEnabledCount', { count: enabledCount })}
        </ExecutorInlineBadge>
      )}
    >
      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <SettingsToggleRow
          title={t('userSettings.executor.fields.debugMessages.label')}
          description={t('userSettings.executor.fields.debugMessages.help')}
          checked={executorConfig.debug_messages ?? false}
          onChange={(checked) => updateExecutorField('debug_messages', checked)}
        />
        <SettingsToggleRow
          title={t('userSettings.executor.fields.debugToolCalls.label')}
          description={t('userSettings.executor.fields.debugToolCalls.help')}
          checked={executorConfig.debug_tool_calls ?? false}
          onChange={(checked) => updateExecutorField('debug_tool_calls', checked)}
        />
        <SettingsToggleRow
          title={t('userSettings.executor.fields.debugExecutionLogs.label')}
          description={t('userSettings.executor.fields.debugExecutionLogs.help')}
          checked={executorConfig.debug_execution_logs ?? false}
          onChange={(checked) => updateExecutorField('debug_execution_logs', checked)}
        />
      </div>
    </ExecutorSectionCard>
  )
}

import { Loader2, RotateCcw, Save } from 'lucide-react'

import { resolveEffectiveToolIterationLimit } from '../../api/executorConfig.contract'
import { useTranslation } from '../../locales'
import ExecutorAttachmentsSection from './executor/ExecutorAttachmentsSection'
import ExecutorDiagnosticsSection from './executor/ExecutorDiagnosticsSection'
import ExecutorLimitsSection from './executor/ExecutorLimitsSection'
import ExecutorLongInputSection from './executor/ExecutorLongInputSection'
import { ExecutorMetric } from './executor/ExecutorSettingPrimitives'
import ExecutorRuntimeSection from './executor/ExecutorRuntimeSection'
import type { ExecutorSettingsSectionProps } from './executor/executorSettingsTypes'
import SettingsSection from './shared/SettingsSection'

export default function ExecutorSettingsSection({
  loadingExecutor,
  executorConfig,
  loadingRuntimeFlags,
  runtimeFlags,
  savingRuntimeFlags,
  communicationModeState,
  executorAttachmentSchema,
  executorDefaults,
  savingExecutor,
  updateExecutorField,
  updateExecutorAttachmentMaxChars,
  updateExecutorParserSetting,
  updateLongInputExternalizationSetting,
  onToggleLocalUnrestrictedSandbox,
  onSetCommunicationMode,
  onSaveExecutorConfig,
  onResetExecutorConfig,
}: ExecutorSettingsSectionProps) {
  const { t } = useTranslation()

  if (loadingExecutor) {
    return (
      <div className="settings-surface flex items-center justify-center rounded-2xl px-5 py-14 text-ide-muted">
        <Loader2 size={22} className="mr-2 animate-spin" />
        {t('common.loading')}
      </div>
    )
  }

  if (!executorConfig) {
    return (
      <div className="settings-surface rounded-2xl px-5 py-12 text-center text-ide-muted">
        {t('userSettings.executor.loadSettingsFailed')}
      </div>
    )
  }

  return (
    <div className="mx-auto w-full max-w-[980px] space-y-5">
      {/* The page opened with an eyebrow, a marketing sentence as the title
          and a blurb, which repeated the sidebar entry and the section labels
          below it. The reference settings pages start straight at the content,
          so the header is gone and the summary metrics lead. */}
      <SettingsSection>
        <div className="grid grid-cols-1 gap-2.5 md:grid-cols-4">
          <ExecutorMetric
            label={t('userSettings.executor.summaryIterations')}
            value={resolveEffectiveToolIterationLimit(executorConfig.max_iterations)}
          />
          <ExecutorMetric
            label={t('userSettings.executor.summaryTransport')}
            value={communicationModeState.toUpperCase()}
          />
          <ExecutorMetric
            label={t('userSettings.executor.summaryStreaming')}
            value={(executorConfig.streaming_enabled ?? true) ? t('userSettings.executor.statusEnabled') : t('userSettings.executor.statusDisabled')}
          />
          <ExecutorMetric
            label={t('userSettings.executor.summaryAttachments')}
            value={(executorConfig.persist_attachments ?? true) ? t('userSettings.executor.statusEnabled') : t('userSettings.executor.statusDisabled')}
          />
        </div>
      </SettingsSection>

      <ExecutorRuntimeSection
        executorConfig={executorConfig}
        loadingRuntimeFlags={loadingRuntimeFlags}
        runtimeFlags={runtimeFlags}
        savingRuntimeFlags={savingRuntimeFlags}
        communicationModeState={communicationModeState}
        updateExecutorField={updateExecutorField}
        onToggleLocalUnrestrictedSandbox={onToggleLocalUnrestrictedSandbox}
        onSetCommunicationMode={onSetCommunicationMode}
      />

      <ExecutorLimitsSection
        executorConfig={executorConfig}
        updateExecutorField={updateExecutorField}
      />

      <ExecutorDiagnosticsSection
        executorConfig={executorConfig}
        updateExecutorField={updateExecutorField}
      />

      {executorDefaults?.custom_settings_schema?.long_input_externalization ? (
        <ExecutorLongInputSection
          executorConfig={executorConfig}
          schema={executorDefaults.custom_settings_schema.long_input_externalization}
          updateSetting={updateLongInputExternalizationSetting}
        />
      ) : null}

      <ExecutorAttachmentsSection
        executorConfig={executorConfig}
        executorAttachmentSchema={executorAttachmentSchema}
        updateExecutorField={updateExecutorField}
        updateExecutorAttachmentMaxChars={updateExecutorAttachmentMaxChars}
        updateExecutorParserSetting={updateExecutorParserSetting}
      />

      <div className="settings-surface sticky bottom-0 z-10 rounded-2xl px-3.5 py-3 sm:px-4">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0">
            <div className="text-sm font-medium text-ide-text">{t('userSettings.executor.saveFooterTitle')}</div>
            <p className="mt-1 max-w-[58ch] text-[12px] leading-5">
              {t('userSettings.executor.saveFooterDescription')}
            </p>
          </div>
          <div className="flex flex-col gap-2 sm:flex-row sm:justify-end">
            <button
              type="button"
              onClick={onResetExecutorConfig}
              disabled={savingExecutor}
              className="btn-secondary justify-center"
            >
              <RotateCcw size={16} />
              {t('userSettings.executor.buttons.resetDefaults')}
            </button>
            <button
              type="button"
              onClick={onSaveExecutorConfig}
              disabled={savingExecutor}
              className="btn-primary justify-center sm:min-w-[168px]"
            >
              {savingExecutor ? (
                <>
                  <Loader2 size={16} className="animate-spin" />
                  {t('userSettings.executor.buttons.saving')}
                </>
              ) : (
                <>
                  <Save size={16} />
                  {t('userSettings.executor.buttons.saveSettings')}
                </>
              )}
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}

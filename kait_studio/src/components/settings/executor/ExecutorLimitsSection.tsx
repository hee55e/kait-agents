import { Gauge, MessageSquareText, Timer } from 'lucide-react'

import type { ExecutorConfig } from '../../../api/client'
import { MAX_TOOL_RECURSION_ITERATIONS, resolveEffectiveToolIterationLimit } from '../../../api/executorConfig.contract'
import { useTranslation } from '../../../locales'
import { ExecutorInlineBadge, ExecutorMetric, ExecutorNumberField, ExecutorSectionCard } from './ExecutorSettingPrimitives'

interface ExecutorLimitsSectionProps {
  executorConfig: ExecutorConfig
  updateExecutorField: <K extends keyof ExecutorConfig>(field: K, value: ExecutorConfig[K]) => void
}

export default function ExecutorLimitsSection({ executorConfig, updateExecutorField }: ExecutorLimitsSectionProps) {
  const { t } = useTranslation()

  return (
    <div className="space-y-4">
      <ExecutorSectionCard
        icon={Gauge}
        eyebrow={t('userSettings.executor.eyebrowLimits')}
        title={t('userSettings.executor.sections.limits')}
        description={t('userSettings.executor.limitsDescription')}
        aside={<ExecutorInlineBadge tone="accent">{t('userSettings.executor.runtimeBadge')}</ExecutorInlineBadge>}
      >
        <div className="mb-4 grid grid-cols-2 gap-2.5 md:grid-cols-4">
          <ExecutorMetric
            label={t('userSettings.executor.fields.maxIterations.label')}
            value={resolveEffectiveToolIterationLimit(executorConfig.max_iterations)}
          />
          <ExecutorMetric
            label={t('userSettings.executor.fields.maxRecursiveIterations.label')}
            value={formatLimit(executorConfig.max_recursive_iterations, t('userSettings.executor.unlimited'))}
          />
          <ExecutorMetric
            label={t('userSettings.executor.fields.maxSelfInvokes.label')}
            value={executorConfig.max_self_invokes ?? 100}
          />
          <ExecutorMetric
            label={t('userSettings.executor.fields.maxMessagePreviewLength.label')}
            value={executorConfig.max_message_preview_length ?? 200}
          />
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <ExecutorNumberField
            label={t('userSettings.executor.fields.maxIterations.label')}
            value={normalizeConfiguredToolIterationLimit(executorConfig.max_iterations)}

            emptyCommitValue={0}
            min={0}
            max={MAX_TOOL_RECURSION_ITERATIONS}
            placeholder="0"
            help={t('userSettings.executor.fields.maxIterations.help')}
            onCommit={(value) => updateExecutorField(
              'max_iterations',
              value === null ? 0 : Math.min(Math.max(value, 0), MAX_TOOL_RECURSION_ITERATIONS),
            )}
          />
          <ExecutorNumberField
            label={t('userSettings.executor.fields.maxRecursiveIterations.label')}
            value={executorConfig.max_recursive_iterations}

            emptyCommitValue={0}
            min={0}
            max={10000}
            placeholder="0"
            help={t('userSettings.executor.fields.maxRecursiveIterations.help')}
            onCommit={(value) => updateExecutorField('max_recursive_iterations', value ?? 0)}
          />
          <ExecutorNumberField
            label={t('userSettings.executor.fields.maxSelfInvokes.label')}
            value={executorConfig.max_self_invokes}

            emptyCommitValue={100}
            min={1}
            max={1000}
            placeholder="100"
            help={t('userSettings.executor.fields.maxSelfInvokes.help')}
            onCommit={(value) => updateExecutorField('max_self_invokes', value ?? 100)}
          />
          <ExecutorNumberField
            label={t('userSettings.executor.fields.maxMessagePreviewLength.label')}
            value={executorConfig.max_message_preview_length}

            emptyCommitValue={200}
            min={50}
            max={1000}
            placeholder="200"
            help={t('userSettings.executor.fields.maxMessagePreviewLength.help')}
            onCommit={(value) => updateExecutorField('max_message_preview_length', value ?? 200)}
          />
        </div>
      </ExecutorSectionCard>

      <ExecutorSectionCard
        icon={Timer}
        eyebrow={t('userSettings.executor.eyebrowLatency')}
        title={t('userSettings.executor.sections.timeout')}
        description={t('userSettings.executor.timeoutDescription')}
      >
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <ExecutorNumberField
            label={t('userSettings.executor.fields.toolExecutionTimeout.label')}
            value={executorConfig.tool_execution_timeout}

            emptyCommitValue={null}
            min={0}
            placeholder="30"
            help={t('userSettings.executor.fields.toolExecutionTimeout.help')}
            onCommit={(value) => updateExecutorField('tool_execution_timeout', value ?? undefined)}
          />
          <ExecutorNumberField
            label={t('userSettings.executor.fields.llmRequestTimeout.label')}
            value={executorConfig.llm_request_timeout}

            emptyCommitValue={null}
            min={0}
            placeholder="600"
            help={t('userSettings.executor.fields.llmRequestTimeout.help')}
            onCommit={(value) => updateExecutorField('llm_request_timeout', value ?? undefined)}
          />
        </div>
      </ExecutorSectionCard>

      <ExecutorSectionCard
        icon={MessageSquareText}
        eyebrow={t('userSettings.executor.eyebrowPayload')}
        title={t('userSettings.executor.sections.messageLimits')}
        description={t('userSettings.executor.messageLimitsDescription')}
      >
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <ExecutorNumberField
            label={t('userSettings.executor.fields.maxLogSummaryLength.label')}
            value={executorConfig.max_log_summary_length}

            emptyCommitValue={null}
            min={100}
            max={500000}
            placeholder="50000"
            onCommit={(value) => updateExecutorField('max_log_summary_length', value ?? undefined)}
          />
          <ExecutorNumberField
            label={t('userSettings.executor.fields.maxToolResultLength.label')}
            value={executorConfig.max_tool_result_length}

            emptyCommitValue={null}
            min={100}
            max={10000000}
            placeholder="1000000"
            onCommit={(value) => updateExecutorField('max_tool_result_length', value ?? undefined)}
          />
        </div>
      </ExecutorSectionCard>
    </div>
  )
}

function normalizeConfiguredToolIterationLimit(value: number | null | undefined): number {
  if (value === null || value === undefined || !Number.isFinite(value)) return 0
  return Math.min(Math.max(Math.trunc(value), 0), MAX_TOOL_RECURSION_ITERATIONS)
}

function formatLimit(value: number | undefined, unlimitedLabel: string): string | number {
  if (value === undefined || value === null || value === 0) return unlimitedLabel
  return value
}

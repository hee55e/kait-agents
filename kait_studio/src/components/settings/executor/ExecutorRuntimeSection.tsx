import { AlertCircle, Loader2, Radio, ShieldAlert, Zap } from 'lucide-react'
import clsx from 'clsx'

import type { ExecutorConfig, RuntimeFlags } from '../../../api/client'
import { useTranslation } from '../../../locales'
import { SettingsToggleRow } from '../shared/SettingsSwitch'
import { ExecutorInlineBadge, ExecutorNumberField, ExecutorSectionCard } from './ExecutorSettingPrimitives'
import type { CommunicationModeType } from './executorSettingsTypes'

interface ExecutorRuntimeSectionProps {
  executorConfig: ExecutorConfig
  loadingRuntimeFlags: boolean
  runtimeFlags: RuntimeFlags | null
  savingRuntimeFlags: boolean
  communicationModeState: CommunicationModeType
  updateExecutorField: <K extends keyof ExecutorConfig>(field: K, value: ExecutorConfig[K]) => void
  onToggleLocalUnrestrictedSandbox: () => void | Promise<void>
  onSetCommunicationMode: (mode: CommunicationModeType) => void
}

export default function ExecutorRuntimeSection({
  executorConfig,
  loadingRuntimeFlags,
  runtimeFlags,
  savingRuntimeFlags,
  communicationModeState,
  updateExecutorField,
  onToggleLocalUnrestrictedSandbox,
  onSetCommunicationMode,
}: ExecutorRuntimeSectionProps) {
  const { t } = useTranslation()

  const localSandboxDisabled = savingRuntimeFlags || runtimeFlags?.profile !== 'client_local'

  return (
    <div className="space-y-4">
      {loadingRuntimeFlags ? (
        <div className="flex items-center gap-2 rounded-[18px] border border-ide-border/60 px-3.5 py-3 text-sm text-ide-muted">
          <Loader2 size={16} className="animate-spin" />
          {t('userSettings.executor.loadingRuntimeFlags')}
        </div>
      ) : null}

      {runtimeFlags ? (
        <ExecutorSectionCard
          icon={ShieldAlert}
          eyebrow={t('userSettings.executor.eyebrowSafety')}
          title={t('userSettings.executor.localUnrestricted.title')}
          description={t('userSettings.executor.localUnrestricted.description')}
          aside={(
            <ExecutorInlineBadge tone={runtimeFlags.local_unrestricted_sandbox ? 'danger' : 'neutral'}>
              {runtimeFlags.local_unrestricted_sandbox ? t('userSettings.executor.statusUnrestricted') : t('userSettings.executor.statusSandboxed')}
            </ExecutorInlineBadge>
          )}
        >
          <div className="space-y-3">
            <SettingsToggleRow
              title={t('userSettings.executor.localUnrestricted.toggleTitle')}
              description={runtimeFlags.profile === 'client_local'
                ? t('userSettings.executor.localUnrestricted.toggleDescription')
                : t('userSettings.executor.localUnrestricted.profileRestricted', { profile: runtimeFlags.profile })}
              checked={runtimeFlags.local_unrestricted_sandbox}
              onChange={() => { void onToggleLocalUnrestrictedSandbox() }}
              disabled={localSandboxDisabled}
              tone="danger"
            />

            {runtimeFlags.persisted === false ? (
              <div className="rounded-[18px] border border-ide-border/60 px-3.5 py-3 text-[12px] leading-5">
                {t('userSettings.executor.localUnrestricted.notPersisted')}
              </div>
            ) : null}

            <div className="rounded-[20px] border p-3.5">
              <div className="flex items-start gap-2.5">
                <AlertCircle size={15} className="mt-0.5 shrink-0 text-ide-error" />
                <div className="text-xs leading-5 text-ide-text">
                  <p className="font-semibold text-ide-error">{t('userSettings.executor.localUnrestricted.warningTitle')}</p>
                  <p className="mt-1">
                    {t('userSettings.executor.localUnrestricted.warningDescription')}
                  </p>
                </div>
              </div>
            </div>
          </div>
        </ExecutorSectionCard>
      ) : null}

      <ExecutorSectionCard
        icon={Zap}
        eyebrow={t('userSettings.executor.eyebrowLive')}
        title={t('userSettings.executor.sections.streaming')}
        description={t('userSettings.executor.streamingDescription')}
        aside={(
          <ExecutorInlineBadge tone={(executorConfig.streaming_enabled ?? true) ? 'accent' : 'neutral'}>
            {(executorConfig.streaming_enabled ?? true) ? t('userSettings.executor.statusEnabled') : t('userSettings.executor.statusDisabled')}
          </ExecutorInlineBadge>
        )}
      >
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-[minmax(0,1fr)_180px]">
          <SettingsToggleRow
            title={t('userSettings.executor.fields.streamingEnabled.label')}
            description={t('userSettings.executor.fields.streamingEnabled.help')}
            checked={executorConfig.streaming_enabled ?? true}
            onChange={(checked) => updateExecutorField('streaming_enabled', checked)}
          />
          <ExecutorNumberField
            label={t('userSettings.executor.fields.streamingChunkSize.label')}
            value={executorConfig.streaming_chunk_size}

            emptyCommitValue={null}
            min={10}
            max={1000}
            placeholder="100"
            onCommit={(value) => updateExecutorField('streaming_chunk_size', value ?? undefined)}
          />
        </div>
      </ExecutorSectionCard>

      <ExecutorSectionCard
        icon={Radio}
        eyebrow={t('userSettings.executor.eyebrowTransport')}
        title={t('userSettings.executor.sections.communication')}
        description={t('userSettings.executor.communication.description')}
        aside={<ExecutorInlineBadge tone="neutral">{communicationModeState.toUpperCase()}</ExecutorInlineBadge>}
      >
        <p className="mb-3 text-[12px] leading-5">
          {t('userSettings.executor.communication.scope')}
        </p>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <TransportOption
            title="SSE"
            description={t('userSettings.executor.communication.sseDescription')}
            active={communicationModeState === 'sse'}
            onClick={() => onSetCommunicationMode('sse')}
          />
          <TransportOption
            title="WebSocket"
            description={t('userSettings.executor.communication.websocketDescription')}
            active={communicationModeState === 'websocket'}
            onClick={() => onSetCommunicationMode('websocket')}
          />
        </div>
      </ExecutorSectionCard>
    </div>
  )
}

interface TransportOptionProps {
  title: string
  description: string
  active: boolean
  onClick: () => void
}

function TransportOption({ title, description, active, onClick }: TransportOptionProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={clsx(
        'rounded-[20px] border px-3.5 py-3 text-left transition-colors',
        active
          ? 'border-ide-accent/40 text-ide-text'
          : 'border-ide-border/70 hover:border-ide-accent/30'
      )}
    >
      <div className="flex items-center justify-between gap-3">
        <span className="text-sm font-semibold">{title}</span>
        <span
          className={clsx(
            'flex h-5 w-5 items-center justify-center rounded-full border transition-colors',
            active ? 'border-ide-accent' : 'border-ide-border'
          )}
        >
          {active ? <span className="h-2 w-2 rounded-full bg-ide-accent" /> : null}
        </span>
      </div>
      <p className="mt-1.5 text-[12px] leading-5">{description}</p>
    </button>
  )
}

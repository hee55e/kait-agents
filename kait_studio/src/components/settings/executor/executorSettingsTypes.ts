import type { AttachmentSchema, ExecutorConfig, ExecutorDefaults, RuntimeFlags } from '../../../api/client'
import type { LongInputExternalizationEditableField } from './longInputSettings'

export type CommunicationModeType = 'sse' | 'websocket'

export interface ExecutorSettingsSectionProps {
  loadingExecutor: boolean
  executorConfig: ExecutorConfig | null
  loadingRuntimeFlags: boolean
  runtimeFlags: RuntimeFlags | null
  savingRuntimeFlags: boolean
  communicationModeState: CommunicationModeType
  executorAttachmentSchema: AttachmentSchema | null
  executorDefaults: ExecutorDefaults | null
  savingExecutor: boolean
  updateExecutorField: <K extends keyof ExecutorConfig>(field: K, value: ExecutorConfig[K]) => void
  updateExecutorAttachmentMaxChars: (value: number | null) => void
  updateExecutorParserSetting: (key: string, value: boolean) => void
  updateLongInputExternalizationSetting: (
    field: LongInputExternalizationEditableField,
    value: boolean | number | null,
  ) => void
  onToggleLocalUnrestrictedSandbox: () => void | Promise<void>
  onSetCommunicationMode: (mode: CommunicationModeType) => void
  onSaveExecutorConfig: () => void | Promise<void>
  onResetExecutorConfig: () => void | Promise<void>
}

import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent } from 'react'
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  CircleDashed,
  Database,
  FileText,
  Image as ImageIcon,
  Inbox,
  Info,
  KeyRound,
  ListChecks,
  Loader2,
  Mic,
  PencilLine,
  Plus,
  Power,
  RefreshCw,
  Route,
  Save,
  Sparkles,
  Star,
  Trash2,
  Type,
  Video,
  Volume2,
  XCircle,
  type LucideIcon,
} from 'lucide-react'
import clsx from 'clsx'

import apiClient from '../../api/client'
import { useTranslation, type TranslationKey } from '../../locales'
import useStore from '../../stores/useStore'
import type { ConnectorProfileUseSiteContext } from '../../stores/uiStore'
import { getConnectorApiErrorMessage } from './shared/apiError'
import { ConnectorStatusToast } from './shared/ConnectorStatusToast'
import { useConnectorFeedback } from './shared/useConnectorFeedback'
import { findConnectorEnvVariable, listConnectorEnvVariables, upsertConnectorEnvVariables, type ConnectorEnvUpsertEntry } from './shared/userEnvStore'
import { isRedactedEnvPlaceholder, type ConnectorEnvVariable } from './shared/envVariables'
import { subscribeUserEnvChanged } from '../../stores/envStore'
import type { ProviderCredentialOAuthProfile } from '../../api/providerCredentials.contract'
import { useProviderOAuthProfileLoadLifecycle, subscribeProviderOAuthRefresh, type ProviderOAuthRefreshEvent } from '../../services/providerOAuthFlow'
import { duplicateOAuthProfileIds, formatOAuthProfileOptionLabel } from '../../utils/oauthProfilePresentation'
import XbrushModelParameterFields from './XbrushModelParameterFields'
import GenerateProviderSettings, { resolveGenerateModelPresentation, resolveGenerateSchemaFieldNames } from './GenerateProviderSettings'
import {
  type GenerateActionScope,
  type GenerateCapabilityStatus,
  type GenerateToolPayload,
  type GenerateSlot,
  type GenerateEngineOptions,
  type GenerateEngineOptionChoice,
  type GenerateEngineOptionDescriptor,
  type GenerateEngineDescriptor,
  type GenerateCredentialEnvKey,
  type GenerateBindingSet,
  type GenerateCapabilityRow,
  type GenerateSlotRow,
  type GenerateTaskSummary,
  SLOT_ORDER,
  isRecord,
  toNonEmptyString,
  toBoolean,
  normalizeBindingSet,
  normalizeBindingSets,
  normalizeCapabilityRows,
  reconcileOpenAIAuthCapabilityRows,
  normalizeSlotRows,
  normalizeGenerateTaskList,
  isTerminalUnseenTask,
} from './shared/generateContract'
import {
  type GenerateEditorState,
  buildEditorState,
  buildEmptyEditorState,
  sanitizeCredentialDraftEnvKey,
  resolveInitialCredentialDraftEnvKey,
  resolveCredentialDraftEnvKey,
  resolveCredentialEnvKeyForPersistence,
  pruneEngineEnvKeyRefsForEditor,
  pruneEngineOptionsForEditor,
  buildSlotSelectionsPayload,
  buildBindingSetUpsertPayload,
  buildEditorPersistenceFingerprint,
  buildEditorCapabilityFingerprint,
  mergeCredentialRefDrafts,
  OPENAI_IMAGE_ENGINE_ID,
  type GenerateOpenAIAuthMode,
  readOpenAIImageAuthMode,
  readOpenAIImageOAuthProfileId,
  readOpenAIImageOAuthResponsesModel,
  patchOpenAIImageAuth,
  patchOpenAIImageOAuthResponsesModel,
  isOpenAIImageOAuthMode,
  getOpenAIImageAuthValidationIssue,
} from './shared/generateBindingEditor'
import {
  OPENAI_AUDIO_ENV_KEY,
  OPENAI_STT_SUGGESTED_MODELS,
  OPENAI_TTS_SUGGESTED_MODELS,
  OPENAI_TTS_SUGGESTED_VOICES,
  openAIAudioSlotFor,
  patchOpenAIAudioOption,
  readOpenAIAudioOption,
  resolveOpenAIAudioAuthRoute,
  seedOpenAIAudioEngineOptions,
} from './shared/openAIAudioEngines'


interface GenerateProviderModelOption {
  id: string
  displayName: string
}

interface GenerateEngineOptionCatalogState {
  choices: GenerateEngineOptionChoice[]
  loading: boolean
  loaded: boolean
  error: string | null
  errorTone: 'warning' | 'error' | null
  hasMore: boolean
  nextPageToken: string | null
}

function normalizeProviderModelOptions(value: unknown): GenerateProviderModelOption[] {
  if (!Array.isArray(value)) return []
  const seen = new Set<string>()
  return value.flatMap((item) => {
    if (typeof item === 'string') {
      const id = item.trim()
      if (!id || seen.has(id)) return []
      seen.add(id)
      return [{ id, displayName: id }]
    }
    if (!isRecord(item)) return []
    const id = toNonEmptyString(item.id) || toNonEmptyString(item.name)
    if (!id || seen.has(id)) return []
    seen.add(id)
    return [{ id, displayName: toNonEmptyString(item.display_name) || toNonEmptyString(item.label) || id }]
  })
}

class GenerateActionError extends Error {
  readonly code: string | null
  readonly detail: Record<string, unknown> | null

  constructor(message: string, payload: Record<string, unknown>) {
    super(message)
    this.name = 'GenerateActionError'
    const publicError = isRecord(payload.error) ? payload.error : null
    this.code = toNonEmptyString(publicError?.code)
      || toNonEmptyString(publicError?.error_code)
      || toNonEmptyString(payload.error_code)
    this.detail = isRecord(publicError?.details)
      ? publicError.details
      : isRecord(publicError?.detail)
        ? publicError.detail
        : isRecord(payload.detail)
          ? payload.detail
          : null
  }
}

interface GenerateConnectorPanelProps {
  embedded?: boolean
  platform?: boolean
  connector?: {
    id?: string
    metadata?: Record<string, unknown> | null
  } | null
  onProcessorActivate?: (bindingSetName: string) => Promise<void> | void
  processorActivationLabel?: string
  useSiteContext?: ConnectorProfileUseSiteContext
}

interface GenerateSelectedNodeSnapshot {
  id?: string
  data?: {
    processorId?: string | null
    processor_id?: string | null
  } | null
}

interface GenerateCredentialEditorState {
  slot: GenerateSlot
  engineId: string
  engineLabel: string
  items: GenerateCredentialKeyDescriptor[]
  draftRefs: Record<string, string>
  secretDrafts: Record<string, string>
  baseUrlDrafts: Record<string, string>
  savedEnvVariables: ConnectorEnvVariable[]
}
const SLOT_LABEL_KEYS: Record<GenerateSlot, TranslationKey> = {
  IMAGE: 'generateConnector.slots.IMAGE',
  VIDEO: 'generateConnector.slots.VIDEO',
  AUDIO: 'generateConnector.slots.AUDIO',
  TTS: 'generateConnector.slots.TTS',
  STT: 'generateConnector.slots.STT',
}
const CAPABILITY_STATUS_LABEL_KEYS: Record<GenerateCapabilityStatus, TranslationKey> = {
  available: 'generateConnector.statuses.available',
  configured_but_blocked: 'generateConnector.statuses.configured_but_blocked',
  supported_but_unconfigured: 'generateConnector.statuses.supported_but_unconfigured',
  unsupported: 'generateConnector.statuses.unsupported',
}
// Theme-aware status tokens. `bg-ide-*/NN` and `border-ide-*/NN` emit no CSS at all
// (the ide palette colours are bare `var(--x)`, so Tailwind drops the alpha modifier),
// which rendered these pills as bare coloured text with no surface or hairline.
const CAPABILITY_STATUS_CLASSES: Record<GenerateCapabilityStatus, string> = {
  available: 'border-[var(--status-success-border)] bg-[var(--status-success-surface)] text-[var(--status-success-text)]',
  configured_but_blocked: 'border-[var(--status-warning-border)] bg-[var(--status-warning-surface)] text-[var(--status-warning-text)]',
  supported_but_unconfigured: 'border-[var(--status-info-border)] bg-[var(--status-info-surface)] text-[var(--status-info-text)]',
  unsupported: 'border-[var(--status-neutral-border)] bg-[var(--status-neutral-surface)] text-[var(--status-neutral-text)]',
}
const SLOT_VISUALS: Record<GenerateSlot, { Icon: LucideIcon }> = {
  IMAGE: { Icon: ImageIcon },
  VIDEO: { Icon: Video },
  AUDIO: { Icon: Volume2 },
  TTS: { Icon: Type },
  STT: { Icon: Mic },
}
const CAPABILITY_STATUS_ICONS: Record<GenerateCapabilityStatus, LucideIcon> = {
  available: CheckCircle2,
  configured_but_blocked: AlertTriangle,
  supported_but_unconfigured: CircleDashed,
  unsupported: XCircle,
}

function normalizeEngineOptionChoices(value: unknown): GenerateEngineOptionChoice[] {
  if (!Array.isArray(value)) return []
  const choices: GenerateEngineOptionChoice[] = []
  value.forEach((item) => {
    if (!isRecord(item)) return
    const optionValue = toNonEmptyString(item.value)
    const label = toNonEmptyString(item.label)
    if (!optionValue || !label) return
    const choice: GenerateEngineOptionChoice = { value: optionValue, label }
    if (isRecord(item.metadata)) choice.metadata = item.metadata
    choices.push(choice)
  })
  return choices
}

function mergeEngineOptionChoices(
  current: GenerateEngineOptionChoice[],
  incoming: GenerateEngineOptionChoice[],
): GenerateEngineOptionChoice[] {
  const merged = new Map(current.map((choice) => [choice.value, choice]))
  incoming.forEach((choice) => merged.set(choice.value, choice))
  return Array.from(merged.values())
}

function buildEngineOptionCatalogKey(engineId: string, optionName: string, operation?: string | null): string {
  return `${engineId}:${operation || '_'}:${optionName}`
}


function isOperationScopedXbrushModel(
  engineId: string,
  optionName: string,
  operation?: string | null,
): operation is string {
  return engineId === 'xbrush' && optionName === 'model' && Boolean(operation)
}

function resolveEngineOptionValue(
  engineOptions: GenerateEngineOptions,
  engineId: string,
  optionName: string,
  operation?: string | null,
): string {
  const options = engineOptions[engineId]
  if (isOperationScopedXbrushModel(engineId, optionName, operation)) {
    const models = isRecord(options?.models) ? options.models : {}
    return toNonEmptyString(models[operation]) || ''
  }
  return toNonEmptyString(options?.[optionName]) || ''
}


function resolveXbrushOperationParams(
  engineOptions: GenerateEngineOptions,
  operation?: string | null,
): Record<string, unknown> {
  if (!operation) return {}
  const options = engineOptions.xbrush
  const paramsByOperation = isRecord(options?.params) ? options.params : {}
  const operationParams = paramsByOperation[operation]
  return isRecord(operationParams) ? operationParams : {}
}

function resolveXbrushSelectedModelChoice(
  catalog: GenerateEngineOptionCatalogState | undefined,
  modelId: string,
): GenerateEngineOptionChoice | null {
  if (!modelId) return null
  return catalog?.choices.find((choice) => choice.value === modelId) || null
}


function buildEngineOptionFieldId(
  platform: boolean,
  engineId: string,
  optionName: string,
  slot: GenerateSlot,
  operation?: string | null,
): string {
  const operationScope = operation ? `-${operation}` : ''
  return `generate-${platform ? 'platform-' : ''}${engineId}${operationScope}-${optionName}-${slot.toLowerCase()}`
}

function formatEngineOptionChoiceLabel(choice: GenerateEngineOptionChoice): string {
  const category = toNonEmptyString(choice.metadata?.category)
  return category ? `${choice.label} · ${category}` : choice.label
}


function formatEngineOptionName(optionName: string): string {
  return optionName
    .split(/[_\s-]+/)
    .filter(Boolean)
    .map((part) => {
      const normalized = part.toLowerCase()
      if (normalized === 'id') return 'ID'
      if (normalized === 'url') return 'URL'
      return `${part.charAt(0).toUpperCase()}${part.slice(1).toLowerCase()}`
    })
    .join(' ')
}

function resolveEngineOptionDescriptors(
  rows: GenerateCapabilityRow[],
  slot: GenerateSlot,
  engineId: string,
): GenerateEngineOptionDescriptor[] {
  const descriptors = new Map<string, GenerateEngineOptionDescriptor>()
  rows.forEach((row) => {
    const belongsToEngine = row.slot === slot && (
      row.selected_engine?.engine_id === engineId
      || row.resolved_route?.engine_id === engineId
      || row.configure_action?.engine_id === engineId
    )
    if (!belongsToEngine) return

    const requiredOptions = new Set(row.option_readiness?.required_options || [])
    const missingOptions = new Set(row.option_readiness?.missing_options || [])
    const operationScopes = engineId === 'xbrush'
      ? Array.from(new Set([
          row.option_readiness?.operation || '',
          row.configure_action?.operation || '',
          ...(row.operation_readiness?.available_operations || []),
        ].map((value) => value.trim()).filter(Boolean)))
      : []

    if (operationScopes.length > 0) {
      operationScopes.forEach((operation) => {
        const descriptorKey = `${operation}:model`
        const current = descriptors.get(descriptorKey)
        const rowOperation = row.option_readiness?.operation
        descriptors.set(descriptorKey, {
          optionName: 'model',
          operation,
          required: true,
          missing: Boolean(current?.missing || (rowOperation === operation && missingOptions.has('model'))),
          catalogAction: (
            row.configure_action?.option_name === 'model' && row.configure_action.operation === operation
              ? row.configure_action.catalog_action
              : current?.catalogAction
          ) || 'list_engine_options',
        })
      })
      return
    }

    const optionNames = [
      ...requiredOptions,
      ...missingOptions,
      row.configure_action?.option_name || '',
    ].map((value) => value.trim()).filter(Boolean)

    optionNames.forEach((optionName) => {
      const current = descriptors.get(optionName)
      descriptors.set(optionName, {
        optionName,
        required: Boolean(current?.required || requiredOptions.has(optionName)),
        missing: Boolean(current?.missing || missingOptions.has(optionName)),
        catalogAction: (
          row.configure_action?.option_name === optionName
            ? row.configure_action.catalog_action
            : current?.catalogAction
        ) || 'list_engine_options',
      })
    })
  })
  return Array.from(descriptors.values())
}

function formatTaskStatusLabel(status: string): string {
  return status
    .split(/[_\s-]+/)
    .filter(Boolean)
    .map((part) => `${part.charAt(0).toUpperCase()}${part.slice(1).toLowerCase()}`)
    .join(' ') || 'Unknown'
}

function formatTaskTransformLabel(transform?: string | null): string {
  if (!transform) return 'Generate task'
  return formatTransformLabel(transform)
}

function formatAtomicToken(value: string): string {
  const normalized = value.trim().toLowerCase()
  if (!normalized) return value
  if (normalized === 'tts') return 'TTS'
  if (normalized === 'stt') return 'STT'
  if (normalized === 'text') return 'Text'
  if (normalized === 'image') return 'Image'
  if (normalized === 'video') return 'Video'
  if (normalized === 'audio') return 'Audio'
  return normalized
    .split(/[_-]+/)
    .filter(Boolean)
    .map((part) => (part.length <= 4 ? part.toUpperCase() : `${part[0].toUpperCase()}${part.slice(1)}`))
    .join(' ')
}

function formatTransformLabel(transform: string): string {
  const parts = transform.split('->').map((part) => formatAtomicToken(part))
  return parts.join(' → ')
}

function getModalityIcon(value: string | null | undefined): LucideIcon {
  const normalized = value?.trim().toLowerCase() || ''
  if (normalized.includes('image')) return ImageIcon
  if (normalized.includes('video')) return Video
  if (normalized.includes('audio')) return Volume2
  if (normalized.includes('stt')) return Type
  if (normalized.includes('tts') || normalized.includes('text')) return Type
  return Route
}

function getTransformIcons(transform: string): { SourceIcon: LucideIcon; TargetIcon: LucideIcon } {
  const [source, target] = transform.split('->')
  return {
    SourceIcon: getModalityIcon(source),
    TargetIcon: getModalityIcon(target || source),
  }
}

function formatEngineLabel(value: GenerateEngineDescriptor | null | undefined): string {
  return value?.display_name || '—'
}

function findEngineById(candidates: GenerateEngineDescriptor[], engineId: string | null | undefined): GenerateEngineDescriptor | null {
  if (!engineId) return null
  return candidates.find((candidate) => candidate.engine_id === engineId) || null
}

function resolveSelectedProcessorId(): string | null {
  const state = useStore.getState() as { selectedNode?: GenerateSelectedNodeSnapshot | null }
  const selectedNode = state.selectedNode
  return toNonEmptyString(selectedNode?.data?.processorId)
    || toNonEmptyString(selectedNode?.data?.processor_id)
    || null
}

function formatBindingSetLabel(bindingSet: GenerateBindingSet): string {
  return bindingSet.display_name || bindingSet.name
}

function hasSavedCredentialSecret(
  item: GenerateCredentialEnvKey,
  envKeyRef: string,
  savedEnvVariable: ConnectorEnvVariable | undefined,
): boolean {
  return Boolean(
    toNonEmptyString(savedEnvVariable?.value_masked)
    || toNonEmptyString(savedEnvVariable?.value)
    || (envKeyRef === item.env_key_ref && item.present),
  )
}

interface GenerateCredentialKeyDescriptor extends GenerateCredentialEnvKey {
  mode?: string
  source?: string
}

function collectCredentialKeyDescriptors(rows: GenerateCapabilityRow[], engineId: string | null | undefined): GenerateCredentialKeyDescriptor[] {
  if (!engineId) return []
  const byDefaultKey = new Map<string, GenerateCredentialKeyDescriptor>()
  rows
    .filter((row) => row.selected_engine?.engine_id === engineId)
    .forEach((row) => {
      row.credential_readiness?.requirements.forEach((requirement) => {
        requirement.env_keys.forEach((envKey) => {
          const existing = byDefaultKey.get(envKey.default_env_key)
          byDefaultKey.set(envKey.default_env_key, {
            ...envKey,
            mode: requirement.mode,
            source: requirement.source,
            present: Boolean(existing?.present || envKey.present),
          })
        })
      })
    })
  return Array.from(byDefaultKey.values()).sort((a, b) => a.default_env_key.localeCompare(b.default_env_key))
}

function getGenerateActionErrorMessage(payload: Record<string, unknown>, fallback: string): string {
  const error = payload.error
  if (typeof error === 'string') return toNonEmptyString(error) || fallback
  if (isRecord(error)) {
    return toNonEmptyString(error.message)
      || toNonEmptyString(error.error)
      || toNonEmptyString(error.detail)
      || toNonEmptyString(error.code)
      || fallback
  }
  return fallback
}

async function executeGenerateAction(inputs: GenerateToolPayload): Promise<Record<string, unknown>> {
  const response = await apiClient.executeUtcpTool('generate', inputs)
  const payload = isRecord(response.output) ? response.output : {}
  const message = getGenerateActionErrorMessage(payload, response.error || 'Generate action failed')
  if (response.success === false || payload.success === false || payload.ok === false) {
    throw new GenerateActionError(message, payload)
  }
  return payload
}

function GenerateConnectorPanel({
  embedded = false,
  platform = false,
  connector = null,
  onProcessorActivate,
  processorActivationLabel,
  useSiteContext,
}: GenerateConnectorPanelProps) {
  const { t } = useTranslation()
  const useSiteAI = useSiteContext?.aiInstanceId.trim() || null
  const useSiteProcessor = useSiteContext?.processorId.trim() || null
  const useSiteNode = useSiteContext?.nodeId?.trim() || null
  const scoped = Boolean(useSiteContext)
  const scopedSaveLabel = useSiteNode
    ? t('generateConnector.actions.saveForNode')
    : t('generateConnector.actions.saveForProcessor')
  const { error, success, clearAll, showError, showSuccess } = useConnectorFeedback()
  const [loading, setLoading] = useState(true)
  const [initialLoadError, setInitialLoadError] = useState<string | null>(null)
  const hasLoadedPanelRef = useRef(false)
  const [actionPending, setActionPending] = useState(false)
  const [capabilityPending, setCapabilityPending] = useState(false)
  const [bindingSets, setBindingSets] = useState<GenerateBindingSet[]>([])
  const [runtimeBindingSet, setRuntimeBindingSet] = useState<GenerateBindingSet | null>(null)
  const [selectedBindingSetName, setSelectedBindingSetName] = useState<string | null>(null)
  const [inspectedBindingSetName, setInspectedBindingSetName] = useState<string | null>(null)
  const [capabilityRows, setCapabilityRows] = useState<GenerateCapabilityRow[]>([])
  const [slotRows, setSlotRows] = useState<GenerateSlotRow[]>([])
  const [editor, setEditor] = useState<GenerateEditorState>(buildEmptyEditorState())
  const [editorBaseline, setEditorBaseline] = useState<GenerateEditorState>(buildEmptyEditorState())
  const [editorBaselineSignature, setEditorBaselineSignature] = useState(() => buildEditorPersistenceFingerprint(buildEmptyEditorState()))
  const [capabilityProjectionSignature, setCapabilityProjectionSignature] = useState(() => buildEditorCapabilityFingerprint(buildEmptyEditorState()))
  const [credentialEditor, setCredentialEditor] = useState<GenerateCredentialEditorState | null>(null)
  const [credentialPending, setCredentialPending] = useState(false)
  const [openAIOAuthProfiles, setOpenAIOAuthProfiles] = useState<ProviderCredentialOAuthProfile[]>([])
  const [openAIOAuthProfilesLoading, setOpenAIOAuthProfilesLoading] = useState(false)
  const [openAIOAuthProfilesError, setOpenAIOAuthProfilesError] = useState<string | null>(null)
  const [openAIProviderModels, setOpenAIProviderModels] = useState<GenerateProviderModelOption[]>([])
  const [openAIProviderModelsLoading, setOpenAIProviderModelsLoading] = useState(false)
  const [openAIProviderModelsError, setOpenAIProviderModelsError] = useState<string | null>(null)

  const [engineOptionCatalogs, setEngineOptionCatalogs] = useState<Record<string, GenerateEngineOptionCatalogState>>({})
  const [generateTasks, setGenerateTasks] = useState<GenerateTaskSummary[]>([])

  const selectedBindingSet = useMemo(
    () => bindingSets.find((item) => item.name === selectedBindingSetName) || null,
    [bindingSets, selectedBindingSetName],
  )

  // Draft auth changes must not keep a saved API-key-ready projection green.
  const displayedCapabilityRows = useMemo(
    () => reconcileOpenAIAuthCapabilityRows(capabilityRows, editor.engineOptions),
    [capabilityRows, editor],
  )
  const capabilityCounts = useMemo(() => {
    return displayedCapabilityRows.reduce<Record<GenerateCapabilityStatus, number>>((acc, row) => {
      acc[row.status] += 1
      return acc
    }, {
      available: 0,
      configured_but_blocked: 0,
      supported_but_unconfigured: 0,
      unsupported: 0,
    })
  }, [displayedCapabilityRows])

  const slotRowsBySlot = useMemo(() => {
    const map = new Map<GenerateSlot, GenerateSlotRow>()
    slotRows.forEach((row) => map.set(row.slot, row))
    return map
  }, [slotRows])


  const engineOptionCatalogRequests = useMemo(() => {
    const requests = new Map<string, { engineId: string; optionName: string; operation?: string; catalogAction: string }>()
    SLOT_ORDER.forEach((slot) => {
      const engineId = editor.slotSelections[slot]
      if (!engineId) return
      resolveEngineOptionDescriptors(capabilityRows, slot, engineId).forEach((descriptor) => {
        if (engineId === OPENAI_IMAGE_ENGINE_ID && isOpenAIImageOAuthMode(readOpenAIImageAuthMode(editor)) && descriptor.optionName === 'model') return
        const catalogKey = buildEngineOptionCatalogKey(engineId, descriptor.optionName, descriptor.operation)
        requests.set(catalogKey, {
          engineId,
          optionName: descriptor.optionName,
          operation: descriptor.operation,
          catalogAction: descriptor.catalogAction,
        })
      })
    })
    return Array.from(requests.values())
  }, [capabilityRows, editor])

  const taskCounts = useMemo(() => {
    return generateTasks.reduce(
      (acc, task) => {
        if (isTerminalUnseenTask(task)) acc.unseen += 1
        if (!['completed', 'failed', 'timeout', 'cancelled', 'expired'].includes(task.status)) acc.active += 1
        return acc
      },
      { active: 0, unseen: 0 },
    )
  }, [generateTasks])


  const editorPersistenceSignature = useMemo(() => buildEditorPersistenceFingerprint(editor), [editor])
  const editorCapabilitySignature = useMemo(() => buildEditorCapabilityFingerprint(editor), [editor])
  const hasUnsavedChanges = editorPersistenceSignature !== editorBaselineSignature
  const capabilityProjectionStale = editorCapabilitySignature !== capabilityProjectionSignature
  const openAIAuthMode = readOpenAIImageAuthMode(editor)
  const openAIOAuthProfileId = readOpenAIImageOAuthProfileId(editor)
  const openAIOAuthResponsesModel = readOpenAIImageOAuthResponsesModel(editor)
  const openAIOAuthEnabled = editor.slotSelections.IMAGE === OPENAI_IMAGE_ENGINE_ID && isOpenAIImageOAuthMode(openAIAuthMode)
  const openAIAuthChoice = isOpenAIImageOAuthMode(openAIAuthMode) ? 'oauth' : openAIAuthMode || ''
  const duplicateOpenAIOAuthProfileIds = useMemo(() => duplicateOAuthProfileIds(openAIOAuthProfiles), [openAIOAuthProfiles])
  const selectedOpenAIOAuthProfile = useMemo(
    () => openAIOAuthProfiles.find((profile) => profile.id === openAIOAuthProfileId) || null,
    [openAIOAuthProfileId, openAIOAuthProfiles],
  )
  const { loadProfiles: loadOpenAIOAuthProfiles } = useProviderOAuthProfileLoadLifecycle({
    provider: 'openai',
    authMode: isOpenAIImageOAuthMode(openAIAuthMode) ? openAIAuthMode : 'oauth',
    enabled: openAIOAuthEnabled,
    ownerKey: selectedBindingSetName || editor.name || 'generate-draft',
  })

  const fetchBindingSets = useCallback(async (): Promise<GenerateBindingSet[]> => {
    const payload = await executeGenerateAction({ action: 'list_binding_sets' })
    const data = isRecord(payload.data) ? payload.data : {}
    return normalizeBindingSets(data.binding_sets)
  }, [])

  const fetchCapabilities = useCallback(async (bindingSetName?: string | null) => {
    const payload = await executeGenerateAction(
      bindingSetName
        ? { action: 'capabilities', binding_set: bindingSetName, options: { view: 'full' } }
        : { action: 'capabilities', options: { view: 'full' } },
    )
    const data = isRecord(payload.data) ? payload.data : {}
    return {
      bindingSet: normalizeBindingSet(data.binding_set),
      rows: reconcileOpenAIAuthCapabilityRows(normalizeCapabilityRows(data.transforms), normalizeBindingSet(data.binding_set)?.engine_options || {}),
      slots: normalizeSlotRows(data.slots),
    }
  }, [])

  const fetchBindingSet = useCallback(async (bindingSetName: string): Promise<GenerateBindingSet> => {
    const payload = await executeGenerateAction({ action: 'get_binding_set', binding_set: bindingSetName })
    const bindingSet = normalizeBindingSet(isRecord(payload.data) ? payload.data : null)
    if (!bindingSet) {
      throw new Error(t('generateConnector.messages.selectFailed'))
    }
    return bindingSet
  }, [t])

  const fetchTaskQueue = useCallback(async (): Promise<GenerateTaskSummary[]> => {
    const payload = await executeGenerateAction({
      action: 'list_tasks',
      options: {
        scope: 'session',
        status: ['accepted', 'queued', 'running', 'submitted', 'provider_waiting', 'materializing', 'completed', 'failed', 'timeout'],
        unseen_only: false,
        limit: 8,
        view: 'summary',
      },
    })
    const data = isRecord(payload.data) ? payload.data : {}
    return normalizeGenerateTaskList(data.tasks)
  }, [])

  const loadPanel = useCallback(async (preferredBindingSetName?: string | null) => {
    setLoading(true)
    if (!hasLoadedPanelRef.current) setInitialLoadError(null)
    try {
      let scopeBinding: string | null = null
      let scopeBindings: GenerateBindingSet[] | null = null
      if (scoped) {
        if (!useSiteAI || !useSiteProcessor || !onProcessorActivate) throw new Error('Exact Generate use-site authority is required.')
        const preview = await apiClient.previewEffectiveConnectorProfile({
          ai_instance_id: useSiteAI, processor_id: useSiteProcessor, node_id: useSiteNode,
          connector_ids: ['native-generate'],
        })
        if (preview.ai_instance_id !== useSiteAI || preview.processor_id !== useSiteProcessor
          || (preview.node_id || null) !== useSiteNode || !isRecord(preview.configs?.['native-generate']?.generate?.config)) {
          throw new Error('Generate preview does not match the requested use-site authority.')
        }
        scopeBinding = toNonEmptyString(preview.configs['native-generate'].generate.config.preferred_binding_set)
        if (!scopeBinding) {
          const [processor, bindings] = await Promise.all([apiClient.getProcessor(useSiteProcessor), fetchBindingSets()])
          scopeBindings = bindings
          const config = isRecord(processor.config?.generate) ? processor.config.generate : {}
          const reference = toNonEmptyString(config.active_binding_set_id) || toNonEmptyString(config.active_binding_set)
          scopeBinding = bindings.find((binding) => binding.binding_set_id === reference || binding.name === reference)?.name || null
        }
      }
      const [bindingSetList, runtimeCapabilities] = await Promise.all([
        scopeBindings ? Promise.resolve(scopeBindings) : fetchBindingSets(),
        fetchCapabilities(scopeBinding),
      ])
      setBindingSets(bindingSetList)
      setRuntimeBindingSet(runtimeCapabilities.bindingSet)

      const targetBindingSetName = preferredBindingSetName
        ?? runtimeCapabilities.bindingSet?.name
        ?? bindingSetList[0]?.name
        ?? null

      if (!targetBindingSetName) {
        const taskQueue = await fetchTaskQueue().catch(() => [])
        setGenerateTasks(taskQueue)
        setSelectedBindingSetName(null)
        setInspectedBindingSetName(runtimeCapabilities.bindingSet?.name || null)
        setCapabilityRows(runtimeCapabilities.rows)
        setSlotRows(runtimeCapabilities.slots)
        const nextEditor = buildEmptyEditorState(runtimeCapabilities.bindingSet)
        setEditor(nextEditor)
        setEditorBaselineSignature(buildEditorPersistenceFingerprint(nextEditor))
        setEditorBaseline(nextEditor)
        setCapabilityProjectionSignature(buildEditorCapabilityFingerprint(nextEditor))
        hasLoadedPanelRef.current = true
        setInitialLoadError(null)
        return
      }

      const [bindingSet, targetCapabilities] = await Promise.all([
        fetchBindingSet(targetBindingSetName),
        targetBindingSetName === runtimeCapabilities.bindingSet?.name
          ? Promise.resolve(runtimeCapabilities)
          : fetchCapabilities(targetBindingSetName),
      ])
      const taskQueue = await fetchTaskQueue().catch(() => [])


      setSelectedBindingSetName(bindingSet.name)
      setInspectedBindingSetName(targetCapabilities.bindingSet?.name || bindingSet.name)
      setGenerateTasks(taskQueue)
      setCapabilityRows(targetCapabilities.rows)
      setSlotRows(targetCapabilities.slots)
      const nextEditor = buildEditorState(bindingSet, 'existing')
      setEditor(nextEditor)
      setEditorBaselineSignature(buildEditorPersistenceFingerprint(nextEditor))
      setEditorBaseline(nextEditor)
      setCapabilityProjectionSignature(buildEditorCapabilityFingerprint(nextEditor))
      hasLoadedPanelRef.current = true
      setInitialLoadError(null)
    } catch (err) {
      const message = getConnectorApiErrorMessage(err, t('generateConnector.messages.loadFailed'))
      if (hasLoadedPanelRef.current) {
        showError(message)
      } else {
        setInitialLoadError(message)
      }
    } finally {
      setLoading(false)
    }
  }, [fetchBindingSet, fetchBindingSets, fetchCapabilities, fetchTaskQueue, showError, t, scoped, useSiteAI, useSiteProcessor, useSiteNode, onProcessorActivate])

  useEffect(() => {
    void loadPanel()
  }, [loadPanel])

  useEffect(() => {
    return subscribeUserEnvChanged(() => {
      // A card can be saved in chat while the user is still choosing a voice.
      // Mark readiness stale instead of replacing a draft with the saved binding.
      if (hasUnsavedChanges || credentialEditor) {
        setCapabilityProjectionSignature('')
        return
      }
      void loadPanel(selectedBindingSetName)
    })
  }, [loadPanel, selectedBindingSetName, hasUnsavedChanges, credentialEditor])

  const refreshOpenAIOAuthProfiles = useCallback(async () => {
    if (!openAIOAuthEnabled) {
      setOpenAIOAuthProfiles([])
      setOpenAIOAuthProfilesError(null)
      setOpenAIOAuthProfilesLoading(false)
      return
    }
    setOpenAIOAuthProfilesLoading(true)
    setOpenAIOAuthProfilesError(null)
    await loadOpenAIOAuthProfiles({
      onProfiles: (profiles) => {
        setOpenAIOAuthProfiles(profiles)
        setOpenAIOAuthProfilesLoading(false)
      },
      onError: () => {
        setOpenAIOAuthProfiles([])
        setOpenAIOAuthProfilesError(t('generateConnector.openAIAuth.profileLoadFailed'))
        setOpenAIOAuthProfilesLoading(false)
      },
    })
  }, [loadOpenAIOAuthProfiles, openAIOAuthEnabled, t])

  useEffect(() => {
    void refreshOpenAIOAuthProfiles()
  }, [refreshOpenAIOAuthProfiles])

  useEffect(() => subscribeProviderOAuthRefresh((event: ProviderOAuthRefreshEvent) => {
    if (!openAIOAuthEnabled || (event.provider && event.provider !== 'openai')) return
    if (event.status === 'error') {
      setOpenAIOAuthProfilesError(event.message || t('generateConnector.openAIAuth.profileLoadFailed'))
      return
    }
    void refreshOpenAIOAuthProfiles()
  }), [openAIOAuthEnabled, refreshOpenAIOAuthProfiles, t])

  useEffect(() => {
    let cancelled = false
    if (!openAIOAuthEnabled) {
      setOpenAIProviderModels([])
      setOpenAIProviderModelsError(null)
      setOpenAIProviderModelsLoading(false)
      return () => { cancelled = true }
    }
    setOpenAIProviderModelsLoading(true)
    setOpenAIProviderModelsError(null)
    void apiClient.getProviderSchema('openai', openAIOAuthResponsesModel || null, 'device_code')
      .then((schema) => {
        if (cancelled) return
        setOpenAIProviderModels(normalizeProviderModelOptions(schema.supported_models || schema.models))
      })
      .catch(() => {
        if (cancelled) return
        setOpenAIProviderModels([])
        setOpenAIProviderModelsError(t('generateConnector.openAIAuth.modelListFailed'))
      })
      .finally(() => {
        if (!cancelled) setOpenAIProviderModelsLoading(false)
      })
    return () => { cancelled = true }
  }, [openAIOAuthEnabled, openAIOAuthResponsesModel, t])

  const handleFieldChange = <K extends keyof GenerateEditorState>(key: K, value: GenerateEditorState[K]) => {
    setEditor((prev) => ({ ...prev, [key]: value }))
  }

  const handleSelectSlotEngine = (slot: GenerateSlot, engineId: string | null) => {
    setEditor((prev) => {
      const previousEngineId = prev.slotSelections[slot]
      const nextEngineOptions = { ...prev.engineOptions }
      const previousEngineStillSelected = previousEngineId
        ? Object.entries(prev.slotSelections).some(([otherSlot, selectedEngineId]) => (
            otherSlot !== slot && selectedEngineId === previousEngineId
          ))
        : false
      if (previousEngineId && previousEngineId !== engineId && !previousEngineStillSelected) {
        delete nextEngineOptions[previousEngineId]
      }
      // A newly chosen OpenAI speech engine starts from its documented defaults;
      // an already-saved configuration is never rewritten here.
      const seededEngineOptions = seedOpenAIAudioEngineOptions(nextEngineOptions, engineId)
      return {
        ...prev,
        slotSelections: {
          ...prev.slotSelections,
          [slot]: engineId,
        },
        engineOptions: seededEngineOptions,
      }
    })
    setCredentialEditor((current) => (current?.slot === slot && current.engineId !== engineId ? null : current))
  }

  const handleEngineOptionChange = (
    engineId: string,
    optionName: string,
    value: unknown | undefined,
    operation?: string | null,
  ) => {
    setEditor((prev) => {
      const nextEngineOptions = { ...prev.engineOptions }
      const nextOptions = { ...(nextEngineOptions[engineId] || {}) }
      const normalizedValue = typeof value === 'string' ? toNonEmptyString(value) : value
      if (isOperationScopedXbrushModel(engineId, optionName, operation)) {
        const nextModels = isRecord(nextOptions.models) ? { ...nextOptions.models } : {}
        const previousModel = toNonEmptyString(nextModels[operation])
        if (normalizedValue) {
          nextModels[operation] = normalizedValue
        } else {
          delete nextModels[operation]
        }
        if (normalizedValue !== previousModel) {
          const nextParamsByOperation = isRecord(nextOptions.params) ? { ...nextOptions.params } : {}
          delete nextParamsByOperation[operation]
          if (Object.keys(nextParamsByOperation).length > 0) {
            nextOptions.params = nextParamsByOperation
          } else {
            delete nextOptions.params
          }
        }
        if (Object.keys(nextModels).length > 0) {
          nextOptions.models = nextModels
        } else {
          delete nextOptions.models
        }
      } else if (normalizedValue !== undefined && normalizedValue !== null && normalizedValue !== '') {
        nextOptions[optionName] = normalizedValue
      } else {
        delete nextOptions[optionName]
      }
      if (Object.keys(nextOptions).length > 0) {
        nextEngineOptions[engineId] = nextOptions
      } else {
        delete nextEngineOptions[engineId]
      }
      return { ...prev, engineOptions: nextEngineOptions }
    })
  }


  const handleXbrushParameterChange = (
    operation: string,
    parameterName: string,
    value: unknown | undefined,
  ) => {
    setEditor((prev) => {
      const nextEngineOptions = { ...prev.engineOptions }
      const nextOptions = { ...(nextEngineOptions.xbrush || {}) }
      const nextParamsByOperation = isRecord(nextOptions.params) ? { ...nextOptions.params } : {}
      const nextOperationParams = isRecord(nextParamsByOperation[operation])
        ? { ...nextParamsByOperation[operation] }
        : {}
      if (value === undefined || value === null || value === '') {
        delete nextOperationParams[parameterName]
      } else {
        nextOperationParams[parameterName] = value
      }
      if (Object.keys(nextOperationParams).length > 0) {
        nextParamsByOperation[operation] = nextOperationParams
      } else {
        delete nextParamsByOperation[operation]
      }
      if (Object.keys(nextParamsByOperation).length > 0) {
        nextOptions.params = nextParamsByOperation
      } else {
        delete nextOptions.params
      }
      if (Object.keys(nextOptions).length > 0) {
        nextEngineOptions.xbrush = nextOptions
      } else {
        delete nextEngineOptions.xbrush
      }
      return { ...prev, engineOptions: nextEngineOptions }
    })
  }

  const loadEngineOptionCatalog = useCallback(async (
    engineId: string,
    optionName: string,
    operation?: string | null,
    pageToken?: string | null,
  ) => {
    const catalogKey = buildEngineOptionCatalogKey(engineId, optionName, operation)
    setEngineOptionCatalogs((current) => ({
      ...current,
      [catalogKey]: {
        choices: pageToken ? current[catalogKey]?.choices || [] : [],
        loading: true,
        loaded: Boolean(pageToken ? current[catalogKey]?.loaded : false),
        error: null,
        errorTone: null,
        hasMore: Boolean(current[catalogKey]?.hasMore),
        nextPageToken: pageToken || null,
      },
    }))
    try {
      const payload = await executeGenerateAction({
        action: 'list_engine_options',
        engine_id: engineId,
        option_name: optionName,
        options: {
          ...(operation ? { operation } : {}),
          page_size: 100,
          ...(pageToken ? { page_token: pageToken } : {}),
        },
      })
      const data = isRecord(payload.data) ? payload.data : {}
      const pagination = isRecord(data.pagination) ? data.pagination : {}
      const choices = normalizeEngineOptionChoices(data.options)
      setEngineOptionCatalogs((current) => ({
        ...current,
        [catalogKey]: {
          choices: pageToken
            ? mergeEngineOptionChoices(current[catalogKey]?.choices || [], choices)
            : choices,
          loading: false,
          loaded: true,
          error: null,
          errorTone: null,
          hasMore: toBoolean(pagination.has_more),
          nextPageToken: toNonEmptyString(pagination.next_page_token),
        },
      }))
    } catch (err) {
      const supportsManualVoiceId = engineId === 'elevenlabs_tts'
        && optionName === 'voice_id'
        && err instanceof GenerateActionError
        && err.code === 'voice_catalog_permission_missing'
        && err.detail?.required_permission === 'voices_read'
        && err.detail?.manual_voice_id_supported === true
      setEngineOptionCatalogs((current) => ({
        ...current,
        [catalogKey]: {
          choices: current[catalogKey]?.choices || [],
          loading: false,
          loaded: true,
          error: supportsManualVoiceId
            ? t('generateConnector.engineOptions.catalogPermissionMissing')
            : getConnectorApiErrorMessage(err, t('generateConnector.engineOptions.loadFailed')),
          errorTone: supportsManualVoiceId ? 'warning' : 'error',
          hasMore: Boolean(current[catalogKey]?.hasMore),
          nextPageToken: current[catalogKey]?.nextPageToken || null,
        },
      }))
    }
  }, [t])

  useEffect(() => {
    engineOptionCatalogRequests.forEach(({ engineId, optionName, operation, catalogAction }) => {
      if (catalogAction !== 'list_engine_options') return
      const catalogKey = buildEngineOptionCatalogKey(engineId, optionName, operation)
      if (!engineOptionCatalogs[catalogKey]) {
        void loadEngineOptionCatalog(engineId, optionName, operation)
      }
    })
  }, [engineOptionCatalogRequests, engineOptionCatalogs, loadEngineOptionCatalog])

  const handleOpenAIAuthModeChange = (authMode: GenerateOpenAIAuthMode | null) => {
    setEditor((current) => patchOpenAIImageAuth(current, authMode, null))
    setCredentialEditor(null)
  }

  const handleOpenAIOAuthProfileChange = (profileId: string) => {
    setEditor((current) => patchOpenAIImageAuth(current, isOpenAIImageOAuthMode(openAIAuthMode) ? openAIAuthMode : 'oauth', profileId))
  }

  const handleOpenAIOAuthResponsesModelChange = (model: string) => {
    setEditor((current) => patchOpenAIImageOAuthResponsesModel(current, model))
  }

  const focusOpenAIAuthConfig = () => {
    window.setTimeout(() => {
      document.getElementById(`generate-openai-auth-mode-${platform ? 'platform' : 'embedded'}`)?.focus()
    }, 0)
  }

  const handleOpenEngineConfiguration = (slot: GenerateSlot, engineId: string | null | undefined, engineLabel?: string | null) => {
    if (slot === 'IMAGE' && engineId === OPENAI_IMAGE_ENGINE_ID && openAIAuthMode !== 'api_key') {
      focusOpenAIAuthConfig()
      return
    }
    void handleOpenCredentialSettings(slot, engineId, engineLabel)
  }

  const renderOpenAIAuthFields = (slot: GenerateSlot, engineId: string | null | undefined) => {
    if (slot !== 'IMAGE' || engineId !== OPENAI_IMAGE_ENGINE_ID) return null
    const selectedProfileUnavailable = Boolean(openAIOAuthProfileId && !selectedOpenAIOAuthProfile)
    const selectedProfileBlocked = Boolean(
      selectedOpenAIOAuthProfile
      && (selectedOpenAIOAuthProfile.enabled === false || selectedOpenAIOAuthProfile.reauth_required || selectedOpenAIOAuthProfile.expired),
    )
    return (
      <div className="generate-ops-option-block" data-testid="generate-openai-auth-config">
        <div className="generate-ops-option-head">
          <div className="generate-ops-option-heading">
            <label htmlFor={`generate-openai-auth-mode-${platform ? 'platform' : 'embedded'}`}>
              {t('generateConnector.openAIAuth.title')}
            </label>
          </div>
        </div>
        <div className="generate-ops-option-fields">
          <div className="generate-ops-option-field">
            <select
              id={`generate-openai-auth-mode-${platform ? 'platform' : 'embedded'}`}
              className="settings-input w-full"
              value={openAIAuthChoice}
              onChange={(event) => handleOpenAIAuthModeChange((event.target.value || null) as GenerateOpenAIAuthMode | null)}
            >
              <option value="">{t('generateConnector.openAIAuth.choose')}</option>
              <option value="api_key">{t('generateConnector.openAIAuth.apiKeyLabel')}</option>
              <option value="oauth">{t('generateConnector.openAIAuth.oauthLabel')}</option>
            </select>
            <p className="generate-ops-option-help">
              {openAIAuthMode === 'api_key'
                ? t('generateConnector.openAIAuth.apiKeyHelp')
                : isOpenAIImageOAuthMode(openAIAuthMode)
                  ? t('generateConnector.openAIAuth.oauthHelp')
                  : t('generateConnector.openAIAuth.chooseHelp')}
            </p>
          </div>

          {openAIAuthMode === 'api_key' && (
            <div className="generate-ops-option-field">
              <button
                type="button"
                className="btn-secondary-sm flex items-center gap-1"
                onClick={() => void handleOpenCredentialSettings('IMAGE', OPENAI_IMAGE_ENGINE_ID, 'OpenAI GPT Image')}
                disabled={credentialPending}
              >
                <KeyRound size={12} aria-hidden="true" />
                <span>{t('generateConnector.openAIAuth.configureApiKey')}</span>
              </button>
              <p className="generate-ops-option-hint">{t('generateConnector.openAIAuth.apiBillingNote')}</p>
            </div>
          )}

          {isOpenAIImageOAuthMode(openAIAuthMode) && (
            <div className="generate-ops-option-field">
              <label htmlFor={`generate-openai-oauth-profile-${platform ? 'platform' : 'embedded'}`}>
                {t('generateConnector.openAIAuth.profileLabel')}
              </label>
              <select
                id={`generate-openai-oauth-profile-${platform ? 'platform' : 'embedded'}`}
                className="settings-input w-full"
                value={openAIOAuthProfileId}
                onChange={(event) => handleOpenAIOAuthProfileChange(event.target.value)}
                disabled={openAIOAuthProfilesLoading}
              >
                <option value="">{openAIOAuthProfilesLoading ? t('generateConnector.openAIAuth.loadingProfiles') : t('generateConnector.openAIAuth.chooseProfile')}</option>
                {selectedProfileUnavailable && (
                  <option value={openAIOAuthProfileId}>{t('generateConnector.openAIAuth.savedProfileUnavailable', { id: openAIOAuthProfileId })}</option>
                )}
                {openAIOAuthProfiles.map((profile) => (
                  <option key={profile.id} value={profile.id} disabled={profile.enabled === false || profile.reauth_required || profile.expired}>
                    {formatOAuthProfileOptionLabel(profile, duplicateOpenAIOAuthProfileIds)}
                  </option>
                ))}
              </select>
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <button type="button" className="btn-secondary-sm" onClick={() => void refreshOpenAIOAuthProfiles()} disabled={openAIOAuthProfilesLoading}>
                  {openAIOAuthProfilesLoading ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />}
                  <span>{t('generateConnector.openAIAuth.refreshProfiles')}</span>
                </button>
                <span className="text-[11px] text-ide-muted">{t('generateConnector.openAIAuth.manageInSettings')}</span>
              </div>
              <div className="generate-ops-oauth-model mt-3">
                <div>
                  <label htmlFor={`generate-openai-oauth-model-${platform ? 'platform' : 'embedded'}`}>
                    {t('generateConnector.openAIAuth.responsesModelLabel')}
                  </label>
                  <select
                    id={`generate-openai-oauth-model-${platform ? 'platform' : 'embedded'}`}
                    className="settings-input w-full"
                    value={openAIOAuthResponsesModel}
                    onChange={(event) => handleOpenAIOAuthResponsesModelChange(event.target.value)}
                    disabled={openAIProviderModelsLoading}
                  >
                    <option value="">{t('generateConnector.openAIAuth.chooseModel')}</option>
                    {openAIOAuthResponsesModel && !openAIProviderModels.some((model) => model.id === openAIOAuthResponsesModel) && (
                      <option value={openAIOAuthResponsesModel}>{t('generateConnector.openAIAuth.savedModel', { id: openAIOAuthResponsesModel })}</option>
                    )}
                    {openAIProviderModels.map((model) => <option key={model.id} value={model.id}>{model.displayName}</option>)}
                  </select>
                  <details className="generate-ops-oauth-advanced">
                    <summary>{t('generateConnector.openAIAuth.customModel')}</summary>
                    <input
                      aria-label={t('generateConnector.openAIAuth.customModel')}
                      className="settings-input w-full font-mono"
                      value={openAIOAuthResponsesModel}
                      onChange={(event) => handleOpenAIOAuthResponsesModelChange(event.target.value)}
                      placeholder={t('generateConnector.openAIAuth.modelPlaceholder')}
                      autoComplete="off"
                    />
                  </details>
                  <p className="generate-ops-option-hint">{t('generateConnector.openAIAuth.responsesModelHelp')}</p>
                  {openAIProviderModelsLoading && <p className="generate-ops-option-hint">{t('generateConnector.openAIAuth.loadingModels')}</p>}
                  {openAIProviderModelsError && <p className="generate-ops-option-hint text-[var(--status-warning-text)]">{openAIProviderModelsError}</p>}
                  {!openAIOAuthResponsesModel && (
                    <div className="generate-ops-option-note generate-ops-option-note--warning" role="alert">
                      <AlertTriangle size={13} aria-hidden="true" />
                      <span>{t('generateConnector.openAIAuth.modelRequired')}</span>
                    </div>
                  )}
                </div>
              </div>
              {selectedOpenAIOAuthProfile && !selectedProfileBlocked && (
                <div className="generate-ops-option-note generate-ops-option-note--muted" data-testid="generate-openai-oauth-profile-ready">
                  <CheckCircle2 size={13} aria-hidden="true" />
                  <span>{t('generateConnector.openAIAuth.profileSelected', { name: formatOAuthProfileOptionLabel(selectedOpenAIOAuthProfile, duplicateOpenAIOAuthProfileIds) })}</span>
                </div>
              )}
              {(selectedProfileUnavailable || selectedProfileBlocked) && (
                <div className="generate-ops-option-note generate-ops-option-note--warning" role="alert">
                  <AlertTriangle size={13} aria-hidden="true" />
                  <span>{selectedProfileUnavailable ? t('generateConnector.openAIAuth.savedProfileMissing') : t('generateConnector.openAIAuth.profileUnavailable')}</span>
                </div>
              )}
              {openAIOAuthProfilesError && (
                <div className="generate-ops-option-note generate-ops-option-note--error" role="alert">
                  <AlertCircle size={13} aria-hidden="true" />
                  <span>{openAIOAuthProfilesError}</span>
                </div>
              )}
            </div>
          )}
        </div>
        {!openAIAuthMode && (
          <div className="generate-ops-option-note generate-ops-option-note--warning" role="alert">
            <AlertTriangle size={13} aria-hidden="true" />
            <span>{t('generateConnector.openAIAuth.authRequired')}</span>
          </div>
        )}
      </div>
    )
  }

  const handleOpenAIAudioOptionChange = (
    engineId: string,
    optionName: string,
    value: string | null | undefined,
  ) => {
    setEditor((prev) => ({
      ...prev,
      engineOptions: patchOpenAIAudioOption(prev.engineOptions, engineId, optionName, value),
    }))
  }

  // Plain choices for the two OpenAI speech engines. The credential path is the
  // existing encrypted UserEnv OPENAI_API_KEY surface, never a new secret input,
  // and never the ChatGPT/Codex OAuth login used by image generation.
  const renderOpenAIAudioFields = (slot: GenerateSlot, engineId: string | null | undefined) => {
    const audioSlot = openAIAudioSlotFor(engineId)
    if (!audioSlot || audioSlot !== slot || !engineId) return null
    const isTts = engineId === 'openai_tts'
    const modelId = `generate-openai-audio-model-${engineId}-${platform ? 'platform' : 'embedded'}`
    const voiceId = `generate-openai-audio-voice-${engineId}-${platform ? 'platform' : 'embedded'}`
    const instructionsId = `generate-openai-audio-instructions-${engineId}-${platform ? 'platform' : 'embedded'}`
    const model = readOpenAIAudioOption(editor.engineOptions, engineId, 'model')
    const voice = readOpenAIAudioOption(editor.engineOptions, engineId, 'voice')
    const instructions = readOpenAIAudioOption(editor.engineOptions, engineId, 'instructions')
    const models = isTts ? OPENAI_TTS_SUGGESTED_MODELS : OPENAI_STT_SUGGESTED_MODELS
    const modelChoices: string[] = [...models]
    const voiceChoices: string[] = [...OPENAI_TTS_SUGGESTED_VOICES]
    const authRoute = resolveOpenAIAudioAuthRoute(capabilityProjectionStale ? [] : capabilityRows, slot, engineId)

    return (
      <div className="generate-ops-option-block" data-testid={`generate-openai-audio-config-${engineId}`}>
        <div className="generate-ops-option-head">
          <div className="generate-ops-option-heading">
            <label htmlFor={modelId}>{t('generateConnector.openAIAudio.title')}</label>
          </div>
        </div>
        <div className="generate-ops-option-fields">
          <div className="generate-ops-option-field">
            <label htmlFor={modelId}>{t('generateConnector.openAIAudio.modelLabel')}</label>
            <select
              id={modelId}
              className="settings-input w-full"
              value={modelChoices.includes(model) ? model : model ? 'custom' : ''}
              onChange={(event) => {
                if (event.target.value === 'custom') return
                handleOpenAIAudioOptionChange(engineId, 'model', event.target.value || null)
              }}
            >
              <option value="">{t('generateConnector.openAIAudio.modelAutomatic')}</option>
              {modelChoices.map((candidate) => (
                <option key={candidate} value={candidate}>{candidate}</option>
              ))}
              {model && !modelChoices.includes(model) && (
                <option value="custom">{t('generateConnector.openAIAudio.savedModel', { model })}</option>
              )}
            </select>
            <p className="generate-ops-option-help">{t('generateConnector.openAIAudio.modelHelp')}</p>
          </div>

          {isTts && (
            <>
              <div className="generate-ops-option-field">
                <label htmlFor={voiceId}>{t('generateConnector.openAIAudio.voiceLabel')}</label>
                <select
                  id={voiceId}
                  className="settings-input w-full"
                  value={voice}
                  onChange={(event) => handleOpenAIAudioOptionChange(engineId, 'voice', event.target.value || null)}
                >
                  {!voice && <option value="">{t('generateConnector.openAIAudio.voiceAutomatic')}</option>}
                  {voice && !voiceChoices.includes(voice) && (
                    <option value={voice}>{t('generateConnector.openAIAudio.savedVoice', { voice })}</option>
                  )}
                  {voiceChoices.map((candidate) => (
                    <option key={candidate} value={candidate}>{candidate}</option>
                  ))}
                </select>
                <p className="generate-ops-option-help">{t('generateConnector.openAIAudio.voiceHelp')}</p>
              </div>
              <div className="generate-ops-option-field">
                <label htmlFor={instructionsId}>{t('generateConnector.openAIAudio.instructionsLabel')}</label>
                <textarea
                  id={instructionsId}
                  className="settings-input w-full"
                  rows={2}
                  value={instructions}
                  onChange={(event) => handleOpenAIAudioOptionChange(engineId, 'instructions', event.target.value || null)}
                  placeholder={t('generateConnector.openAIAudio.instructionsPlaceholder')}
                />
                <p className="generate-ops-option-help">{t('generateConnector.openAIAudio.instructionsHelp')}</p>
              </div>
            </>
          )}

          <div className="generate-ops-option-field">
            <span>{t('generateConnector.openAIAudio.connectionLabel')}</span>
            <code className="rounded bg-ide-bg px-1 font-mono text-ide-text">{OPENAI_AUDIO_ENV_KEY}</code>
            <p role="status" className="generate-ops-option-help">
              {authRoute.ready
                ? t('generateConnector.openAIAudio.connectionReady')
                : authRoute.route === 'unknown'
                  ? t('generateConnector.openAIAudio.connectionUnknown')
                  : t('generateConnector.openAIAudio.connectionHelp')}
            </p>
            <p className="generate-ops-option-help">{t('generateConnector.openAIAudio.transmission')}</p>
            <button
              type="button"
              className="btn-secondary-sm flex items-center gap-1"
              id={`generate-openai-audio-check-${engineId}-${platform ? 'platform' : 'embedded'}`}
              onClick={() => void checkSpeechKey()}
              disabled={capabilityPending || actionPending}
            >
              <RefreshCw size={12} aria-hidden="true" />
              <span>{t('generateConnector.openAIAudio.configureKey')}</span>
            </button>
          </div>
        </div>
        <div className="generate-ops-option-note generate-ops-option-note--muted">
          <Info size={13} aria-hidden="true" />
          <span>{t('generateConnector.openAIAudio.oauthBoundary')}</span>
        </div>
        <div className="generate-ops-option-note generate-ops-option-note--muted">
          <Info size={13} aria-hidden="true" />
          <span>{isTts
            ? t('generateConnector.openAIAudio.aiVoiceNotice')
            : t('generateConnector.openAIAudio.aiTranscriptionNotice')}</span>
        </div>
      </div>
    )
  }

  const renderEngineOptionFields = (slot: GenerateSlot, engineId: string | null | undefined) => {
    if (!engineId) return null
    const descriptors = resolveEngineOptionDescriptors(capabilityRows, slot, engineId)
    const schemaOwnedFields = resolveGenerateSchemaFieldNames(capabilityRows, engineId)
    if (descriptors.length === 0) return null
    return (
      <div className="contents" data-testid={`generate-engine-options-${engineId}`}>
        {descriptors.filter((descriptor) => !schemaOwnedFields.has(descriptor.optionName)
          && !(engineId === OPENAI_IMAGE_ENGINE_ID && openAIOAuthEnabled && descriptor.optionName === 'model')).map((descriptor) => {
          const optionName = descriptor.optionName
          const operation = descriptor.operation
          const catalogKey = buildEngineOptionCatalogKey(engineId, optionName, operation)
          const catalog = engineOptionCatalogs[catalogKey]
          const selectedValue = resolveEngineOptionValue(editor.engineOptions, engineId, optionName, operation)
          const selectedChoiceInCatalog = Boolean(catalog?.choices.some((choice) => choice.value === selectedValue))
          const isElevenLabsVoice = engineId === 'elevenlabs_tts' && optionName === 'voice_id'
          const baseOptionLabel = isElevenLabsVoice
            ? t('generateConnector.engineOptions.voiceLabel')
            : formatEngineOptionName(optionName)
          const optionLabel = operation
            ? `${formatEngineOptionName(operation)} ${baseOptionLabel}`
            : baseOptionLabel
          const selectId = buildEngineOptionFieldId(platform, engineId, optionName, slot, operation)
          const manualInputId = `${selectId}-manual`
          return (
            <div
              className="generate-ops-option-block"
              key={`${engineId}-${operation || '_'}-${optionName}`}
              data-testid={`generate-engine-option-${engineId}-${operation || 'shared'}-${optionName}`}
            >
              <div className="generate-ops-option-head">
                <div className="generate-ops-option-heading">
                  <label htmlFor={selectId}>{optionLabel}</label>
                </div>
                <button
                  type="button"
                  className="generate-ops-option-button"
                  onClick={() => void loadEngineOptionCatalog(engineId, optionName, operation)}
                  disabled={Boolean(catalog?.loading)}
                >
                  {catalog?.loading ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />}
                  <span>{isElevenLabsVoice ? t('generateConnector.engineOptions.refresh') : t('generateConnector.engineOptions.refreshOptions')}</span>
                </button>
              </div>

              <div className="generate-ops-option-fields">
                <div className="generate-ops-option-field">
                  <select
                    id={selectId}
                    className="settings-input w-full"
                    value={selectedValue}
                    onChange={(event) => handleEngineOptionChange(engineId, optionName, event.target.value || null, operation)}
                    disabled={Boolean(catalog?.loading && !catalog?.loaded)}
                  >
                    <option value="">
                      {isElevenLabsVoice
                        ? t('generateConnector.engineOptions.voicePlaceholder')
                        : t('generateConnector.engineOptions.optionPlaceholder', { option: optionLabel })}
                    </option>
                    {selectedValue && !selectedChoiceInCatalog && (
                      <option value={selectedValue}>
                        {isElevenLabsVoice
                          ? t('generateConnector.engineOptions.savedVoice', { voiceId: selectedValue })
                          : t('generateConnector.engineOptions.savedOption', { value: selectedValue })}
                      </option>
                    )}
                    {(catalog?.choices || []).map((choice) => (
                      <option key={`${engineId}-${operation || '_'}-${optionName}-${choice.value}`} value={choice.value}>
                        {formatEngineOptionChoiceLabel(choice)}
                      </option>
                    ))}
                  </select>
                  <p className="generate-ops-option-help">
                    {isElevenLabsVoice
                      ? t('generateConnector.engineOptions.voiceHelp')
                      : t('generateConnector.engineOptions.optionHelp', { option: optionLabel })}
                  </p>
                </div>

                {isElevenLabsVoice && (
                  <div className="generate-ops-option-field">
                    <label htmlFor={manualInputId}>{t('generateConnector.engineOptions.manualVoiceIdLabel')}</label>
                    <input
                      id={manualInputId}
                      className="settings-input w-full font-mono"
                      value={selectedValue}
                      onChange={(event) => handleEngineOptionChange(engineId, optionName, event.target.value || null, operation)}
                      placeholder={t('generateConnector.engineOptions.manualVoiceIdPlaceholder')}
                      autoComplete="off"
                    />
                    <p className="generate-ops-option-hint">{t('generateConnector.engineOptions.manualVoiceIdHelp')}</p>
                  </div>
                )}
              </div>

              {engineId === 'xbrush' && optionName === 'model' && operation && selectedValue && (
                <XbrushModelParameterFields
                  operation={operation}
                  modelId={selectedValue}
                  metadata={resolveXbrushSelectedModelChoice(catalog, selectedValue)?.metadata}
                  values={resolveXbrushOperationParams(editor.engineOptions, operation)}
                  onChange={(parameterName, value) => handleXbrushParameterChange(operation, parameterName, value)}
                />
              )}

              {catalog?.error && (
                <div
                  className={clsx(
                    'generate-ops-option-note',
                    catalog.errorTone === 'warning' ? 'generate-ops-option-note--warning' : 'generate-ops-option-note--error',
                  )}
                  role={catalog.errorTone === 'warning' ? 'status' : 'alert'}
                >
                  {catalog.errorTone === 'warning'
                    ? <AlertTriangle size={13} aria-hidden="true" />
                    : <AlertCircle size={13} aria-hidden="true" />}
                  <span>{catalog.error}</span>
                </div>
              )}
              {catalog?.loaded && !catalog.loading && !catalog.error && catalog.choices.length === 0 && (
                <div className="generate-ops-option-note generate-ops-option-note--muted">
                  <CircleDashed size={13} aria-hidden="true" />
                  <span>{isElevenLabsVoice ? t('generateConnector.engineOptions.empty') : t('generateConnector.engineOptions.optionEmpty')}</span>
                </div>
              )}
              {!selectedValue && (descriptor.required || descriptor.missing) && (
                <div className="generate-ops-option-note generate-ops-option-note--warning">
                  <AlertTriangle size={13} aria-hidden="true" />
                  <span>
                    {isElevenLabsVoice
                      ? t('generateConnector.engineOptions.voiceRequired')
                      : t('generateConnector.engineOptions.optionRequired', { option: optionLabel })}
                  </span>
                </div>
              )}
              {catalog?.hasMore && catalog.nextPageToken && (
                <div className="generate-ops-option-footer">
                  <button
                    type="button"
                    className="generate-ops-option-button"
                    onClick={() => void loadEngineOptionCatalog(engineId, optionName, operation, catalog.nextPageToken)}
                    disabled={catalog.loading}
                  >
                    {catalog.loading ? <Loader2 size={12} className="animate-spin" /> : <Plus size={12} />}
                    <span>{isElevenLabsVoice ? t('generateConnector.engineOptions.loadMore') : t('generateConnector.engineOptions.loadMoreOptions')}</span>
                  </button>
                </div>
              )}
            </div>
          )
        })}
      </div>
    )
  }

  const handleCreateNew = () => {
    const template = selectedBindingSet || runtimeBindingSet
    const nextEditor = template
      ? {
          ...buildEditorState(template, 'new'),
          name: '',
          isDefault: false,
        }
      : {
          ...editor,
          mode: 'new' as const,
          name: '',
          isDefault: false,
        }
    setSelectedBindingSetName(null)
    setEditor(nextEditor)
    setCapabilityProjectionSignature(buildEditorCapabilityFingerprint(nextEditor))
  }

  const handleSelectBindingSet = async (bindingSetName: string) => {
    clearAll()
    await loadPanel(bindingSetName)
  }

  const handleRefresh = async () => {
    clearAll()
    await loadPanel(selectedBindingSetName)
  }

  const resolveCurrentEditorCapabilities = async () => {
    const payload = await executeGenerateAction({
      action: 'capabilities',
      slot_selections: buildSlotSelectionsPayload(editor),
      engine_env_key_refs: pruneEngineEnvKeyRefsForEditor(editor),
      engine_options: pruneEngineOptionsForEditor(editor),
      options: { view: 'full' },
    })
    const data = isRecord(payload.data) ? payload.data : {}
    return {
      rows: reconcileOpenAIAuthCapabilityRows(normalizeCapabilityRows(data.transforms), editor.engineOptions),
      slots: normalizeSlotRows(data.slots),
    }
  }

  const checkSpeechKey = async () => {
    setCapabilityPending(true)
    setCapabilityProjectionSignature('')
    clearAll()
    try {
      const current = await resolveCurrentEditorCapabilities()
      setCapabilityRows(current.rows)
      setSlotRows(current.slots)
      setCapabilityProjectionSignature(editorCapabilitySignature)
    } catch (err) {
      showError(getConnectorApiErrorMessage(err, t('generateConnector.messages.draftValidationFailed')))
    } finally {
      setCapabilityPending(false)
    }
  }

  const handleValidateDraft = async () => {
    const openAIAuthIssue = getOpenAIImageAuthValidationIssue(editor)
    if (openAIAuthIssue) {
      showError(t(openAIAuthIssue === 'auth_mode'
        ? 'generateConnector.openAIAuth.authRequired'
        : openAIAuthIssue === 'oauth_profile_id'
          ? 'generateConnector.openAIAuth.profileRequired'
          : 'generateConnector.openAIAuth.modelRequired'))
      return
    }
    try {
      setCapabilityPending(true)
      clearAll()
      const draftCapabilities = await resolveCurrentEditorCapabilities()
      setCapabilityRows(draftCapabilities.rows)
      setSlotRows(draftCapabilities.slots)
      setCapabilityProjectionSignature(editorCapabilitySignature)
      showSuccess(t('generateConnector.messages.draftValidated'), 3000)
    } catch (err) {
      showError(getConnectorApiErrorMessage(err, t('generateConnector.messages.draftValidationFailed')))
    } finally {
      setCapabilityPending(false)
    }
  }

  const handleOpenCredentialSettings = async (slot: GenerateSlot, engineId: string | null | undefined, engineLabel?: string | null) => {
    const normalizedEngineId = toNonEmptyString(engineId)
    if (!normalizedEngineId) return
    if (openAIAudioSlotFor(normalizedEngineId)) {
      // Context menus and capability shortcuts must not open the raw UserEnv editor either.
      setCredentialEditor(null)
      document.getElementById(`generate-openai-audio-check-${normalizedEngineId}-${platform ? 'platform' : 'embedded'}`)?.focus()
      await checkSpeechKey()
      return
    }
    try {
      setCredentialPending(true)
      clearAll()
      const [currentCapabilities, envVariables] = await Promise.all([
        resolveCurrentEditorCapabilities(),
        listConnectorEnvVariables(),
      ])
      const items = collectCredentialKeyDescriptors(currentCapabilities.rows, normalizedEngineId)
      const currentRefs = editor.engineEnvKeyRefs[normalizedEngineId] || {}
      const draftRefs = Object.fromEntries(
        items.map((item) => [item.default_env_key, resolveInitialCredentialDraftEnvKey(item, currentRefs)]),
      )
      const baseUrlDrafts = Object.fromEntries(
        items.map((item) => {
          const envKeyRef = resolveCredentialEnvKeyForPersistence(item, draftRefs)
          return [item.default_env_key, envKeyRef ? findConnectorEnvVariable(envVariables, envKeyRef)?.base_url || '' : '']
        }),
      )
      setCredentialEditor({
        slot,
        engineId: normalizedEngineId,
        engineLabel: engineLabel || currentCapabilities.rows.find((row) => row.selected_engine?.engine_id === normalizedEngineId)?.selected_engine?.display_name || normalizedEngineId,
        items,
        draftRefs,
        secretDrafts: {},
        baseUrlDrafts,
        savedEnvVariables: envVariables,
      })
    } catch (err) {
      showError(getConnectorApiErrorMessage(err, t('generateConnector.messages.credentialsLoadFailed')))
    } finally {
      setCredentialPending(false)
    }
  }

  const handleOpenConfigureAction = (row: GenerateCapabilityRow) => {
    const action = row.configure_action
    const engineId = action?.engine_id || row.selected_engine?.engine_id
    const slot = action?.slot || row.slot
    if (action?.type === 'open_generate_engine_options' && engineId && action.option_name) {
      const optionName = action.option_name
      const operation = action.operation
      void loadEngineOptionCatalog(engineId, optionName, operation)
      window.setTimeout(() => {
        document.getElementById(buildEngineOptionFieldId(platform, engineId, optionName, slot, operation))?.focus()
      }, 0)
      return
    }
    handleOpenEngineConfiguration(slot, engineId, row.selected_engine?.display_name)
  }

  const handleCredentialDraftRefChange = (defaultEnvKey: string, envKeyRef: string) => {
    setCredentialEditor((current) => current
      ? {
        ...current,
        draftRefs: {
          ...current.draftRefs,
          [defaultEnvKey]: sanitizeCredentialDraftEnvKey(envKeyRef),
        },
      }
      : current)
  }

  const handleCredentialSecretDraftChange = (defaultEnvKey: string, value: string) => {
    setCredentialEditor((current) => current
      ? {
        ...current,
        secretDrafts: {
          ...current.secretDrafts,
          [defaultEnvKey]: value,
        },
      }
      : current)
  }

  const handleCredentialBaseUrlDraftChange = (defaultEnvKey: string, value: string) => {
    setCredentialEditor((current) => current
      ? {
        ...current,
        baseUrlDrafts: {
          ...current.baseUrlDrafts,
          [defaultEnvKey]: value,
        },
      }
      : current)
  }

  const persistEditor = async (draft: GenerateEditorState): Promise<GenerateEditorState> => {
    let nextEditor = draft
    if (scoped) {
      if (!useSiteAI || !useSiteProcessor || !onProcessorActivate) throw new Error('Exact Generate use-site authority is required.')
      // One reusable copy per scope; never overwrite the inherited/shared set.
      const identity = new TextEncoder().encode(JSON.stringify([useSiteAI, useSiteProcessor, useSiteNode]))
      const digest = await crypto.subtle.digest('SHA-256', identity)
      const scopeKey = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('').slice(0, 40)
      nextEditor = { ...draft, name: `generate_use_site_${scopeKey}`, isDefault: false, isActive: true }
    }
    const payload = await executeGenerateAction(buildBindingSetUpsertPayload(nextEditor, nextEditor.engineEnvKeyRefs))
    const saved = normalizeBindingSet(payload.data)
    if (nextEditor.slotSelections.IMAGE === OPENAI_IMAGE_ENGINE_ID && isOpenAIImageOAuthMode(readOpenAIImageAuthMode(nextEditor))) {
      if (!saved || saved.name !== nextEditor.name
        || buildEditorCapabilityFingerprint(buildEditorState(saved, 'existing')) !== buildEditorCapabilityFingerprint(nextEditor)) {
        throw new Error(t('generateConnector.openAIAuth.saveNotRetained'))
      }
    }
    if (scoped) {
      if (!saved || saved.name !== nextEditor.name || saved.is_default
        || buildEditorCapabilityFingerprint(buildEditorState(saved, 'existing')) !== buildEditorCapabilityFingerprint(nextEditor)) {
        throw new Error('Saved Generate binding did not retain the scoped engine settings.')
      }
      await onProcessorActivate!(nextEditor.name)
    }
    return nextEditor
  }

  const handleSaveCredentialSettings = async () => {
    if (!credentialEditor) return
    const bindingSetName = editor.name.trim()
    if (!bindingSetName) {
      showError(t('generateConnector.messages.saveFailed'))
      return
    }

    const redactedSecretItem = credentialEditor.items.find((item) => (
      isRedactedEnvPlaceholder(credentialEditor.secretDrafts[item.default_env_key])
    ))
    if (redactedSecretItem) {
      const envKeyRef = resolveCredentialDraftEnvKey(redactedSecretItem, credentialEditor.draftRefs)
      showError(t('generateConnector.messages.redactedSecretRejected', { key: envKeyRef.trim() || redactedSecretItem.default_env_key }))
      return
    }

    try {
      setCredentialPending(true)
      clearAll()
      const nextRefs = mergeCredentialRefDrafts(
        editor.engineEnvKeyRefs,
        credentialEditor.engineId,
        credentialEditor.items,
        credentialEditor.draftRefs,
      )
      const envEntries: ConnectorEnvUpsertEntry[] = credentialEditor.items.flatMap((item) => {
        const secretValue = (credentialEditor.secretDrafts[item.default_env_key] || '').trim()
        const baseUrl = (credentialEditor.baseUrlDrafts[item.default_env_key] || '').trim()
        const key = resolveCredentialEnvKeyForPersistence(item, credentialEditor.draftRefs)
        return key ? [{ key, value: secretValue || undefined, baseUrl, isSecret: true }] : []
      })
      if (envEntries.length > 0) {
        await upsertConnectorEnvVariables(envEntries)
      }
      const nextEditor = await persistEditor({ ...editor, engineEnvKeyRefs: nextRefs })
      const refreshedEnvVariables = await listConnectorEnvVariables().catch(() => credentialEditor.savedEnvVariables)
      setEditor(nextEditor)
      setCredentialEditor((current) => current
        ? {
          ...current,
          draftRefs: Object.fromEntries(
            current.items.map((item) => [item.default_env_key, resolveInitialCredentialDraftEnvKey(item, nextRefs[current.engineId] || {})]),
          ),
          secretDrafts: {},
          baseUrlDrafts: { ...current.baseUrlDrafts },
          savedEnvVariables: refreshedEnvVariables,
        }
        : current)
      showSuccess(t('generateConnector.messages.credentialsSaved'), 3000)
      await loadPanel(nextEditor.name)
    } catch (err) {
      showError(getConnectorApiErrorMessage(err, t('generateConnector.messages.credentialsSaveFailed')))
    } finally {
      setCredentialPending(false)
    }
  }

  const handleSave = async () => {
    const bindingSetName = editor.name.trim()
    const openAIAuthIssue = getOpenAIImageAuthValidationIssue(editor)
    if (openAIAuthIssue) {
      showError(t(openAIAuthIssue === 'auth_mode'
        ? 'generateConnector.openAIAuth.authRequired'
        : openAIAuthIssue === 'oauth_profile_id'
          ? 'generateConnector.openAIAuth.profileRequired'
          : 'generateConnector.openAIAuth.modelRequired'))
      return
    }
    if (!bindingSetName) {
      showError(t('generateConnector.messages.saveFailed'))
      return
    }

    try {
      setActionPending(true)
      clearAll()
      const nextRefs = pruneEngineEnvKeyRefsForEditor(editor)
      const nextOptions = pruneEngineOptionsForEditor(editor)
      const nextEditor = await persistEditor({ ...editor, engineEnvKeyRefs: nextRefs, engineOptions: nextOptions })
      setEditor(nextEditor)
      showSuccess(t('generateConnector.messages.saved'), 3000)
      await loadPanel(nextEditor.name)
    } catch (err) {
      showError(getConnectorApiErrorMessage(err, t('generateConnector.messages.saveFailed')))
    } finally {
      setActionPending(false)
    }
  }

  const handleDelete = async (bindingSetName: string) => {
    if (scoped) return
    if (!window.confirm(t('generateConnector.messages.deleteConfirm', { name: bindingSetName }))) {
      return
    }
    try {
      setActionPending(true)
      clearAll()
      await executeGenerateAction({ action: 'delete_binding_set', binding_set: bindingSetName })
      showSuccess(t('generateConnector.messages.deleted'), 3000)
      await loadPanel()
    } catch (err) {
      showError(getConnectorApiErrorMessage(err, t('generateConnector.messages.deleteFailed')))
    } finally {
      setActionPending(false)
    }
  }

  const handleActivate = async (scope: GenerateActionScope, bindingSetName: string) => {
    if (scoped && scope === 'user_default') return
    try {
      setActionPending(true)
      clearAll()
      if (scope === 'processor' && onProcessorActivate) {
        await onProcessorActivate(bindingSetName)
      } else {
        const processorId = scope === 'processor' ? resolveSelectedProcessorId() : null
        await executeGenerateAction({
          action: 'activate_binding_set',
          binding_set: bindingSetName,
          scope,
          ...(processorId ? { processor_id: processorId } : {}),
        })
      }
      showSuccess(
        scope === 'user_default'
          ? t('generateConnector.messages.activatedUserDefault', { name: bindingSetName })
          : t('generateConnector.messages.activatedProcessor', { name: bindingSetName }),
        3000,
      )
      await loadPanel(bindingSetName)
    } catch (err) {
      showError(getConnectorApiErrorMessage(err, t('generateConnector.messages.activateFailed')))
    } finally {
      setActionPending(false)
    }
  }

  const credentialEditorPanel = credentialEditor ? (
    <section
      className={clsx(
        'generate-ops-credential-panel',
        platform && 'generate-ops-credential-panel--platform-dock',
      )}
      data-testid="generate-engine-credential-panel"
      aria-label={t('generateConnector.credentials.title')}
    >
      <div className="generate-ops-credential-header">
        <div className="min-w-0">
          <div className="flex items-center gap-2 text-sm font-semibold text-ide-text">
            <KeyRound size={15} aria-hidden="true" />
            <span>{t('generateConnector.credentials.title')}</span>
          </div>
          <p className="mt-1 text-xs text-ide-muted">
            {t('generateConnector.credentials.subtitle', { engine: credentialEditor.engineLabel })}
          </p>
        </div>
        <button type="button" className="btn-secondary-sm" onClick={() => setCredentialEditor(null)} disabled={credentialPending}>
          {t('generateConnector.credentials.close')}
        </button>
      </div>

      <div className="generate-ops-credential-body">
        {credentialEditor.items.length === 0 ? (
          <div className="generate-ops-credential-empty">
            {t('generateConnector.credentials.noRequirements')}
          </div>
        ) : (
          <div className="generate-ops-credential-list">
            {credentialEditor.items.map((item, index) => {
              const inputId = `generate-credential-${credentialEditor.engineId}-${index}`
              const secretInputId = `${inputId}-secret`
              const envKeyRef = resolveCredentialDraftEnvKey(item, credentialEditor.draftRefs)
              const isOverridden = envKeyRef !== item.default_env_key
              const savedEnvVariable = envKeyRef ? findConnectorEnvVariable(credentialEditor.savedEnvVariables, envKeyRef) : undefined
              const savedBaseUrl = toNonEmptyString(savedEnvVariable?.base_url) || ''
              const draftBaseUrl = (credentialEditor.baseUrlDrafts[item.default_env_key] || '').trim()
              const baseUrlDraftChanged = draftBaseUrl !== savedBaseUrl
              const savedSecretPresent = hasSavedCredentialSecret(item, envKeyRef, savedEnvVariable)
              return (
              <div key={`${credentialEditor.engineId}-${item.default_env_key}`} className="generate-ops-credential-item">
                <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                  <div className="min-w-0">
                    <div className="font-mono text-xs font-semibold text-ide-text">{item.default_env_key}</div>
                    <div className="mt-1 flex flex-wrap gap-1.5 text-[11px] text-ide-muted">
                      {item.source && <span>{item.source}</span>}
                      {item.mode && <span>{item.mode}</span>}
                      <span>{item.present ? t('generateConnector.credentials.present') : t('generateConnector.credentials.missing')}</span>
                      {isOverridden && <span>{t('generateConnector.credentials.overridden')}</span>}
                    </div>
                  </div>
                  <button
                    type="button"
                    className="btn-secondary-sm"
                    onClick={() => handleCredentialDraftRefChange(item.default_env_key, item.default_env_key)}
                    disabled={credentialPending || !isOverridden}
                  >
                    {t('generateConnector.credentials.useDefaultKey')}
                  </button>
                </div>
                <label className="block space-y-1" htmlFor={inputId}>
                  <span className="text-[11px] font-medium text-ide-muted">{t('generateConnector.credentials.envKeyReference')}</span>
                  <input
                    id={inputId}
                    type="text"
                    className="settings-input w-full font-mono"
                    value={envKeyRef}
                    onChange={(event: ChangeEvent<HTMLInputElement>) => handleCredentialDraftRefChange(item.default_env_key, event.target.value)}
                    placeholder={item.default_env_key}
                  />
                </label>
                <label className="mt-2 block space-y-1" htmlFor={secretInputId}>
                  <span className="text-[11px] font-medium text-ide-muted">{t('generateConnector.credentials.secretValue')}</span>
                  <input
                    id={secretInputId}
                    type="password"
                    className="settings-input w-full"
                    value={credentialEditor.secretDrafts[item.default_env_key] || ''}
                    onChange={(event: ChangeEvent<HTMLInputElement>) => handleCredentialSecretDraftChange(item.default_env_key, event.target.value)}
                    placeholder={t('generateConnector.credentials.secretPlaceholder')}
                  />
                </label>
                <label className="mt-2 block space-y-1" htmlFor={`${inputId}-base-url`}>
                  <span className="text-[11px] font-medium text-ide-muted">{t('generateConnector.credentials.baseUrl')}</span>
                  <input
                    id={`${inputId}-base-url`}
                    type="url"
                    className="settings-input w-full"
                    value={credentialEditor.baseUrlDrafts[item.default_env_key] || ''}
                    onChange={(event: ChangeEvent<HTMLInputElement>) => handleCredentialBaseUrlDraftChange(item.default_env_key, event.target.value)}
                    placeholder={t('generateConnector.credentials.baseUrlPlaceholder')}
                  />
                </label>
                <div
                  className="generate-ops-credential-state"
                  data-testid={`generate-credential-state-${item.default_env_key}`}
                >
                  <div className="flex flex-wrap items-center gap-1">
                    <span>{t('generateConnector.credentials.currentEnvKey')}:</span>
                    <code className="rounded bg-ide-bg px-1 font-mono text-ide-text">{envKeyRef || '—'}</code>
                  </div>
                  <div className="flex flex-wrap items-center gap-1">
                    <span>{t('generateConnector.credentials.storedSecret')}:</span>
                    <span className={savedSecretPresent ? 'text-[var(--status-success-text)]' : 'text-[var(--status-warning-text)]'}>
                      {savedSecretPresent
                        ? t('generateConnector.credentials.storedSecretPresent')
                        : t('generateConnector.credentials.storedSecretMissing')}
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-1">
                    <span>{t('generateConnector.credentials.savedBaseUrl')}:</span>
                    <code className="rounded bg-ide-bg px-1 font-mono text-ide-text">
                      {savedBaseUrl || t('generateConnector.credentials.baseUrlDefault')}
                    </code>
                  </div>
                  {baseUrlDraftChanged && draftBaseUrl && (
                    <div className="flex flex-wrap items-center gap-1 text-ide-accent">
                      <span>{t('generateConnector.credentials.draftBaseUrl')}:</span>
                      <code className="rounded bg-ide-bg px-1 font-mono">{draftBaseUrl}</code>
                    </div>
                  )}
                </div>
              </div>
              )
            })}
          </div>
        )}
      </div>

      <div className="generate-ops-credential-footer" data-testid="generate-credential-save-bar">
        <p className="min-w-0 flex-1 text-xs text-ide-muted">{t('generateConnector.credentials.storageNote')}</p>
        <button
          type="button"
          className="settings-save-btn generate-ops-credential-save"
          onClick={() => void handleSaveCredentialSettings()}
          disabled={credentialPending || credentialEditor.items.length === 0}
        >
          {credentialPending ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} />}
          <span>{credentialPending ? t('generateConnector.actions.saving') : t('generateConnector.credentials.save')}</span>
        </button>
      </div>
    </section>
  ) : null

  if (loading && !hasLoadedPanelRef.current) {
    return (
      <div className="flex items-center justify-center py-10">
        <Loader2 size={24} className="animate-spin text-ide-accent" />
      </div>
    )
  }

  if (initialLoadError) {
    return (
      <div
        className={clsx(
          platform ? 'generate-ops generate-ops--load-error' : 'settings-section generate-ops--load-error',
          embedded && !platform && 'pt-0',
        )}
        data-connector-id={connector?.id || undefined}
      >
        <section className="generate-ops-load-error" role="alert" data-testid="generate-initial-load-error">
          <span className="generate-ops-load-error-icon" aria-hidden="true">
            <AlertTriangle size={19} />
          </span>
          <div className="generate-ops-load-error-copy">
            <h3>{t('generateConnector.messages.loadFailed')}</h3>
            <p>{t('generateConnector.messages.loadFailedDescription')}</p>
            <code>{initialLoadError}</code>
          </div>
          <button type="button" className="generate-ops-load-error-retry" onClick={() => void loadPanel()}>
            <RefreshCw size={14} aria-hidden="true" />
            <span>{t('generateConnector.actions.retryLoad')}</span>
          </button>
        </section>
      </div>
    )
  }

  if (platform) {
    return (
      <div className="generate-ops" data-connector-id={connector?.id || undefined}>
        <div className="generate-ops-topbar">
          <ConnectorStatusToast error={error} success={success} />

        <header className="generate-ops-header">
          <div className="generate-ops-title-block">
            <div className="generate-ops-title-kicker-row">
              <Route size={13} className="generate-ops-title-kicker-icon" aria-hidden="true" />
              <span className="generate-ops-kicker">{t('generateConnector.platform.router.contract')}</span>
            </div>
            <h3>{t('generateConnector.platform.router.title')}</h3>
            <p>
              {selectedBindingSetName
                ? t('generateConnector.sections.capabilities.bindingSetSelected', { name: selectedBindingSetName })
                : runtimeBindingSet?.name
                  ? t('generateConnector.sections.capabilities.bindingSetRuntime', { name: runtimeBindingSet.name })
                  : t('generateConnector.platform.router.subtitle')}
            </p>

            <div className="generate-ops-draft-state" aria-live="polite">
              <span className={clsx('generate-ops-draft-chip', hasUnsavedChanges && 'generate-ops-draft-chip--dirty')} data-testid="generate-draft-save-state">
                {hasUnsavedChanges ? <AlertCircle size={11} aria-hidden="true" /> : <CheckCircle2 size={11} aria-hidden="true" />}
                {hasUnsavedChanges ? t('generateConnector.draft.unsaved') : t('generateConnector.draft.clean')}
              </span>
              <span className={clsx('generate-ops-draft-chip', capabilityProjectionStale && 'generate-ops-draft-chip--stale')} data-testid="generate-draft-capability-state">
                {capabilityProjectionStale ? <AlertTriangle size={11} aria-hidden="true" /> : <Route size={11} aria-hidden="true" />}
                {capabilityProjectionStale ? t('generateConnector.draft.validationStale') : t('generateConnector.draft.validationCurrent')}
              </span>
            </div>
          </div>

          <div className="generate-ops-state-strip" aria-label={t('generateConnector.sections.capabilities.title')}>
            {(Object.keys(CAPABILITY_STATUS_LABEL_KEYS) as GenerateCapabilityStatus[]).map((status) => {
              const StatusIcon = CAPABILITY_STATUS_ICONS[status]
              return (
                <div key={status} className={clsx('generate-ops-state-item', `generate-ops-state-item--${status}`)}>
                  <StatusIcon size={13} className="generate-ops-state-icon" aria-hidden="true" />
                  <span>{t(CAPABILITY_STATUS_LABEL_KEYS[status])}</span>
                  <strong>{capabilityCounts[status]}</strong>
                </div>
              )
            })}
            <div className="generate-ops-state-item generate-ops-state-item--runtime">
              <Route size={13} className="generate-ops-state-icon" aria-hidden="true" />
              <span>{t('generateConnector.badges.previewBasis')}</span>
              <strong>{inspectedBindingSetName || runtimeBindingSet?.name || '—'}</strong>
            </div>
            <div className="generate-ops-state-item generate-ops-state-item--tasks" aria-label={t('generateConnector.tasks.title')}>
              <Inbox size={13} className="generate-ops-state-icon" aria-hidden="true" />
              <span>{t('generateConnector.tasks.title')}</span>
              <strong>{t('generateConnector.tasks.counts', { active: taskCounts.active, unseen: taskCounts.unseen })}</strong>
            </div>
          </div>

          <div className="generate-ops-actions" aria-label={t('generateConnector.sections.editor.title')}>
            <div className="generate-ops-action-strip" role="group" aria-label={t('generateConnector.actions.newBindingSet')}>
              <button
                type="button"
                className="generate-ops-icon-action"
                onClick={() => void handleRefresh()}
                disabled={actionPending || capabilityPending}
                aria-label={t('generateConnector.actions.refresh')}
                title={t('generateConnector.actions.refresh')}
              >
                <RefreshCw size={14} />
                <span className="sr-only">{t('generateConnector.actions.refresh')}</span>
              </button>
              <button type="button" className="generate-ops-new-action" onClick={handleCreateNew} disabled={actionPending || capabilityPending}>
                <Plus size={14} />
                <span>{t('generateConnector.actions.newBindingSet')}</span>
              </button>
            </div>
            {editor.mode === 'existing' && selectedBindingSetName && (
              <button
                type="button"
                className="generate-ops-danger-icon"
                onClick={() => void handleDelete(selectedBindingSetName)}
                disabled={actionPending || capabilityPending}
                aria-label={t('generateConnector.actions.delete')}
                title={t('generateConnector.actions.delete')}
              >
                <Trash2 size={14} />
                <span className="sr-only">{t('generateConnector.actions.delete')}</span>
              </button>
            )}
            <button
              type="button"
              className="generate-ops-validate"
              onClick={() => void handleValidateDraft()}
              disabled={actionPending || capabilityPending}
            >
              {capabilityPending ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
              <span>{capabilityPending ? t('generateConnector.actions.validatingDraft') : t('generateConnector.actions.validateDraft')}</span>
            </button>
            <button type="button" className="settings-save-btn generate-ops-save" onClick={() => void handleSave()} disabled={actionPending || capabilityPending}>
              {actionPending ? (
                <>
                  <Loader2 size={14} className="animate-spin" />
                  <span>{t('generateConnector.actions.saving')}</span>
                </>
              ) : (
                <>
                  <Save size={14} />
                  <span>{scoped ? scopedSaveLabel : t('generateConnector.actions.saveBinding')}</span>
                </>
              )}
            </button>
          </div>
        </header>
        </div>

        <div className={clsx('generate-ops-layout', bindingSets.length === 0 && 'generate-ops-layout--empty-sets')}>
          <aside className={clsx('generate-ops-sets', bindingSets.length === 0 && 'generate-ops-sets--empty')} aria-label={t('generateConnector.sections.bindingSets.title')}>
            <div className="generate-ops-section-head">
              <div className="generate-ops-section-icon generate-ops-section-icon--sets" aria-hidden="true">
                <ListChecks size={16} />
              </div>
              <div>
                <h4>{t('generateConnector.sections.bindingSets.title')}</h4>
                <p>{t('generateConnector.processorScopeNote')}</p>
              </div>
            </div>
            {bindingSets.length === 0 ? (
              <div className="generate-ops-empty generate-ops-empty--sets">
                <div className="generate-ops-empty-mark" aria-hidden="true">
                  <Sparkles size={16} />
                </div>
                <div className="generate-ops-empty-copy">
                  <strong>{t('generateConnector.sections.bindingSets.empty')}</strong>
                  <span>{t('generateConnector.sections.bindingSets.emptyHelp')}</span>
                </div>
                <button type="button" onClick={handleCreateNew} disabled={actionPending}>
                  <Plus size={13} />
                  <span>{t('generateConnector.actions.newBindingSet')}</span>
                </button>
              </div>
            ) : (
              <div className="generate-ops-set-list">
                {bindingSets.map((bindingSet) => {
                  const isSelected = bindingSet.name === selectedBindingSetName && editor.mode === 'existing'
                  return (
                    <article key={bindingSet.name} className={clsx('generate-ops-set-row', isSelected && 'generate-ops-set-row--selected')}>
                      <button type="button" className="generate-ops-set-main" onClick={() => void handleSelectBindingSet(bindingSet.name)} disabled={actionPending}>
                        <span className="generate-ops-set-avatar" aria-hidden="true">
                          <Database size={14} />
                        </span>
                        <span className="generate-ops-set-copy">
                          <span className="generate-ops-set-name">{formatBindingSetLabel(bindingSet)}</span>
                          {bindingSet.display_name && bindingSet.display_name !== bindingSet.name && (
                          <span className="generate-ops-set-id">{bindingSet.name}</span>
                        )}
                        </span>
                      </button>
                      <div className="generate-ops-set-flags">
                        {bindingSet.is_default && <span><Star size={9} aria-hidden="true" />{t('generateConnector.badges.default')}</span>}
                        {bindingSet.is_active && <span><Power size={9} aria-hidden="true" />{t('generateConnector.badges.active')}</span>}
                      </div>
                      <div className="generate-ops-set-actions">
                        <button type="button" hidden={scoped} onClick={() => void handleActivate('user_default', bindingSet.name)} disabled={actionPending || scoped}>
                          {t('generateConnector.actions.activateUserDefault')}
                        </button>
                        <button type="button" onClick={() => void handleActivate('processor', bindingSet.name)} disabled={actionPending}>
                          {processorActivationLabel || t('generateConnector.actions.activateProcessor')}
                        </button>
                      </div>
                    </article>
                  )
                })}
              </div>
            )}
          </aside>

          <main className="generate-ops-editor" aria-label={t('generateConnector.sections.editor.title')}>
            <div className="generate-ops-editor-head">
              <div className="generate-ops-editor-title-cluster">
                <div className="generate-ops-section-icon generate-ops-section-icon--editor" aria-hidden="true">
                  <PencilLine size={16} />
                </div>
                <div>
                  <h4>{t('generateConnector.sections.editor.title')}</h4>
                  <p>{editor.mode === 'existing' ? t('generateConnector.sections.editor.existingHint') : t('generateConnector.sections.editor.newHint')}</p>
                </div>
              </div>
              <span>{editor.mode === 'existing' ? t('generateConnector.badges.existing') : t('generateConnector.badges.new')}</span>
            </div>

            <div className="generate-ops-fields">
              <label htmlFor="generate-platform-binding-set-name">
                <span className="generate-ops-field-label"><Database size={12} aria-hidden="true" />{t('generateConnector.fields.name')}</span>
                <input id="generate-platform-binding-set-name" type="text" value={editor.name} onChange={(event: ChangeEvent<HTMLInputElement>) => handleFieldChange('name', event.target.value)} readOnly={editor.mode === 'existing'} className="settings-input w-full font-mono" />
              </label>
              <label htmlFor="generate-platform-binding-set-display-name">
                <span className="generate-ops-field-label"><PencilLine size={12} aria-hidden="true" />{t('generateConnector.fields.displayName')}</span>
                <input id="generate-platform-binding-set-display-name" type="text" value={editor.displayName} onChange={(event: ChangeEvent<HTMLInputElement>) => handleFieldChange('displayName', event.target.value)} className="settings-input w-full" />
              </label>
              <label htmlFor="generate-platform-binding-set-description">
                <span className="generate-ops-field-label"><FileText size={12} aria-hidden="true" />{t('generateConnector.fields.description')}</span>
                <input id="generate-platform-binding-set-description" type="text" value={editor.description} onChange={(event: ChangeEvent<HTMLInputElement>) => handleFieldChange('description', event.target.value)} className="settings-input w-full" />
              </label>
            </div>

            <div className="generate-ops-slot-table" role="table" aria-label={t('generateConnector.sections.editor.slotPickerTitle')}>
              <div className="generate-ops-slot-row generate-ops-slot-row--head" role="row">
                <span role="columnheader">{t('generateConnector.sections.editor.slotColumn')}</span>
                <span role="columnheader">{t('generateConnector.sections.editor.enginePickerColumn')}</span>
              </div>
              {SLOT_ORDER.map((slot) => {
                const slotRow = slotRowsBySlot.get(slot)
                const candidates = slotRow?.candidate_engines || []
                const selectedEngineId = editor.slotSelections[slot]
                const selectedEngine = findEngineById(candidates, selectedEngineId) || slotRow?.selected_engine || null
                const SlotIcon = SLOT_VISUALS[slot].Icon
                const modelPresentation = selectedEngineId
                  ? resolveGenerateModelPresentation(capabilityRows, slot, selectedEngineId, editor.engineOptions, editorBaseline.engineOptions)
                  : null
                const engineOptionFields = renderEngineOptionFields(slot, selectedEngineId)
                const openAIAuthFields = renderOpenAIAuthFields(slot, selectedEngineId)
                const openAIAudioFields = renderOpenAIAudioFields(slot, selectedEngineId)
                const providerSettings = selectedEngineId && selectedEngine ? (
                  <GenerateProviderSettings
                    slot={slot}
                    engineId={selectedEngineId}
                    engineLabel={selectedEngine.display_name}
                    rows={capabilityRows}
                    engineOptions={editor.engineOptions}
                    baselineEngineOptions={editorBaseline.engineOptions}
                    onOptionChange={handleEngineOptionChange}
                  />
                ) : null
                return (
                  <section
                    key={slot}
                    className="generate-ops-slot-row"
                    role="row"
                    onContextMenu={(event) => {
                      if (!selectedEngineId) return
                      event.preventDefault()
                      handleOpenEngineConfiguration(slot, selectedEngineId, selectedEngine?.display_name)
                    }}
                  >
                    <div className="generate-ops-slot-cell generate-ops-slot-label" data-slot={slot.toLowerCase()} role="cell">
                      <span className="generate-ops-slot-icon" aria-hidden="true">
                        <SlotIcon size={17} />
                      </span>
                      <span className="generate-ops-slot-copy">
                        <strong className="generate-ops-slot-model" title={modelPresentation?.model || undefined}>{modelPresentation?.model || t(SLOT_LABEL_KEYS[slot])}</strong>
                        <span>{modelPresentation?.model ? formatEngineLabel(selectedEngine) : '—'}</span>
                        {modelPresentation?.state === 'draft' && <em>{t('generateConnector.commonSettings.draftBadge')}</em>}
                        {modelPresentation?.state === 'saved_unconfirmed' && <em>{t('generateConnector.commonSettings.savedRuntimeUnconfirmedBadge')}</em>}
                      </span>
                    </div>
                    <div className="generate-ops-slot-cell" role="cell">
                      <select
                        aria-label={`${slot} engine`}
                        className="settings-input w-full"
                        value={selectedEngineId || ''}
                        onChange={(event) => handleSelectSlotEngine(slot, event.target.value || null)}
                      >
                        <option value="">{t('generateConnector.engine.clearSelection')}</option>
                        {candidates.map((candidate) => (
                          <option key={`${slot}-${candidate.engine_id}`} value={candidate.engine_id}>
                            {candidate.display_name}
                          </option>
                        ))}
                      </select>
                      {selectedEngineId && !openAIAudioSlotFor(selectedEngineId) && (
                        <button
                          type="button"
                          className="generate-ops-credential-button"
                          onClick={() => handleOpenEngineConfiguration(slot, selectedEngineId, selectedEngine?.display_name)}
                          disabled={credentialPending}
                        >
                          <KeyRound size={12} aria-hidden="true" />
                          <span>{t('generateConnector.credentials.primaryEntry')}</span>
                        </button>
                      )}
                    </div>
                    {(providerSettings || openAIAuthFields || openAIAudioFields || engineOptionFields) && (
                      <div className="generate-ops-slot-options" role="cell" aria-colspan={3}>
                        {providerSettings}
                        {openAIAuthFields}
                        {openAIAudioFields}
                        {engineOptionFields}
                      </div>
                    )}
                  </section>
                )
              })}
            </div>

            <div className="generate-ops-toggle-row" hidden={scoped} style={scoped ? { display: 'none' } : undefined}>
              <label>
                <span className="generate-ops-toggle-title"><Star size={13} aria-hidden="true" /><span>{t('generateConnector.fields.defaultToggle')}</span></span>
                <small>{t('generateConnector.fields.defaultToggleHelp')}</small>
                <span className="settings-toggle">
                  <input type="checkbox" disabled={scoped} checked={scoped ? false : editor.isDefault} onChange={(event) => handleFieldChange('isDefault', event.target.checked)} />
                  <span className="settings-toggle-knob" />
                </span>
              </label>
              <label>
                <span className="generate-ops-toggle-title"><Power size={13} aria-hidden="true" /><span>{t('generateConnector.fields.activeToggle')}</span></span>
                <small>{t('generateConnector.fields.activeToggleHelp')}</small>
                <span className="settings-toggle">
                  <input type="checkbox" checked={editor.isActive} onChange={(event) => handleFieldChange('isActive', event.target.checked)} />
                  <span className="settings-toggle-knob" />
                </span>
              </label>
            </div>
          </main>

          <details className="generate-ops-capabilities" aria-label={t('generateConnector.sections.capabilities.title')}>
            <summary className="generate-ops-section-head">
              <span className="generate-ops-section-icon generate-ops-section-icon--capabilities" aria-hidden="true">
                <Route size={16} />
              </span>
              <span>
                <strong>{t('generateConnector.sections.capabilities.title')}</strong>
                <small>{t('generateConnector.sections.capabilities.subtitle')}</small>
              </span>
            </summary>
            {capabilityRows.length === 0 ? (
              <div className="generate-ops-empty">
                <AlertCircle size={15} />
                <span>{t('generateConnector.sections.capabilities.empty')}</span>
              </div>
            ) : (
              <div className="generate-ops-capability-table" role="table">
                {displayedCapabilityRows.map((row) => {
                  const { SourceIcon, TargetIcon } = getTransformIcons(row.transform)
                  const StatusIcon = CAPABILITY_STATUS_ICONS[row.status]
                  return (
                    <article key={row.transform} className="generate-ops-capability-row" role="row">
                      <div className="generate-ops-route-cell" role="cell">
                        <span className="generate-ops-route-icons" aria-hidden="true">
                          <SourceIcon size={12} />
                          <Route size={10} />
                          <TargetIcon size={12} />
                        </span>
                        <span className="generate-ops-route-copy">
                          <strong>{formatTransformLabel(row.transform)}</strong>
                          <small>{formatEngineLabel(row.selected_engine)}</small>
                        </span>
                      </div>
                      <span role="cell" className={clsx('generate-ops-capability-state', CAPABILITY_STATUS_CLASSES[row.status])}>
                        <StatusIcon size={11} aria-hidden="true" />
                        <span>{t(CAPABILITY_STATUS_LABEL_KEYS[row.status])}</span>
                      </span>
                      {(row.configure_action || row.reason_code === 'required_env_missing') && (
                        <button type="button" className="generate-ops-capability-configure" onClick={() => handleOpenConfigureAction(row)} disabled={credentialPending}>
                          <KeyRound size={11} aria-hidden="true" />
                          <span>{openAIAudioSlotFor(row.selected_engine?.engine_id) ? t('generateConnector.openAIAudio.configureKey') : t('generateConnector.credentials.configureAction')}</span>
                        </button>
                      )}
                      {row.reason && <p>{row.reason_code === 'generate_auth_configuration_drift' ? t('generateConnector.openAIAuth.runtimeMismatch') : row.reason}</p>}
                    </article>
                  )
                })}
              </div>
            )}
          </details>

          {credentialEditorPanel}
        </div>
      </div>
    )
  }

  return (
    <div className={clsx('settings-section', embedded && 'pt-0')} data-connector-id={connector?.id || undefined}>
      {!embedded && (
        <div className="settings-section-header">
          <div className="settings-section-icon settings-section-icon--purple">
            <Sparkles size={18} />
          </div>
          <div className="flex-1">
            <div className="settings-section-title">{t('generateConnector.title')}</div>
            <div className="settings-section-subtitle">{t('generateConnector.subtitle')}</div>
          </div>
        </div>
      )}

      <ConnectorStatusToast error={error} success={success} />

      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs text-ide-muted">
          {selectedBindingSetName
            ? t('generateConnector.sections.capabilities.bindingSetSelected', { name: selectedBindingSetName })
            : runtimeBindingSet?.name
              ? t('generateConnector.sections.capabilities.bindingSetRuntime', { name: runtimeBindingSet.name })
              : t('generateConnector.sections.capabilities.subtitle')}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" className="btn-secondary-sm flex items-center gap-2" onClick={() => void handleRefresh()} disabled={actionPending}>
            <RefreshCw size={14} />
            <span>{t('generateConnector.actions.refresh')}</span>
          </button>
          <button type="button" className="btn-secondary-sm flex items-center gap-2" onClick={handleCreateNew} disabled={actionPending}>
            <Plus size={14} />
            <span>{t('generateConnector.actions.newBindingSet')}</span>
          </button>
        </div>
      </div>

      <div className="settings-group mb-4">
        <div className="settings-group-label">{t('generateConnector.sections.capabilities.title')}</div>
        <div className="px-4 py-3">
          <div className="mb-3 flex flex-wrap gap-2">
            {(Object.keys(CAPABILITY_STATUS_LABEL_KEYS) as GenerateCapabilityStatus[]).map((status) => (
              <span key={status} className={clsx('inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium', CAPABILITY_STATUS_CLASSES[status])}>
                <span>{t(CAPABILITY_STATUS_LABEL_KEYS[status])}</span>
                <span>{capabilityCounts[status]}</span>
              </span>
            ))}
            {inspectedBindingSetName && (
              <span className="inline-flex items-center gap-1.5 rounded-full border border-ide-border bg-ide-bg px-2.5 py-1 text-[11px] font-medium text-ide-text">
                <span>{t('generateConnector.badges.previewBasis')}</span>
                <span>{inspectedBindingSetName}</span>
              </span>
            )}
            <span aria-label={t('generateConnector.tasks.title')} className="inline-flex items-center gap-1.5 rounded-full border border-[var(--accent-palette-border)] bg-[var(--accent-palette-surface-soft)] px-2.5 py-1 text-[11px] font-medium text-ide-text">
              <Inbox size={12} aria-hidden="true" />
              <span>{t('generateConnector.tasks.title')}</span>
              <span>{t('generateConnector.tasks.counts', { active: taskCounts.active, unseen: taskCounts.unseen })}</span>
            </span>
          </div>

          {generateTasks.length > 0 && (
            <div className="mb-3 rounded-xl border border-[var(--accent-palette-border)] bg-[var(--accent-palette-surface-soft)] px-3 py-2" aria-label={t('generateConnector.tasks.title')}>
              <div className="mb-1 flex items-center gap-1.5 text-[11px] font-medium text-ide-text">
                <Inbox size={13} aria-hidden="true" />
                <span>{t('generateConnector.tasks.title')}</span>
                <span className="text-ide-muted">{t('generateConnector.tasks.counts', { active: taskCounts.active, unseen: taskCounts.unseen })}</span>
              </div>
              <div className="space-y-1">
                {generateTasks.slice(0, 3).map((task) => (
                  <div key={task.task_id} className="flex min-w-0 items-center justify-between gap-2 text-[11px]">
                    <span className="min-w-0 truncate">{formatTaskTransformLabel(task.transform)}</span>
                    <span className={clsx('shrink-0 rounded-full border px-1.5 py-0.5 font-medium', isTerminalUnseenTask(task) ? 'border-[var(--status-success-border)] bg-[var(--status-success-surface)] text-[var(--status-success-text)]' : 'border-ide-border bg-ide-bg text-ide-muted')}>
                      {formatTaskStatusLabel(task.status)}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {capabilityRows.length === 0 ? (
            <div className="settings-empty settings-empty--muted">
              <AlertCircle size={16} className="settings-empty-icon" />
              <div className="settings-empty-text">{t('generateConnector.sections.capabilities.empty')}</div>
            </div>
          ) : (
            <div className="space-y-2">
              {displayedCapabilityRows.map((row) => (
                <div key={row.transform} className="rounded-xl border border-ide-border bg-[var(--settings-surface-bg)] px-3 py-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <div className="text-sm font-medium text-ide-text">{formatTransformLabel(row.transform)}</div>
                      <div className="mt-1 text-[11px] text-ide-muted">{t(SLOT_LABEL_KEYS[row.slot])}</div>
                    </div>
                    <span className={clsx('inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-medium', CAPABILITY_STATUS_CLASSES[row.status])}>
                      {t(CAPABILITY_STATUS_LABEL_KEYS[row.status])}
                    </span>
                    {(row.configure_action || row.reason_code === 'required_env_missing') && (
                      <button
                        type="button"
                        className="btn-secondary-sm flex items-center gap-1"
                        onClick={() => handleOpenConfigureAction(row)}
                        disabled={credentialPending}
                      >
                        <KeyRound size={12} aria-hidden="true" />
                        <span>{openAIAudioSlotFor(row.selected_engine?.engine_id) ? t('generateConnector.openAIAudio.configureKey') : t('generateConnector.credentials.configureAction')}</span>
                      </button>
                    )}
                  </div>
                  <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px] text-ide-muted">
                    <code className="rounded-md border border-ide-border bg-ide-bg px-2 py-1 text-ide-text">{formatEngineLabel(row.selected_engine)}</code>
                    {row.resolved_route?.target_ref ? (
                      <span className="rounded-md border border-ide-border px-2 py-1">{row.resolved_route.target_ref}</span>
                    ) : null}
                  </div>
                  {row.reason && <p className="mt-2 text-xs text-ide-muted">{row.reason_code === 'generate_auth_configuration_drift' ? t('generateConnector.openAIAuth.runtimeMismatch') : row.reason}</p>}
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {credentialEditorPanel && (
        <div className="settings-group mb-4">
          <div className="settings-group-label">{t('generateConnector.credentials.title')}</div>
          <div className="px-4 py-3">{credentialEditorPanel}</div>
        </div>
      )}

      <div className="settings-group mb-4">
        <div className="settings-group-label">{t('generateConnector.sections.bindingSets.title')}</div>
        <div className="px-4 py-3">
          {bindingSets.length === 0 ? (
            <div className="settings-empty settings-empty--muted">
              <AlertCircle size={16} className="settings-empty-icon" />
              <div className="settings-empty-text">{t('generateConnector.sections.bindingSets.empty')}</div>
            </div>
          ) : (
            <div className="space-y-2">
              {bindingSets.map((bindingSet) => {
                const isSelected = bindingSet.name === selectedBindingSetName && editor.mode === 'existing'
                return (
                  <div key={bindingSet.name} className={clsx('settings-row rounded-xl border px-3 py-3', isSelected ? 'border-[var(--accent-palette-border)] bg-[var(--accent-palette-surface-soft)]' : 'border-transparent')}>
                    <div className="settings-row-content">
                      <div className="flex flex-wrap items-center gap-2">
                        <div className="settings-row-title">{formatBindingSetLabel(bindingSet)}</div>
                        {bindingSet.is_default && <span className="inline-flex items-center rounded-full border border-[var(--accent-palette-tag-border)] bg-[var(--accent-palette-tag-bg)] px-2 py-0.5 text-[11px] font-medium text-[var(--accent-palette-tag-fg)]">{t('generateConnector.badges.default')}</span>}
                        {bindingSet.is_active && <span className="inline-flex items-center rounded-full border border-[var(--status-success-border)] bg-[var(--status-success-surface)] px-2 py-0.5 text-[11px] font-medium text-[var(--status-success-text)]">{t('generateConnector.badges.active')}</span>}
                      </div>
                      <div className="settings-row-subtitle">
                        <span className="font-mono">{bindingSet.name}</span>
                        {bindingSet.description ? ` · ${bindingSet.description}` : ''}
                      </div>
                    </div>
                    <div className="settings-row-actions flex flex-wrap items-center justify-end gap-2">
                      <button type="button" className="btn-secondary-sm" onClick={() => void handleSelectBindingSet(bindingSet.name)} disabled={actionPending}>
                        {isSelected ? t('generateConnector.actions.selected') : t('generateConnector.actions.select')}
                      </button>
                      <button type="button" className="btn-secondary-sm" hidden={scoped} onClick={() => void handleActivate('user_default', bindingSet.name)} disabled={actionPending || scoped}>
                        {t('generateConnector.actions.activateUserDefault')}
                      </button>
                      <button type="button" className="btn-secondary-sm" onClick={() => void handleActivate('processor', bindingSet.name)} disabled={actionPending}>
                        {processorActivationLabel || t('generateConnector.actions.activateProcessor')}
                      </button>
                      <button type="button" className="btn-secondary-sm text-ide-error hover:text-ide-error" hidden={scoped} onClick={() => void handleDelete(bindingSet.name)} disabled={actionPending || scoped}>
                        {t('generateConnector.actions.delete')}
                      </button>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
          <p className="mt-3 text-xs text-ide-muted">{t('generateConnector.processorScopeNote')}</p>
        </div>
      </div>

      <div className="settings-group">
        <div className="settings-group-label">{t('generateConnector.sections.editor.title')}</div>
        <div className="px-4 py-3 space-y-3">
          <div className="text-xs text-ide-muted">
            {editor.mode === 'existing' ? t('generateConnector.sections.editor.existingHint') : t('generateConnector.sections.editor.newHint')}
          </div>

          <div className="space-y-2">
            <label className="text-xs font-medium text-ide-text" htmlFor="generate-binding-set-name">{t('generateConnector.fields.name')}</label>
            <input id="generate-binding-set-name" type="text" value={editor.name} onChange={(event: ChangeEvent<HTMLInputElement>) => handleFieldChange('name', event.target.value)} readOnly={editor.mode === 'existing'} className="settings-input w-full font-mono" />
            <p className="text-xs text-ide-muted">{editor.mode === 'existing' ? t('generateConnector.fields.nameReadonlyHint') : t('generateConnector.fields.nameHint')}</p>
          </div>

          <div className="space-y-2">
            <label className="text-xs font-medium text-ide-text" htmlFor="generate-binding-set-display-name">{t('generateConnector.fields.displayName')}</label>
            <input id="generate-binding-set-display-name" type="text" value={editor.displayName} onChange={(event: ChangeEvent<HTMLInputElement>) => handleFieldChange('displayName', event.target.value)} className="settings-input w-full" />
          </div>

          <div className="space-y-2">
            <label className="text-xs font-medium text-ide-text" htmlFor="generate-binding-set-description">{t('generateConnector.fields.description')}</label>
            <input id="generate-binding-set-description" type="text" value={editor.description} onChange={(event: ChangeEvent<HTMLInputElement>) => handleFieldChange('description', event.target.value)} className="settings-input w-full" />
          </div>

          <div className="space-y-3">
            <div className="text-xs font-medium text-ide-text">{t('generateConnector.sections.editor.slotPickerTitle')}</div>
            <div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
              {SLOT_ORDER.map((slot) => {
                const slotRow = slotRowsBySlot.get(slot)
                const candidates = slotRow?.candidate_engines || []
                const selectedEngineId = editor.slotSelections[slot]
                const selectedEngine = findEngineById(candidates, selectedEngineId) || slotRow?.selected_engine || null
                const embeddedModelPresentation = selectedEngineId
                  ? resolveGenerateModelPresentation(capabilityRows, slot, selectedEngineId, editor.engineOptions, editorBaseline.engineOptions)
                  : null
                return (
                  <div
                    key={slot}
                    className="rounded-xl border border-ide-border bg-[var(--settings-surface-bg)] p-3"
                    title={selectedEngineId ? t('generateConnector.credentials.shortcutTitle') : undefined}
                    onContextMenu={(event) => {
                      if (!selectedEngineId) return
                      event.preventDefault()
                      handleOpenEngineConfiguration(slot, selectedEngineId, selectedEngine?.display_name)
                    }}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div>
                        <div className="text-sm font-medium text-ide-text">{t(SLOT_LABEL_KEYS[slot])}</div>
                        <div className="text-[11px] text-ide-muted">{t('generateConnector.sections.editor.slotPickerSubtitle')}</div>
                      </div>
                      <span className="generate-embedded-model-summary">
                        <strong title={embeddedModelPresentation?.model || undefined}>{embeddedModelPresentation?.model || formatEngineLabel(selectedEngine)}</strong>
                        {embeddedModelPresentation?.model && <small>{formatEngineLabel(selectedEngine)}</small>}
                        {embeddedModelPresentation?.state === 'draft' && <em>{t('generateConnector.commonSettings.draftBadge')}</em>}
                        {embeddedModelPresentation?.state === 'saved_unconfirmed' && <em>{t('generateConnector.commonSettings.savedRuntimeUnconfirmedBadge')}</em>}
                      </span>
                    </div>
                    <div className="mt-3 space-y-3">
                      <label className="block">
                        <span className="mb-1 block text-[11px] font-medium text-ide-muted">{t('generateConnector.sections.editor.slotPickerTitle')}</span>
                        <select
                          className="settings-input w-full"
                          value={selectedEngineId || ''}
                          onChange={(event) => handleSelectSlotEngine(slot, event.target.value || null)}
                        >
                          <option value="">{t('generateConnector.engine.clearSelection')}</option>
                          {candidates.map((candidate) => (
                            <option key={`${slot}-${candidate.engine_id}`} value={candidate.engine_id}>
                              {candidate.display_name}
                            </option>
                          ))}
                        </select>
                      </label>
                      {selectedEngineId && !openAIAudioSlotFor(selectedEngineId) && (
                        <button
                          type="button"
                          className="btn-secondary-sm flex items-center gap-1"
                          onClick={() => handleOpenEngineConfiguration(slot, selectedEngineId, selectedEngine?.display_name)}
                          disabled={credentialPending}
                        >
                          <KeyRound size={12} aria-hidden="true" />
                          <span>{t('generateConnector.credentials.primaryEntry')}</span>
                        </button>
                      )}
                      {selectedEngineId && selectedEngine && (
                        <GenerateProviderSettings
                          slot={slot}
                          engineId={selectedEngineId}
                          engineLabel={selectedEngine.display_name}
                          rows={capabilityRows}
                          engineOptions={editor.engineOptions}
                          baselineEngineOptions={editorBaseline.engineOptions}
                          onOptionChange={handleEngineOptionChange}
                        />
                      )}
                      {renderOpenAIAuthFields(slot, selectedEngineId)}
                      {renderOpenAIAudioFields(slot, selectedEngineId)}
                      {renderEngineOptionFields(slot, selectedEngineId)}
                      {candidates.length === 0 && (
                        <div className="rounded-lg border border-dashed border-ide-border px-3 py-2 text-xs text-ide-muted">
                          {t('generateConnector.sections.bindingSets.empty')}
                        </div>
                      )}
                    </div>
                  </div>
                )
              })}
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 md:grid-cols-2" hidden={scoped} style={scoped ? { display: 'none' } : undefined}>
            <div className="settings-row rounded-xl border border-transparent px-3 py-3">
              <div className="settings-row-content">
                <div className="settings-row-title">{t('generateConnector.fields.defaultToggle')}</div>
                <div className="settings-row-subtitle">{t('generateConnector.fields.defaultToggleHelp')}</div>
              </div>
              <label className="settings-toggle">
                <input type="checkbox" disabled={scoped} checked={scoped ? false : editor.isDefault} onChange={(event) => handleFieldChange('isDefault', event.target.checked)} />
                <span className="settings-toggle-knob" />
              </label>
            </div>
            <div className="settings-row rounded-xl border border-transparent px-3 py-3">
              <div className="settings-row-content">
                <div className="settings-row-title">{t('generateConnector.fields.activeToggle')}</div>
                <div className="settings-row-subtitle">{t('generateConnector.fields.activeToggleHelp')}</div>
              </div>
              <label className="settings-toggle">
                <input type="checkbox" checked={editor.isActive} onChange={(event) => handleFieldChange('isActive', event.target.checked)} />
                <span className="settings-toggle-knob" />
              </label>
            </div>
          </div>
        </div>
      </div>

      <div className="settings-save-bar settings-save-bar--embedded">
        <span className="settings-save-hint">{t('generateConnector.sections.editor.subtitle')}</span>
        <div className="flex flex-wrap items-center justify-end gap-2">
          {editor.mode === 'existing' && selectedBindingSetName && (
            <button type="button" className="btn-secondary-sm text-ide-error hover:text-ide-error" onClick={() => void handleDelete(selectedBindingSetName)} disabled={actionPending}>
              <Trash2 size={14} />
              <span>{t('generateConnector.actions.delete')}</span>
            </button>
          )}
          <button type="button" className="settings-save-btn" onClick={() => void handleSave()} disabled={actionPending}>
            {actionPending ? (
              <>
                <Loader2 size={14} className="animate-spin" />
                <span>{t('generateConnector.actions.saving')}</span>
              </>
            ) : (
              <>
                <Save size={14} />
                <span>{scoped ? scopedSaveLabel : t('generateConnector.actions.save')}</span>
              </>
            )}
          </button>
        </div>
      </div>
    </div>
  )
}

export default GenerateConnectorPanel

// Binding draft and persistence policy; effects and activation remain with the panel.
import { isRedactedEnvPlaceholder } from './envVariables'
import {
  type GenerateToolPayload,
  type GenerateSlot,
  type GenerateEngineEnvKeyRefs,
  type GenerateEngineOptions,
  type GenerateCredentialEnvKey,
  type GenerateBindingSet,
  EMPTY_SLOT_SELECTIONS,
  isRecord,
  normalizeSlotSelections,
  normalizeEnvKeyReference,
  normalizeEngineEnvKeyRefs,
  normalizeEngineOptions,
} from './generateContract'

export interface GenerateEditorState {
  mode: 'new' | 'existing'
  name: string
  displayName: string
  description: string
  slotSelections: Record<GenerateSlot, string | null>
  engineEnvKeyRefs: GenerateEngineEnvKeyRefs
  engineOptions: GenerateEngineOptions
  isDefault: boolean
  isActive: boolean
}

export const OPENAI_IMAGE_ENGINE_ID = 'openai_gpt_image_2'
export type GenerateOpenAIAuthMode = 'api_key' | 'oauth' | 'device_code'

export function isOpenAIImageOAuthMode(authMode: GenerateOpenAIAuthMode | null): authMode is 'oauth' | 'device_code' {
  return authMode === 'oauth' || authMode === 'device_code'
}

export function readOpenAIImageAuthMode(editorState: GenerateEditorState): GenerateOpenAIAuthMode | null {
  const value = String(editorState.engineOptions[OPENAI_IMAGE_ENGINE_ID]?.auth_mode || '').trim()
  return value === 'api_key' || value === 'oauth' || value === 'device_code' ? value : null
}

export function readOpenAIImageOAuthProfileId(editorState: GenerateEditorState): string {
  return String(editorState.engineOptions[OPENAI_IMAGE_ENGINE_ID]?.oauth_profile_id || '').trim()
}

export function readOpenAIImageOAuthResponsesModel(editorState: GenerateEditorState): string {
  return String(editorState.engineOptions[OPENAI_IMAGE_ENGINE_ID]?.oauth_responses_model || '').trim()
}

export function patchOpenAIImageAuth(
  editorState: GenerateEditorState,
  authMode: GenerateOpenAIAuthMode | null,
  oauthProfileId?: string | null,
): GenerateEditorState {
  const engineOptions = { ...editorState.engineOptions }
  const options = { ...(engineOptions[OPENAI_IMAGE_ENGINE_ID] || {}) }
  delete options.auth_method
  delete options.oauth_profile

  if (authMode) options.auth_mode = authMode
  else delete options.auth_mode

  if (isOpenAIImageOAuthMode(authMode)) {
    const profileId = oauthProfileId === undefined
      ? String(options.oauth_profile_id || '').trim()
      : String(oauthProfileId || '').trim()
    if (profileId) options.oauth_profile_id = profileId
    else delete options.oauth_profile_id
  } else {
    delete options.oauth_profile_id
    delete options.oauth_responses_model
  }

  if (Object.keys(options).length > 0) engineOptions[OPENAI_IMAGE_ENGINE_ID] = options
  else delete engineOptions[OPENAI_IMAGE_ENGINE_ID]
  return { ...editorState, engineOptions }
}

export function patchOpenAIImageOAuthResponsesModel(
  editorState: GenerateEditorState,
  model: string | null,
): GenerateEditorState {
  const engineOptions = { ...editorState.engineOptions }
  const options = { ...(engineOptions[OPENAI_IMAGE_ENGINE_ID] || {}) }
  const normalizedModel = String(model || '').trim()
  if (normalizedModel) options.oauth_responses_model = normalizedModel
  else delete options.oauth_responses_model
  if (Object.keys(options).length > 0) engineOptions[OPENAI_IMAGE_ENGINE_ID] = options
  else delete engineOptions[OPENAI_IMAGE_ENGINE_ID]
  return { ...editorState, engineOptions }
}

export function getOpenAIImageAuthValidationIssue(
  editorState: GenerateEditorState,
): 'auth_mode' | 'oauth_profile_id' | 'oauth_responses_model' | null {
  if (editorState.slotSelections.IMAGE !== OPENAI_IMAGE_ENGINE_ID) return null
  const authMode = readOpenAIImageAuthMode(editorState)
  if (!authMode) return 'auth_mode'
  if (isOpenAIImageOAuthMode(authMode) && !readOpenAIImageOAuthProfileId(editorState)) return 'oauth_profile_id'
  if (isOpenAIImageOAuthMode(authMode) && !readOpenAIImageOAuthResponsesModel(editorState)) return 'oauth_responses_model'
  return null
}

export function buildEditorState(bindingSet: GenerateBindingSet, mode: 'new' | 'existing'): GenerateEditorState {
  return {
    mode,
    name: mode === 'existing' ? bindingSet.name : '',
    displayName: bindingSet.display_name || '',
    description: bindingSet.description || '',
    slotSelections: normalizeSlotSelections(bindingSet.slot_selections),
    engineEnvKeyRefs: normalizeEngineEnvKeyRefs(bindingSet.engine_env_key_refs),
    engineOptions: normalizeEngineOptions(bindingSet.engine_options),
    isDefault: bindingSet.is_default,
    isActive: bindingSet.is_active,
  }
}

export function buildEmptyEditorState(template?: GenerateBindingSet | null): GenerateEditorState {
  return template
    ? buildEditorState({ ...template, is_default: false }, 'new')
    : {
      mode: 'new',
      name: '',
      displayName: '',
      description: '',
      slotSelections: { ...EMPTY_SLOT_SELECTIONS },
      engineEnvKeyRefs: {},
      engineOptions: {},
      isDefault: false,
      isActive: true,
    }
}

export function sanitizeCredentialDraftEnvKey(value: string): string {
  return isRedactedEnvPlaceholder(value) ? '' : value
}

export function resolveInitialCredentialDraftEnvKey(
  item: GenerateCredentialEnvKey,
  currentRefs: Record<string, string>,
): string {
  return normalizeEnvKeyReference(currentRefs[item.default_env_key])
    || normalizeEnvKeyReference(item.env_key_ref)
    || item.default_env_key
}

export function resolveCredentialDraftEnvKey(
  item: GenerateCredentialEnvKey,
  draftRefs: Record<string, string>,
): string {
  if (Object.prototype.hasOwnProperty.call(draftRefs, item.default_env_key)) {
    return sanitizeCredentialDraftEnvKey(draftRefs[item.default_env_key] || '')
  }
  return normalizeEnvKeyReference(item.env_key_ref) || item.default_env_key
}

export function resolveCredentialEnvKeyForPersistence(
  item: GenerateCredentialEnvKey,
  draftRefs: Record<string, string>,
): string {
  return normalizeEnvKeyReference(resolveCredentialDraftEnvKey(item, draftRefs)) || ''
}

export function pruneEngineEnvKeyRefsForEditor(editorState: GenerateEditorState, refs: GenerateEngineEnvKeyRefs = editorState.engineEnvKeyRefs): GenerateEngineEnvKeyRefs {
  const selectedEngineIds = new Set(
    Object.values(editorState.slotSelections).filter((value): value is string => Boolean(value)),
  )
  const normalized: GenerateEngineEnvKeyRefs = {}
  Object.entries(refs).forEach(([engineId, engineRefs]) => {
    if (!selectedEngineIds.has(engineId)) return
    const normalizedRefs: Record<string, string> = {}
    Object.entries(engineRefs || {}).forEach(([defaultKey, envKeyRef]) => {
      const normalizedDefault = defaultKey.trim()
      const normalizedRef = normalizeEnvKeyReference(envKeyRef)
      if (!normalizedDefault || !normalizedRef || normalizedDefault === normalizedRef) return
      normalizedRefs[normalizedDefault] = normalizedRef
    })
    if (Object.keys(normalizedRefs).length > 0) normalized[engineId] = normalizedRefs
  })
  return normalized
}

export function pruneEngineOptionsForEditor(
  editorState: GenerateEditorState,
  engineOptions: GenerateEngineOptions = editorState.engineOptions,
): GenerateEngineOptions {
  const selectedEngineIds = new Set(
    Object.values(editorState.slotSelections).filter((value): value is string => Boolean(value)),
  )
  const normalized: GenerateEngineOptions = {}
  Object.entries(normalizeEngineOptions(engineOptions)).forEach(([engineId, options]) => {
    if (selectedEngineIds.has(engineId)) normalized[engineId] = options
  })
  return normalized
}

export function buildSlotSelectionsPayload(editorState: GenerateEditorState): Record<string, string> {
  return Object.fromEntries(
    Object.entries(editorState.slotSelections)
      .filter(([, value]) => Boolean(value))
      .map(([slot, value]) => [slot, value as string]),
  )
}

export function buildBindingSetUpsertPayload(editorState: GenerateEditorState, engineEnvKeyRefs: GenerateEngineEnvKeyRefs = editorState.engineEnvKeyRefs): GenerateToolPayload {
  const bindingSetName = editorState.name.trim()
  return {
    action: 'upsert_binding_set',
    binding_set: bindingSetName,
    name: bindingSetName,
    display_name: editorState.displayName.trim() || undefined,
    description: editorState.description.trim() || undefined,
    slot_selections: buildSlotSelectionsPayload(editorState),
    engine_env_key_refs: pruneEngineEnvKeyRefsForEditor(editorState, engineEnvKeyRefs),
    engine_options: pruneEngineOptionsForEditor(editorState),
    is_default: editorState.isDefault,
    is_active: editorState.isActive,
  }
}

function sortFingerprintValue(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(sortFingerprintValue)
  if (!isRecord(value)) return value
  return Object.fromEntries(
    Object.entries(value)
      .sort(([left], [right]) => left.localeCompare(right))
      .map(([key, item]) => [key, sortFingerprintValue(item)]),
  )
}

function fingerprintValue(value: unknown): string {
  return JSON.stringify(sortFingerprintValue(value))
}

export function buildEditorPersistenceFingerprint(editorState: GenerateEditorState): string {
  return fingerprintValue({
    mode: editorState.mode,
    name: editorState.name.trim(),
    display_name: editorState.displayName.trim(),
    description: editorState.description.trim(),
    slot_selections: buildSlotSelectionsPayload(editorState),
    engine_env_key_refs: pruneEngineEnvKeyRefsForEditor(editorState),
    engine_options: pruneEngineOptionsForEditor(editorState),
    is_default: editorState.isDefault,
    is_active: editorState.isActive,
  })
}

export function buildEditorCapabilityFingerprint(editorState: GenerateEditorState): string {
  return fingerprintValue({
    slot_selections: buildSlotSelectionsPayload(editorState),
    engine_env_key_refs: pruneEngineEnvKeyRefsForEditor(editorState),
    engine_options: pruneEngineOptionsForEditor(editorState),
  })
}

export function mergeCredentialRefDrafts(
  currentRefs: GenerateEngineEnvKeyRefs,
  engineId: string,
  credentialItems: GenerateCredentialEnvKey[],
  draftRefs: Record<string, string>,
): GenerateEngineEnvKeyRefs {
  const nextRefs: GenerateEngineEnvKeyRefs = { ...currentRefs }
  const nextEngineRefs: Record<string, string> = { ...(currentRefs[engineId] || {}) }

  credentialItems.forEach((item) => {
    const envKeyRef = resolveCredentialEnvKeyForPersistence(item, draftRefs)
    if (!envKeyRef || envKeyRef === item.default_env_key) {
      delete nextEngineRefs[item.default_env_key]
      return
    }
    nextEngineRefs[item.default_env_key] = envKeyRef
  })

  if (Object.keys(nextEngineRefs).length > 0) {
    nextRefs[engineId] = nextEngineRefs
  } else {
    delete nextRefs[engineId]
  }
  return nextRefs
}

import type {
  Connector,
  ConnectorApplicationOwnership,
  ConnectorAuthMode,
} from '../../api/integrationOps.contract'

export type AuthPurpose =
  | 'account_connection'
  | 'personal_access_token'
  | 'api_key'
  | 'api_token'
  | 'bot_connection'
  | 'access_key_secret'
  | 'own_oauth_app'
  | 'workload_identity'
  | 'cli_device_sign_in'

export type AuthPurposeGroup = 'standard' | 'advanced'
export type AuthPresentationSource = 'structured' | 'legacy'

export type AuthPurposeTranslationKey =
  | 'connectors.authPurpose.accountConnection'
  | 'connectors.authPurpose.personalAccessToken'
  | 'connectors.authPurpose.apiKey'
  | 'connectors.authPurpose.apiToken'
  | 'connectors.authPurpose.botConnection'
  | 'connectors.authPurpose.accessKeySecret'
  | 'connectors.authPurpose.ownOAuthApp'
  | 'connectors.authPurpose.workloadIdentity'
  | 'connectors.authPurpose.cliDeviceSignIn'

export interface AuthPresentationItem {
  mode: ConnectorAuthMode | null
  canonicalModeId: string
  legacyActionAlias: string
  purpose: AuthPurpose
  group: AuthPurposeGroup
  labelKey: AuthPurposeTranslationKey
  descriptionKey: `${AuthPurposeTranslationKey}Description`
  sortRank: number
  isPrimary: boolean
  implementationStatus: string
  sourceIndex: number
}

export type AuthPresentationIssueCode =
  | 'ambiguous_legacy_alias'
  | 'missing_legacy_action'
  | 'unclassified_canonical_mode'
  | 'unsupported_implementation'

export interface AuthPresentationIssue {
  code: AuthPresentationIssueCode
  canonicalModeIds: string[]
  legacyActionAlias?: string
}

export interface AuthPresentationProjection {
  source: AuthPresentationSource
  items: AuthPresentationItem[]
  issues: AuthPresentationIssue[]
}

interface ConnectorAuthPresentationInput {
  id?: string
  auth_type?: string
  auth_mode?: string
  available_auth_modes?: string[]
  auth_capability?: {
    primary_mode?: string
    supported_modes?: ConnectorAuthMode[]
  }
  availability?: { selectable?: boolean }
  metadata?: Record<string, unknown>
}

const EXECUTABLE_IMPLEMENTATION_STATUSES = new Set(['enabled', 'compatibility_only'])
const NON_INTERACTIVE_ALIASES = new Set(['none', ''])

const PURPOSE_TRANSLATION_KEYS: Record<AuthPurpose, AuthPurposeTranslationKey> = {
  account_connection: 'connectors.authPurpose.accountConnection',
  personal_access_token: 'connectors.authPurpose.personalAccessToken',
  api_key: 'connectors.authPurpose.apiKey',
  api_token: 'connectors.authPurpose.apiToken',
  bot_connection: 'connectors.authPurpose.botConnection',
  access_key_secret: 'connectors.authPurpose.accessKeySecret',
  own_oauth_app: 'connectors.authPurpose.ownOAuthApp',
  workload_identity: 'connectors.authPurpose.workloadIdentity',
  cli_device_sign_in: 'connectors.authPurpose.cliDeviceSignIn',
}

const PURPOSE_SORT_RANK: Record<AuthPurpose, number> = {
  account_connection: 10,
  personal_access_token: 20,
  api_key: 30,
  api_token: 40,
  bot_connection: 50,
  access_key_secret: 60,
  own_oauth_app: 70,
  workload_identity: 80,
  cli_device_sign_in: 90,
}

function normalize(value: unknown): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

function getMetadataTokenLabel(connector: ConnectorAuthPresentationInput): string {
  const value = connector.metadata?.token_label
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

function isOAuthProtocol(protocol: string): boolean {
  return protocol === 'oauth2' || protocol === 'oauth1'
}

function isInteractiveOAuth(mode: ConnectorAuthMode): boolean {
  const protocol = normalize(mode.protocol)
  const flow = normalize(mode.flow)
  return isOAuthProtocol(protocol) && (
    flow === 'authorization_code' ||
    flow === 'device_authorization' ||
    flow === 'device_code'
  )
}

function isAdvancedOwnership(ownership: ConnectorApplicationOwnership): boolean {
  return ownership === 'user_byo' ||
    ownership === 'provider_cli' ||
    ownership === 'workload_identity'
}

function classifyStructuredMode(
  connector: ConnectorAuthPresentationInput,
  mode: ConnectorAuthMode,
): AuthPurpose | null {
  const ownership = mode.application_ownership
  const protocol = normalize(mode.protocol)
  const flow = normalize(mode.flow)
  const provisioning = normalize(mode.provisioning)
  const credentialKind = normalize(mode.credential_kind)
  const tokenLabel = getMetadataTokenLabel(connector)

  if (
    ownership === 'workload_identity' ||
    credentialKind.includes('workload') ||
    credentialKind.includes('service_account') ||
    credentialKind.includes('service_identity')
  ) {
    return 'workload_identity'
  }

  if (
    ownership === 'provider_cli' ||
    flow === 'device_authorization' ||
    flow === 'device_code' ||
    provisioning === 'provider_cli' ||
    provisioning === 'device_authorization'
  ) {
    return 'cli_device_sign_in'
  }

  if (isOAuthProtocol(protocol) && ownership === 'user_byo' && flow !== 'manual_credential') {
    return 'own_oauth_app'
  }

  if (
    credentialKind.includes('access_key_secret') ||
    credentialKind.includes('static_credential_pair') ||
    protocol === 'derived_jwt' ||
    protocol === 'hmac'
  ) {
    return 'access_key_secret'
  }

  if (
    credentialKind.includes('bot') ||
    tokenLabel.includes('bot token') ||
    tokenLabel.includes('bot credential')
  ) {
    return 'bot_connection'
  }

  if (protocol === 'static_token' || protocol === 'api_key') {
    if (credentialKind === 'personal_access_token' || tokenLabel.includes('personal access token')) {
      return 'personal_access_token'
    }
    if (credentialKind === 'api_key' || tokenLabel.includes('api key')) {
      return 'api_key'
    }
    return 'api_token'
  }

  if (isInteractiveOAuth(mode) || protocol === 'oauth2' || protocol === 'oauth1') {
    return 'account_connection'
  }

  return null
}

function resolveGroup(mode: ConnectorAuthMode | null, purpose: AuthPurpose): AuthPurposeGroup {
  if (purpose === 'own_oauth_app' || purpose === 'workload_identity' || purpose === 'cli_device_sign_in') {
    return 'advanced'
  }
  if (mode && isAdvancedOwnership(mode.application_ownership)) {
    return 'advanced'
  }
  return 'standard'
}

function buildItem(
  mode: ConnectorAuthMode | null,
  canonicalModeId: string,
  legacyActionAlias: string,
  purpose: AuthPurpose,
  primaryModeId: string,
  implementationStatus: string,
  sourceIndex: number,
): AuthPresentationItem {
  const labelKey = PURPOSE_TRANSLATION_KEYS[purpose]
  return {
    mode,
    canonicalModeId,
    legacyActionAlias,
    purpose,
    group: resolveGroup(mode, purpose),
    labelKey,
    descriptionKey: `${labelKey}Description`,
    sortRank: PURPOSE_SORT_RANK[purpose],
    isPrimary: canonicalModeId === primaryModeId,
    implementationStatus,
    sourceIndex,
  }
}

function sortItems(items: AuthPresentationItem[]): AuthPresentationItem[] {
  return [...items].sort((left, right) => {
    if (left.group !== right.group) return left.group === 'standard' ? -1 : 1
    if (left.isPrimary !== right.isPrimary) return left.isPrimary ? -1 : 1
    if (left.sortRank !== right.sortRank) return left.sortRank - right.sortRank
    return left.sourceIndex - right.sourceIndex
  })
}

function projectStructuredModes(connector: ConnectorAuthPresentationInput): AuthPresentationProjection {
  const modes = connector.auth_capability?.supported_modes || []
  const primaryModeId = normalize(connector.auth_capability?.primary_mode)
  const issues: AuthPresentationIssue[] = []
  const candidates: AuthPresentationItem[] = []

  modes.forEach((mode, sourceIndex) => {
    if (!mode || mode.selectable !== true) return

    const canonicalModeId = normalize(mode.id)
    const legacyActionAlias = normalize(mode.legacy_alias)
    if (!canonicalModeId || !legacyActionAlias || NON_INTERACTIVE_ALIASES.has(legacyActionAlias)) {
      if (legacyActionAlias && NON_INTERACTIVE_ALIASES.has(legacyActionAlias)) return
      issues.push({
        code: 'missing_legacy_action',
        canonicalModeIds: canonicalModeId ? [canonicalModeId] : [],
      })
      return
    }

    const implementationStatus = normalize(mode.implementation_status)
    if (!EXECUTABLE_IMPLEMENTATION_STATUSES.has(implementationStatus)) {
      issues.push({
        code: 'unsupported_implementation',
        canonicalModeIds: [canonicalModeId],
        legacyActionAlias,
      })
      return
    }

    const purpose = classifyStructuredMode(connector, mode)
    if (!purpose) {
      issues.push({
        code: 'unclassified_canonical_mode',
        canonicalModeIds: [canonicalModeId],
        legacyActionAlias,
      })
      return
    }

    candidates.push(buildItem(
      mode,
      canonicalModeId,
      legacyActionAlias,
      purpose,
      primaryModeId,
      implementationStatus,
      sourceIndex,
    ))
  })

  const modesByAlias = new Map<string, AuthPresentationItem[]>()
  candidates.forEach((item) => {
    const group = modesByAlias.get(item.legacyActionAlias) || []
    group.push(item)
    modesByAlias.set(item.legacyActionAlias, group)
  })

  const aliasIssues = [...modesByAlias.entries()].flatMap(([legacyActionAlias, items]) => {
    const canonicalModeIds = [...new Set(items.map((item) => item.canonicalModeId))]
    return canonicalModeIds.length > 1
      ? [{ code: 'ambiguous_legacy_alias' as const, canonicalModeIds, legacyActionAlias }]
      : []
  })
  if (aliasIssues.length > 0) {
    return { source: 'structured', items: [], issues: [...issues, ...aliasIssues] }
  }

  return { source: 'structured', items: sortItems(candidates), issues }
}

function classifyLegacyAlias(alias: string): AuthPurpose | null {
  if (alias === 'oauth2' || alias === 'oauth1' || alias === 'oauth1_manual') return 'account_connection'
  if (alias === 'token' || alias === 'bearer') return 'api_token'
  if (alias === 'aksk_jwt' || alias === 'static_credential_pair' || alias === 'coupang_hmac') {
    return 'access_key_secret'
  }
  return null
}

function projectLegacyModes(connector: ConnectorAuthPresentationInput): AuthPresentationProjection {
  const rawModes = Array.isArray(connector.available_auth_modes) && connector.available_auth_modes.length > 0
    ? connector.available_auth_modes
    : [connector.auth_mode || connector.auth_type || 'none']
  const seen = new Set<string>()
  const issues: AuthPresentationIssue[] = []
  const items: AuthPresentationItem[] = []

  rawModes.forEach((rawMode, sourceIndex) => {
    const alias = normalize(rawMode)
    if (!alias || seen.has(alias) || NON_INTERACTIVE_ALIASES.has(alias)) return
    seen.add(alias)
    const purpose = classifyLegacyAlias(alias)
    if (!purpose) {
      issues.push({
        code: 'unclassified_canonical_mode',
        canonicalModeIds: [alias],
        legacyActionAlias: alias,
      })
      return
    }
    items.push(buildItem(null, alias, alias, purpose, alias, 'legacy', sourceIndex))
  })

  return { source: 'legacy', items: sortItems(items), issues }
}

export function projectConnectorAuthPresentation(
  connector: ConnectorAuthPresentationInput | Connector,
): AuthPresentationProjection {
  const supportedModes = connector.auth_capability?.supported_modes
  const hasStructuredModes = Array.isArray(supportedModes) && supportedModes.length > 0
  const source: AuthPresentationSource = hasStructuredModes ? 'structured' : 'legacy'

  if (connector.availability?.selectable === false) {
    return { source, items: [], issues: [] }
  }

  return hasStructuredModes
    ? projectStructuredModes(connector)
    : projectLegacyModes(connector)
}

export type OAuthCredentialRequirement =
  | 'start_oauth'
  | 'open_own_oauth_app'
  | 'deployment_not_configured'

export interface OAuthCredentialRequirementInput {
  item: AuthPresentationItem | undefined
  usesDynamicClientRegistration: boolean
  hasServerCredentials: boolean
  hasUserCredentials: boolean
  needsRedirectUri: boolean
}

export function resolveOAuthCredentialRequirement({
  item,
  usesDynamicClientRegistration,
  hasServerCredentials,
  hasUserCredentials,
  needsRedirectUri,
}: OAuthCredentialRequirementInput): OAuthCredentialRequirement {
  if (usesDynamicClientRegistration) return 'start_oauth'
  if ((hasServerCredentials || hasUserCredentials) && !needsRedirectUri) return 'start_oauth'
  if (item?.purpose === 'own_oauth_app') return 'open_own_oauth_app'
  return 'deployment_not_configured'
}

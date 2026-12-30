import type { TranslationKey } from '../../../locales'

type TranslateFn = (key: TranslationKey, params?: Record<string, string | number>) => string

interface ConnectorLocalizationRule {
  displayNameKey: TranslationKey
  descriptionKey?: TranslationKey
}

export interface ConnectorPresentationInput {
  id?: string | null
  connector_type?: string | null
  display_name?: string | null
  description?: string | null
}

const CONNECTOR_LOCALIZATION_RULES: Record<string, ConnectorLocalizationRule> = {
  'native-user': {
    displayNameKey: 'nativeConnectors.user.title',
    descriptionKey: 'nativeConnectors.user.subtitle',
  },
  'native-skills': {
    displayNameKey: 'nativeConnectors.skills.title',
    descriptionKey: 'nativeConnectors.skills.subtitle',
  },
  'native-feedback': {
    displayNameKey: 'feedbackConnector.title',
    descriptionKey: 'feedbackConnector.subtitle',
  },
  canva: {
    displayNameKey: 'connectors.canva.title',
    descriptionKey: 'connectors.canva.description',
  },
  rea: {
    displayNameKey: 'connectors.rea.title',
    descriptionKey: 'connectors.rea.description',
  },
  unreal_engine: {
    displayNameKey: 'connectors.unrealEngine.title',
    descriptionKey: 'connectors.unrealEngine.description',
  },
  blender: {
    displayNameKey: 'connectors.blender.title',
    descriptionKey: 'connectors.blender.description',
  },
  'native-agents': {
    displayNameKey: 'nativeConnectors.agents.title',
    descriptionKey: 'nativeConnectors.agents.subtitle',
  },
  'native-ask': {
    displayNameKey: 'nativeConnectors.ask.title',
    descriptionKey: 'nativeConnectors.ask.subtitle',
  },
  'native-board': {
    displayNameKey: 'nativeConnectors.board.title',
    descriptionKey: 'nativeConnectors.board.subtitle',
  },
  'native-computer-use': {
    displayNameKey: 'nativeConnectors.computerUse.title',
    descriptionKey: 'nativeConnectors.computerUse.subtitle',
  },
  'native-world': {
    displayNameKey: 'nativeConnectors.world.title',
    descriptionKey: 'nativeConnectors.world.subtitle',
  },
  'native-ai-network': {
    displayNameKey: 'aiNetworkConnector.title',
    descriptionKey: 'aiNetworkConnector.subtitle',
  },
  'native-admin': {
    displayNameKey: 'adminConnector.title',
    descriptionKey: 'adminConnector.subtitle',
  },
  'native-fs': {
    displayNameKey: 'filesystemConnector.title',
    descriptionKey: 'filesystemConnector.subtitle',
  },
  'native-generate': {
    displayNameKey: 'generateConnector.title',
    descriptionKey: 'generateConnector.subtitle',
  },
  'native-terminal': {
    displayNameKey: 'terminalConnector.title',
    descriptionKey: 'terminalConnector.subtitle',
  },
  'native-messenger': {
    displayNameKey: 'messengerConnector.title',
    descriptionKey: 'messengerConnector.subtitle',
  },
  'native-realtime': {
    displayNameKey: 'realtimeConnector.title',
    descriptionKey: 'realtimeConnector.subtitle',
  },
  'native-ai-manager': {
    displayNameKey: 'aiManagerConnector.title',
    descriptionKey: 'aiManagerConnector.subtitle',
  },
  'native-tool-manager': {
    displayNameKey: 'toolManagerConnector.title',
    descriptionKey: 'toolManagerConnector.subtitle',
  },
  'native-browser': {
    displayNameKey: 'nativeConnectors.browser.title',
    descriptionKey: 'nativeConnectors.browser.subtitle',
  },
  'native-corpus': {
    displayNameKey: 'nativeConnectors.corpus.title',
    descriptionKey: 'nativeConnectors.corpus.subtitle',
  },
  'native-assets': {
    displayNameKey: 'nativeConnectors.assets.title',
    descriptionKey: 'nativeConnectors.assets.subtitle',
  },
  'native-ui-app': {
    displayNameKey: 'nativeConnectors.uiApp.title',
    descriptionKey: 'nativeConnectors.uiApp.subtitle',
  },
  'native-plan': {
    displayNameKey: 'nativeConnectors.plan.title',
    descriptionKey: 'nativeConnectors.plan.subtitle',
  },
  'native-trigger': {
    displayNameKey: 'nativeConnectors.trigger.title',
    descriptionKey: 'nativeConnectors.trigger.subtitle',
  },
  'native-session': {
    displayNameKey: 'nativeConnectors.session.title',
    descriptionKey: 'nativeConnectors.session.subtitle',
  },
  'native-device-core': {
    displayNameKey: 'nativeConnectors.deviceCore.title',
    descriptionKey: 'nativeConnectors.deviceCore.subtitle',
  },
  'native-device-platform-desktop': {
    displayNameKey: 'nativeConnectors.deviceDesktop.title',
    descriptionKey: 'nativeConnectors.deviceDesktop.subtitle',
  },
  'native-device-platform-android': {
    displayNameKey: 'nativeConnectors.deviceAndroid.title',
    descriptionKey: 'nativeConnectors.deviceAndroid.subtitle',
  },
}

const NATIVE_DISPLAY_NAME_RULES: Record<string, ConnectorLocalizationRule> = {
  skills: CONNECTOR_LOCALIZATION_RULES['native-skills'],
  subagents: CONNECTOR_LOCALIZATION_RULES['native-agents'],
  ask: CONNECTOR_LOCALIZATION_RULES['native-ask'],
  board: CONNECTOR_LOCALIZATION_RULES['native-board'],
  windowscomputeruse: CONNECTOR_LOCALIZATION_RULES['native-computer-use'],
  world: CONNECTOR_LOCALIZATION_RULES['native-world'],
  ainetwork: CONNECTOR_LOCALIZATION_RULES['native-ai-network'],
  admincontrol: CONNECTOR_LOCALIZATION_RULES['native-admin'],
  filesystem: CONNECTOR_LOCALIZATION_RULES['native-fs'],
  generate: CONNECTOR_LOCALIZATION_RULES['native-generate'],
  fileaccess: CONNECTOR_LOCALIZATION_RULES['native-fs'],
  file: CONNECTOR_LOCALIZATION_RULES['native-fs'],
  console: CONNECTOR_LOCALIZATION_RULES['native-terminal'],
  messengerbridge: CONNECTOR_LOCALIZATION_RULES['native-messenger'],
  messenger: CONNECTOR_LOCALIZATION_RULES['native-messenger'],
  realtimeactivity: CONNECTOR_LOCALIZATION_RULES['native-realtime'],
  aimanager: CONNECTOR_LOCALIZATION_RULES['native-ai-manager'],
  toolmanager: CONNECTOR_LOCALIZATION_RULES['native-tool-manager'],
  browser: CONNECTOR_LOCALIZATION_RULES['native-browser'],
  corpus: CONNECTOR_LOCALIZATION_RULES['native-corpus'],
  assets: CONNECTOR_LOCALIZATION_RULES['native-assets'],
  asset: CONNECTOR_LOCALIZATION_RULES['native-assets'],
  uiapp: CONNECTOR_LOCALIZATION_RULES['native-ui-app'],
  artifactapp: CONNECTOR_LOCALIZATION_RULES['native-ui-app'],
  plan: CONNECTOR_LOCALIZATION_RULES['native-plan'],
  trigger: CONNECTOR_LOCALIZATION_RULES['native-trigger'],
  triggers: CONNECTOR_LOCALIZATION_RULES['native-trigger'],
  session: CONNECTOR_LOCALIZATION_RULES['native-session'],
  sessions: CONNECTOR_LOCALIZATION_RULES['native-session'],
  devicecore: CONNECTOR_LOCALIZATION_RULES['native-device-core'],
  desktopdevice: CONNECTOR_LOCALIZATION_RULES['native-device-platform-desktop'],
  androiddevice: CONNECTOR_LOCALIZATION_RULES['native-device-platform-android'],
}

function normalizeText(value: unknown): string {
  if (typeof value !== 'string') return ''
  return value.trim()
}

function normalizeDisplayName(value: unknown): string {
  return normalizeText(value)
    .toLowerCase()
    .replace(/[^a-z0-9\uAC00-\uD7A3]+/g, '')
}

export function resolveConnectorPresentation(
  connector: ConnectorPresentationInput,
  t: TranslateFn
): { displayName: string; description: string } {
  const id = normalizeText(connector.id)
  const type = normalizeText(connector.connector_type).toLowerCase()
  const displayNameKey = normalizeDisplayName(connector.display_name)
  const rule = id
    ? CONNECTOR_LOCALIZATION_RULES[id]
    : undefined

  const fallbackRule = type === 'native' ? NATIVE_DISPLAY_NAME_RULES[displayNameKey] : undefined
  const connectorRule = rule || fallbackRule
  const fallbackDisplayName = normalizeText(connector.display_name) || id
  const fallbackDescription = normalizeText(connector.description)

  return {
    displayName: connectorRule?.displayNameKey ? t(connectorRule.displayNameKey) : fallbackDisplayName,
    description: connectorRule?.descriptionKey ? t(connectorRule.descriptionKey) : fallbackDescription,
  }
}

// Presentation-only aliases for reviewed primary actions. The caller
// supplies matched connector ownership; canonical names and schemas stay intact.
export function resolveConnectorToolPresentation(
  connectorId: string | undefined,
  item: { id: string; label: string; description: string },
  t: TranslateFn,
): { label: string; description: string } {
  // REA leaf manifest actions use these exact official tool IDs. Unknown tools
  // and other connectors retain upstream text; never strip a runtime prefix.
  if (connectorId === 'native-skills') {
    const keys = { skill_search: 'search', skill_manage: 'manage', invoke_skill: 'invoke' } as const
    const key = keys[item.id as keyof typeof keys]
    if (!key) return item
    return {
      label: t(`nativeConnectors.skills.${key}.label`),
      description: t(`nativeConnectors.skills.${key}.description`),
    }
  }
  if (connectorId === 'rea') {
    const reaKeys = {
      binary_session: 'readiness',
      analyze_javascript_application: 'javascript',
      inspect_managed_artifact: 'managedArtifact',
      inspect_managed_members: 'managedMembers',
      inspect_analysis_view: 'analysisView',
      get_evidence_bundle: 'evidenceBundle',
    } as const
    const key = reaKeys[item.id as keyof typeof reaKeys]
    if (!key) return item
    return {
      label: t(`connectors.rea.${key}.label`),
      description: t(`connectors.rea.${key}.description`),
    }
  }
  if (connectorId === 'unreal_engine') {
    // Exact upstream meta-tool IDs only. Registered names/provenance remain
    // owned by the generic MCP projection; eager/future tools stay upstream.
    const keys = {
      list_toolsets: 'listToolsets',
      describe_toolset: 'describeToolset',
      call_tool: 'callTool',
    } as const
    const key = keys[item.id as keyof typeof keys]
    if (!key) return item
    return {
      label: t(`connectors.unrealEngine.${key}.label`),
      description: t(`connectors.unrealEngine.${key}.description`),
    }
  }
  if (connectorId !== 'blender') return item
  const keys: Record<string, string> = {
    get_objects_summary: 'sceneObjects',
    get_object_detail_summary: 'objectDetails',
    get_python_api_docs: 'apiDocs',
    get_screenshot_of_window_as_image: 'screenshot',
    execute_blender_code: 'executePython',
  }
  const key = keys[item.id]
  if (!key) return item
  return {
    label: t(`connectors.blender.${key}.label` as TranslationKey),
    description: t(`connectors.blender.${key}.description` as TranslationKey),
  }
}

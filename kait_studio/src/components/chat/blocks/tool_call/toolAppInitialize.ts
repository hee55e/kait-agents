type JsonObject = Record<string, unknown>

export type ToolAppPlatform = 'web' | 'desktop' | 'mobile'
export type ToolAppTheme = 'light' | 'dark'

export interface ToolAppHostInfo {
  name: string
  version: string
}

export interface BuildToolAppInitializeResultInput {
  protocolVersion: string
  hostInfo: ToolAppHostInfo
  theme: ToolAppTheme
  platform: ToolAppPlatform
  locale: string
  timeZone: string
  userAgent: string
  toolName: string
  toolCallId?: string
  toolInputSchema?: unknown
}

function isObject(value: unknown): value is JsonObject {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

function toStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.filter((item): item is string => typeof item === 'string')
}

function buildDefaultToolInputSchema(): JsonObject {
  return {
    type: 'object',
    properties: {},
    required: [],
  }
}

export function normalizeToolInputSchema(schema: unknown): JsonObject {
  if (!isObject(schema)) {
    return buildDefaultToolInputSchema()
  }

  const schemaType = schema.type
  if (schemaType !== undefined && schemaType !== 'object') {
    return buildDefaultToolInputSchema()
  }

  return {
    ...schema,
    type: 'object',
    properties: isObject(schema.properties) ? schema.properties : {},
    required: toStringList(schema.required),
  }
}

function buildSupportedModalities(): JsonObject {
  return {
    text: {},
    image: {},
    audio: {},
    resource: {},
    resourceLink: {},
    structuredContent: {},
  }
}

export function buildToolAppInitializeResult(input: BuildToolAppInitializeResultInput): JsonObject {
  const supportedModalities = buildSupportedModalities()
  const toolInfo: JsonObject = {
    tool: {
      name: input.toolName,
      inputSchema: normalizeToolInputSchema(input.toolInputSchema),
    },
  }

  if (input.toolCallId) {
    toolInfo.id = input.toolCallId
  }

  return {
    protocolVersion: input.protocolVersion,
    hostInfo: input.hostInfo,
    hostCapabilities: {
      openLinks: {},
      logging: {},
      serverTools: {},
      serverResources: {},
      message: supportedModalities,
      updateModelContext: supportedModalities,
    },
    hostContext: {
      theme: input.theme,
      platform: input.platform,
      locale: input.locale,
      timeZone: input.timeZone,
      userAgent: input.userAgent,
      displayMode: 'inline',
      availableDisplayModes: ['inline'],
      toolInfo,
    },
  }
}

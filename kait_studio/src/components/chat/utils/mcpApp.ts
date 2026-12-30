export interface MCPAppArtifactPayload {
  resourceUri: string
  toolName: string
  toolCallId?: string
  inputSchema?: Record<string, unknown>
  input?: Record<string, unknown>
  result?: unknown
  visibility?: string[]
  bridgeKind?: string
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as Record<string, unknown>
}

function pickString(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : undefined
}

function pickVisibility(value: unknown): string[] | undefined {
  if (!Array.isArray(value)) return undefined
  const items = value
    .map((entry) => (typeof entry === 'string' ? entry.trim() : ''))
    .filter((entry) => entry.length > 0)
  return items.length > 0 ? Array.from(new Set(items)) : undefined
}

export function extractToolAppArtifactPayload(
  artifactData: unknown,
  fallbackToolName?: string
): MCPAppArtifactPayload | null {
  const artifact = asRecord(artifactData)
  if (!artifact) return null

  const container = asRecord(artifact.tool_app) || asRecord(artifact.mcp_app)
  const raw = container || artifact

  const resourceUri = pickString(raw.resource_uri) || pickString(raw.resourceUri)
  if (!resourceUri) return null

  const toolName =
    pickString(raw.tool_name) ||
    pickString(raw.toolName) ||
    pickString(fallbackToolName)
  if (!toolName) return null

  const toolCallId = pickString(raw.tool_call_id) || pickString(raw.toolCallId)
  const inputSchema = asRecord(raw.input_schema) || asRecord(raw.inputSchema) || undefined
  const input = asRecord(raw.input) || undefined
  const result = raw.result
  const visibility = pickVisibility(raw.visibility)
  const bridgeKind = pickString(raw.bridge_kind) || pickString(raw.bridgeKind)

  return {
    resourceUri,
    toolName,
    toolCallId,
    inputSchema,
    input,
    result,
    visibility,
    bridgeKind,
  }
}

export function resolveToolAppTemplateOverride(
  outputType: unknown,
  artifactData: unknown,
  fallbackToolName?: string
): string | undefined {
  if (typeof outputType !== 'string' || outputType.trim().toLowerCase() !== 'app') {
    return undefined
  }
  return extractToolAppArtifactPayload(artifactData, fallbackToolName) ? 'tool_app' : undefined
}

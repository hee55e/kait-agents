export type ConnectorSkillRelationship = 'recommended' | 'companion' | 'provider_pack'

export interface ConnectorSkillAssociation {
  skill: string
  relationship: ConnectorSkillRelationship
  description?: string
  requiresConnection?: boolean
  documentationUrl?: string
}

export interface ConnectorSkillPackReference {
  label: string
  description: string
  installCommand?: string
}

export interface ConnectorSkillSurface {
  contractVersion: 1
  summary?: string
  associations: ConnectorSkillAssociation[]
  packs: ConnectorSkillPackReference[]
  executionOwnerNote?: string
}

export interface ConnectorSkillSurfaceParseResult {
  state: 'absent' | 'valid' | 'invalid'
  surface: ConnectorSkillSurface | null
}

const RELATIONSHIPS = new Set<ConnectorSkillRelationship>([
  'recommended',
  'companion',
  'provider_pack',
])
const SKILL_NAME_PATTERN = /^[a-z0-9][a-z0-9_-]{0,99}$/

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function readText(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value.trim() : undefined
}

function readSkillPackReferences(metadata: Record<string, unknown>): ConnectorSkillPackReference[] {
  const rawSurfaces = Array.isArray(metadata.integration_surfaces) ? metadata.integration_surfaces : []
  return rawSurfaces.flatMap((entry) => {
    if (!isRecord(entry) || readText(entry.surface)?.toLowerCase() !== 'skills') return []
    return [{
      label: readText(entry.label) || 'External Skill pack',
      description: readText(entry.role) || 'Prompt and workflow package associated with this connector.',
      installCommand: readText(entry.install_command),
    }]
  })
}

export function readConnectorSkillSurface(metadata: unknown): ConnectorSkillSurfaceParseResult {
  if (!isRecord(metadata)) return { state: 'absent', surface: null }

  const packs = readSkillPackReferences(metadata)
  if (metadata.skill_surface == null) {
    return packs.length > 0
      ? {
          state: 'valid',
          surface: { contractVersion: 1, associations: [], packs },
        }
      : { state: 'absent', surface: null }
  }

  const rawSurface = metadata.skill_surface
  if (!isRecord(rawSurface) || rawSurface.contract_version !== 1 || !Array.isArray(rawSurface.associations)) {
    return { state: 'invalid', surface: null }
  }

  const associations: ConnectorSkillAssociation[] = []
  const seen = new Set<string>()
  for (const rawAssociation of rawSurface.associations) {
    if (!isRecord(rawAssociation)) return { state: 'invalid', surface: null }
    const skill = readText(rawAssociation.skill)
    const relationship = readText(rawAssociation.relationship)
    if (
      !skill ||
      !SKILL_NAME_PATTERN.test(skill) ||
      seen.has(skill) ||
      !relationship ||
      !RELATIONSHIPS.has(relationship as ConnectorSkillRelationship)
    ) {
      return { state: 'invalid', surface: null }
    }

    seen.add(skill)
    associations.push({
      skill,
      relationship: relationship as ConnectorSkillRelationship,
      description: readText(rawAssociation.description),
      requiresConnection: rawAssociation.requires_connection === true,
      documentationUrl: readText(rawAssociation.documentation_url),
    })
  }

  return {
    state: 'valid',
    surface: {
      contractVersion: 1,
      summary: readText(rawSurface.summary),
      associations,
      packs,
      executionOwnerNote: readText(rawSurface.execution_owner_note),
    },
  }
}

export function hasConnectorSkillLane(metadata: unknown): boolean {
  return readConnectorSkillSurface(metadata).state !== 'absent'
}

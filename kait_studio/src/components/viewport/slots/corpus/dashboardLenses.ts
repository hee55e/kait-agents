export interface CorpusDashboardCorpus {
  id: string
  name: string
  description?: string
  updated_at?: string
  category?: string
}

export interface CorpusDashboardLinkedProcessor {
  id: string
  name: string
  description?: string
  processorType?: string
  corpusStatus: 'active' | 'disabled'
  filterTypes: Array<'corpus' | 'user_corpus'>
}

export interface CorpusDashboardLens {
  id: string
  kind: 'self' | 'ai'
  name: string
  subtitle?: string
  profileImageUrl?: string | null
  linkedCount: number
  linkedKind: 'corpus' | 'processor'
  isCurrentAI: boolean
}

export interface CorpusDashboardInventory {
  lenses: CorpusDashboardLens[]
  linkedProcessorsByLensId: Record<string, CorpusDashboardLinkedProcessor[]>
}

interface BuildCorpusDashboardInventoryOptions {
  corpora: CorpusDashboardCorpus[]
  processors: unknown[]
  filters: unknown[]
  aiInstances: unknown[]
  authUser: unknown
  currentAIId?: string | null
}

const SELF_LENS_ID = 'self'
const FRONTEND_DEFAULT_FILTER_ORDER = ['ai_profile', 'user_profile', 'processor_unit', 'role', 'user_prompt', 'pipeline_history', 'corpus', 'chat_history']

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as Record<string, unknown>
}

function readUserDisplayName(user: unknown): string {
  const record = asRecord(user)
  if (!record) return 'You'
  return (
    normalizeText(record.full_name)
    || normalizeText(record.username)
    || normalizeText(record.email)
    || 'You'
  )
}

function readUserProfileImageUrl(user: unknown): string | null {
  const record = asRecord(user)
  if (!record) return null
  return normalizeText(record.profile_image_url) || null
}

function readAiId(ai: unknown): string {
  const record = asRecord(ai)
  if (!record) return ''
  return normalizeText(record.ai_instance_id) || normalizeText(record.id)
}

function readAiName(ai: unknown): string {
  const record = asRecord(ai)
  if (!record) return 'Untitled AI'
  return normalizeText(record.name) || 'Untitled AI'
}

function readAiSubtitle(ai: unknown): string | undefined {
  const record = asRecord(ai)
  if (!record) return undefined
  const category = normalizeText(record.category) || normalizeText(record.intelligence_category)
  return category || undefined
}

function readAiProfileImageUrl(ai: unknown): string | null {
  const record = asRecord(ai)
  if (!record) return null
  return normalizeText(record.profile_image_url) || null
}

function readAiPipeline(ai: unknown): unknown {
  const record = asRecord(ai)
  if (!record) return null
  return record.cognitive_pipeline ?? record.cognitivePipeline ?? null
}

function readProcessorId(processor: unknown): string {
  const record = asRecord(processor)
  if (!record) return ''
  return normalizeText(record.processor_id) || normalizeText(record.processorId) || normalizeText(record.id)
}

function readProcessorName(processor: unknown): string {
  const record = asRecord(processor)
  if (!record) return 'Untitled Processor'
  return normalizeText(record.name) || 'Untitled Processor'
}

function readProcessorDescription(processor: unknown): string | undefined {
  const record = asRecord(processor)
  if (!record) return undefined
  return normalizeText(record.description) || undefined
}

function readProcessorType(processor: unknown): string | undefined {
  const record = asRecord(processor)
  if (!record) return undefined
  return normalizeText(record.processor_type) || normalizeText(record.processorType) || undefined
}

function readFilterReferenceTokens(value: unknown): string[] {
  const direct = normalizeText(value)
  if (direct) return [direct]

  const record = asRecord(value)
  if (!record) return []

  const tokens = [
    record.filter_id,
    record.filterId,
    record.id,
    record.filter_type,
    record.filterType,
    record.type,
    record.name,
    record.key,
    record.slug,
  ].map(normalizeText).filter(Boolean)

  const nestedConfig = asRecord(record.config)
  if (nestedConfig) {
    tokens.push(...[
      nestedConfig.filter_id,
      nestedConfig.filterId,
      nestedConfig.filter_type,
      nestedConfig.filterType,
      nestedConfig.source_filter,
      nestedConfig.name,
    ].map(normalizeText).filter(Boolean))
  }

  return Array.from(new Set(tokens))
}

function usesDefaultContextFilterOrder(processor: unknown): boolean {
  const processorType = (readProcessorType(processor) || '').trim().toLowerCase()
  return processorType === '' || processorType === 'llm'
}

function readDefaultFilterOrderIds(processor: unknown): string[] {
  return usesDefaultContextFilterOrder(processor) ? FRONTEND_DEFAULT_FILTER_ORDER : []
}

function readProcessorPipelineFilterIds(processor: unknown): string[] {
  const record = asRecord(processor)
  if (!record) return []

  if (Array.isArray(record.perception_pipeline)) {
    return record.perception_pipeline.length === 0
      ? readDefaultFilterOrderIds(processor)
      : Array.from(new Set(record.perception_pipeline.flatMap(readFilterReferenceTokens)))
  }

  if (Array.isArray(record.perceptionPipeline)) {
    return record.perceptionPipeline.length === 0
      ? readDefaultFilterOrderIds(processor)
      : Array.from(new Set(record.perceptionPipeline.flatMap(readFilterReferenceTokens)))
  }

  return readDefaultFilterOrderIds(processor)
}

function normalizeFilterReference(value: string): string {
  return value.trim().toLowerCase().replace(/[\s-]+/g, '_')
}

function inferCorpusFilterTypeFromReference(value: string): 'corpus' | 'user_corpus' | null {
  const normalized = normalizeFilterReference(value)
  if (!normalized) return null
  if (normalized.includes('user_corpus')) return 'user_corpus'
  if (normalized === 'corpus' || normalized.includes('corpus_filter')) return 'corpus'
  return null
}

function readProcessorConfig(processor: unknown): Record<string, unknown> {
  const record = asRecord(processor)
  const config = record ? asRecord(record.config) : null
  return config || {}
}

function readNodeProcessorId(node: unknown): string {
  const record = asRecord(node)
  if (!record) return ''
  const direct = normalizeText(record.processor_id) || normalizeText(record.processorId)
  if (direct) return direct
  const data = asRecord(record.data)
  const dataDirect = normalizeText(data?.processor_id) || normalizeText(data?.processorId)
  if (dataDirect) return dataDirect

  const nestedCandidates = [
    record.processor,
    record.processorUnit,
    record.processor_unit,
    data?.processor,
    data?.processorUnit,
    data?.processor_unit,
  ]
  for (const candidate of nestedCandidates) {
    const nestedId = readProcessorId(candidate)
    if (nestedId) return nestedId
  }
  return ''
}

function readAiProcessors(ai: unknown): unknown[] {
  const record = asRecord(ai)
  if (!record || !Array.isArray(record.processors)) return []
  return record.processors
}

function extractProcessorIdsFromAI(ai: unknown): string[] {
  const deduped = new Set<string>()
  const appendProcessorId = (value: unknown) => {
    const processorId = normalizeText(value)
    if (processorId) deduped.add(processorId)
  }

  const pipelineValue = readAiPipeline(ai)
  if (Array.isArray(pipelineValue)) {
    for (const item of pipelineValue) {
      const processorId = normalizeText(item)
      if (processorId) {
        deduped.add(processorId)
        continue
      }
      appendProcessorId(readNodeProcessorId(item))
    }
  } else {
    const pipeline = asRecord(pipelineValue)
    const rawNodes = pipeline?.nodes
    const rawNodeRecord = asRecord(rawNodes)
    const nodes = Array.isArray(rawNodes)
      ? rawNodes
      : (rawNodeRecord ? Object.values(rawNodeRecord) : [])

    for (const node of nodes) {
      appendProcessorId(readNodeProcessorId(node))
    }
  }

  for (const processor of readAiProcessors(ai)) {
    appendProcessorId(readProcessorId(processor))
  }

  return Array.from(deduped)
}

function classifyFilterRecord(record: Record<string, unknown>): 'corpus' | 'user_corpus' | null {
  const tokens = [
    record.filter_type,
    record.filterType,
    record.name,
    record.description,
    record.key,
    record.slug,
  ].map(normalizeText).filter(Boolean)

  const config = asRecord(record.config)
  if (config) {
    tokens.push(...[config.filter_type, config.filterType, config.source_filter, config.name].map(normalizeText).filter(Boolean))
  }

  for (const token of tokens) {
    const inferred = inferCorpusFilterTypeFromReference(token)
    if (inferred) return inferred
  }
  return null
}

function buildFilterTypeById(filters: unknown[]): Map<string, string> {
  const next = new Map<string, string>()
  for (const filter of filters) {
    const record = asRecord(filter)
    if (!record) continue
    const filterType = classifyFilterRecord(record) || normalizeText(record.filter_type)
    if (!filterType) continue
    for (const token of readFilterReferenceTokens(record)) {
      next.set(token, filterType)
    }
  }
  return next
}

function isEnabledConfig(configValue: unknown): boolean {
  const config = asRecord(configValue)
  if (!config) return true
  if (typeof config.enabled === 'boolean') return config.enabled
  return true
}

function classifyCorpusFilters(
  processor: unknown,
  filterTypeById: Map<string, string>
): { filterTypes: Array<'corpus' | 'user_corpus'>; corpusStatus: 'active' | 'disabled' } | null {
  const filterTypes = new Set<'corpus' | 'user_corpus'>()
  const processorConfig = readProcessorConfig(processor)

  for (const filterId of readProcessorPipelineFilterIds(processor)) {
    const filterType = filterTypeById.get(filterId) || inferCorpusFilterTypeFromReference(filterId)
    if (filterType === 'corpus' || filterType === 'user_corpus') {
      filterTypes.add(filterType)
    }
  }

  if (processorConfig.corpus_filter != null) filterTypes.add('corpus')
  if (processorConfig.user_corpus_filter != null) filterTypes.add('user_corpus')
  if (filterTypes.size === 0) return null

  const enabledStates: boolean[] = []
  if (filterTypes.has('corpus')) enabledStates.push(isEnabledConfig(processorConfig.corpus_filter))
  if (filterTypes.has('user_corpus')) enabledStates.push(isEnabledConfig(processorConfig.user_corpus_filter))
  const isActive = enabledStates.some((state) => state !== false)

  return {
    filterTypes: Array.from(filterTypes),
    corpusStatus: isActive ? 'active' : 'disabled',
  }
}

function dedupeAiInstances(aiInstances: unknown[], currentAIId?: string | null): unknown[] {
  const deduped = new Map<string, unknown>()
  const currentId = normalizeText(currentAIId)
  const ordered = [...aiInstances]

  ordered.sort((left, right) => {
    const leftId = readAiId(left)
    const rightId = readAiId(right)
    if (leftId === currentId && rightId !== currentId) return -1
    if (rightId === currentId && leftId !== currentId) return 1
    return readAiName(left).localeCompare(readAiName(right), undefined, { sensitivity: 'base' })
  })

  for (const ai of ordered) {
    const aiId = readAiId(ai)
    if (!aiId || deduped.has(aiId)) continue
    deduped.set(aiId, ai)
  }
  return Array.from(deduped.values())
}

function sortLinkedProcessors(items: CorpusDashboardLinkedProcessor[]): CorpusDashboardLinkedProcessor[] {
  return [...items].sort((left, right) => {
    if (left.corpusStatus !== right.corpusStatus) return left.corpusStatus === 'active' ? -1 : 1
    return left.name.localeCompare(right.name, undefined, { sensitivity: 'base' })
  })
}

function cloneLinkedProcessorsByLensId(
  value: Record<string, CorpusDashboardLinkedProcessor[]>
): Record<string, CorpusDashboardLinkedProcessor[]> {
  const next: Record<string, CorpusDashboardLinkedProcessor[]> = {}
  for (const [lensId, processors] of Object.entries(value || {})) {
    next[lensId] = Array.isArray(processors) ? [...processors] : []
  }
  return next
}

function resolveLinkedCount(
  lens: CorpusDashboardLens,
  linkedProcessorsByLensId: Record<string, CorpusDashboardLinkedProcessor[]>
): number {
  if (lens.linkedKind === 'processor') {
    return linkedProcessorsByLensId[lens.id]?.length ?? lens.linkedCount
  }
  return lens.linkedCount
}

function orderMergedLenses(lenses: CorpusDashboardLens[], currentAIId?: string | null): CorpusDashboardLens[] {
  const currentId = normalizeText(currentAIId)
  const originalIndexById = new Map(lenses.map((lens, index) => [lens.id, index]))

  return [...lenses].sort((left, right) => {
    if (left.kind === 'self' && right.kind !== 'self') return -1
    if (right.kind === 'self' && left.kind !== 'self') return 1

    if (currentId) {
      const leftIsCurrent = left.kind === 'ai' && left.id === currentId
      const rightIsCurrent = right.kind === 'ai' && right.id === currentId
      if (leftIsCurrent !== rightIsCurrent) return leftIsCurrent ? -1 : 1
    }

    return (originalIndexById.get(left.id) ?? 0) - (originalIndexById.get(right.id) ?? 0)
  })
}

export function mergeCorpusDashboardInventories({
  backendInventory,
  frontendInventory,
  currentAIId,
}: {
  backendInventory: CorpusDashboardInventory | null | undefined
  frontendInventory: CorpusDashboardInventory
  currentAIId?: string | null
}): CorpusDashboardInventory {
  if (!backendInventory) return frontendInventory

  const currentId = normalizeText(currentAIId)
  const linkedProcessorsByLensId = cloneLinkedProcessorsByLensId(backendInventory.linkedProcessorsByLensId)
  const lenses = backendInventory.lenses.map((lens) => ({ ...lens }))
  const lensIndexById = new Map(lenses.map((lens, index) => [lens.id, index]))

  for (const frontendLens of frontendInventory.lenses) {
    const existingIndex = lensIndexById.get(frontendLens.id)
    const frontendLinkedProcessors = frontendInventory.linkedProcessorsByLensId[frontendLens.id] || []
    const existingLinkedProcessors = linkedProcessorsByLensId[frontendLens.id] || []
    const shouldUseFrontendLinkedProcessors = (
      frontendLinkedProcessors.length > 0
      && (
        existingLinkedProcessors.length === 0
        || frontendLinkedProcessors.length > existingLinkedProcessors.length
      )
    )

    if (shouldUseFrontendLinkedProcessors) {
      linkedProcessorsByLensId[frontendLens.id] = [...frontendLinkedProcessors]
    } else if (!linkedProcessorsByLensId[frontendLens.id]) {
      linkedProcessorsByLensId[frontendLens.id] = [...existingLinkedProcessors]
    }

    if (existingIndex == null) {
      const linkedCount = resolveLinkedCount(frontendLens, linkedProcessorsByLensId)
      lensIndexById.set(frontendLens.id, lenses.length)
      lenses.push({
        ...frontendLens,
        linkedCount,
        isCurrentAI: currentId ? frontendLens.kind === 'ai' && frontendLens.id === currentId : frontendLens.isCurrentAI,
      })
      continue
    }

    const existingLens = lenses[existingIndex]
    if (!existingLens) continue

    const prefersLiveIdentity = frontendLens.kind === 'self' || (currentId && frontendLens.id === currentId)
    const mergedLens: CorpusDashboardLens = {
      ...existingLens,
      ...(prefersLiveIdentity ? {
        name: frontendLens.name || existingLens.name,
        subtitle: frontendLens.subtitle ?? existingLens.subtitle,
        profileImageUrl: frontendLens.profileImageUrl ?? existingLens.profileImageUrl,
        kind: frontendLens.kind,
        linkedKind: frontendLens.linkedKind,
      } : {}),
      isCurrentAI: currentId
        ? existingLens.kind === 'ai' && existingLens.id === currentId
        : existingLens.isCurrentAI || frontendLens.isCurrentAI,
    }

    mergedLens.linkedCount = resolveLinkedCount(mergedLens, linkedProcessorsByLensId)
    lenses[existingIndex] = mergedLens
  }

  if (currentId) {
    for (let index = 0; index < lenses.length; index += 1) {
      const lens = lenses[index]
      if (!lens) continue
      lenses[index] = {
        ...lens,
        isCurrentAI: lens.kind === 'ai' && lens.id === currentId,
      }
    }
  }

  return {
    lenses: orderMergedLenses(lenses, currentId),
    linkedProcessorsByLensId,
  }
}

export function buildCorpusDashboardInventory({
  corpora,
  processors,
  filters,
  aiInstances,
  authUser,
  currentAIId,
}: BuildCorpusDashboardInventoryOptions): CorpusDashboardInventory {
  const normalizedCorpora = Array.isArray(corpora) ? corpora : []
  const normalizedAiInstances = Array.isArray(aiInstances) ? aiInstances : []
  const mergedProcessors = new Map<string, unknown>()

  for (const processor of Array.isArray(processors) ? processors : []) {
    const processorId = readProcessorId(processor)
    if (!processorId || mergedProcessors.has(processorId)) continue
    mergedProcessors.set(processorId, processor)
  }

  for (const ai of normalizedAiInstances) {
    for (const processor of readAiProcessors(ai)) {
      const processorId = readProcessorId(processor)
      if (!processorId || mergedProcessors.has(processorId)) continue
      mergedProcessors.set(processorId, processor)
    }
  }

  const processorList = Array.from(mergedProcessors.values())
  const filterTypeById = buildFilterTypeById(Array.isArray(filters) ? filters : [])

  const corpusEnabledProcessorById = new Map<string, CorpusDashboardLinkedProcessor>()
  for (const processor of processorList) {
    const processorId = readProcessorId(processor)
    if (!processorId) continue
    const corpusFilters = classifyCorpusFilters(processor, filterTypeById)
    if (!corpusFilters) continue

    corpusEnabledProcessorById.set(processorId, {
      id: processorId,
      name: readProcessorName(processor),
      description: readProcessorDescription(processor),
      processorType: readProcessorType(processor),
      corpusStatus: corpusFilters.corpusStatus,
      filterTypes: corpusFilters.filterTypes,
    })
  }

  const linkedProcessorsByLensId: Record<string, CorpusDashboardLinkedProcessor[]> = {}
  const selfLens: CorpusDashboardLens = {
    id: SELF_LENS_ID,
    kind: 'self',
    name: readUserDisplayName(authUser),
    subtitle: 'Self workspace',
    profileImageUrl: readUserProfileImageUrl(authUser),
    linkedCount: normalizedCorpora.length,
    linkedKind: 'corpus',
    isCurrentAI: false,
  }

  const currentId = normalizeText(currentAIId)
  const aiLenses = dedupeAiInstances(normalizedAiInstances, currentId)
    .map((ai) => {
      const id = readAiId(ai)
      if (!id) return null

      const linkedProcessors = extractProcessorIdsFromAI(ai)
        .map((processorId) => corpusEnabledProcessorById.get(processorId) || null)
        .filter((processor): processor is CorpusDashboardLinkedProcessor => Boolean(processor))

      linkedProcessorsByLensId[id] = sortLinkedProcessors(linkedProcessors)

      const lens: CorpusDashboardLens = {
        id,
        kind: 'ai',
        name: readAiName(ai),
        subtitle: readAiSubtitle(ai),
        profileImageUrl: readAiProfileImageUrl(ai),
        linkedCount: linkedProcessors.length,
        linkedKind: 'processor',
        isCurrentAI: id === currentId,
      }
      return lens
    })
    .filter((lens): lens is CorpusDashboardLens => Boolean(lens))
    .sort((left, right) => {
      if (left.isCurrentAI !== right.isCurrentAI) return left.isCurrentAI ? -1 : 1
      if (left.linkedCount !== right.linkedCount) return right.linkedCount - left.linkedCount
      return left.name.localeCompare(right.name, undefined, { sensitivity: 'base' })
    })

  return {
    lenses: [selfLens, ...aiLenses],
    linkedProcessorsByLensId,
  }
}

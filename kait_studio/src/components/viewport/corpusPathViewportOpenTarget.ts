type AnyRecord = Record<string, unknown>

export interface ResolveCorpusPathViewportOpenTargetParams {
  path: string
  storeState?: unknown
}

export interface CorpusPathViewportOpenTarget {
  slotType: 'corpus'
  initialState: Record<string, unknown>
  title: string
}

const CORPUS_PATH_PATTERN = /^\/(knowledge|memory)(?:\/|$)/i

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function asRecord(value: unknown): AnyRecord | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as AnyRecord
}

export function normalizeCorpusVfsPath(value: unknown): string | null {
  const raw = normalizeText(value).replace(/\\/g, '/')
  if (!raw) return null
  const withRoot = raw.startsWith('/') ? raw : `/${raw}`
  const compacted = withRoot.replace(/\/+/g, '/').replace(/\/$/, '')
  if (!CORPUS_PATH_PATTERN.test(compacted)) return null
  return compacted || null
}

export function isCorpusVfsPath(value: unknown): boolean {
  return Boolean(normalizeCorpusVfsPath(value))
}

function readProcessorId(processor: unknown): string {
  const record = asRecord(processor)
  if (!record) return ''
  return normalizeText(record.processor_id) || normalizeText(record.processorId) || normalizeText(record.id)
}

function readProcessorName(processor: unknown): string {
  const record = asRecord(processor)
  if (!record) return ''
  return normalizeText(record.name) || normalizeText(record.title)
}

function readNestedProcessorId(value: unknown): string {
  const record = asRecord(value)
  if (!record) return ''

  const data = asRecord(record.data)
  const dataDirect = readProcessorId(data)
  if (dataDirect) return dataDirect

  const direct = normalizeText(record.processor_id) || normalizeText(record.processorId)
  if (direct) return direct

  const nestedCandidates = [
    record.processor,
    record.processorUnit,
    record.processor_unit,
    data?.processor,
    data?.processorUnit,
    data?.processor_unit,
  ]

  for (const candidate of nestedCandidates) {
    const nested = readProcessorId(candidate)
    if (nested) return nested
  }

  return ''
}

function appendUnique(target: string[], value: string): void {
  const normalized = normalizeText(value)
  if (!normalized || target.includes(normalized)) return
  target.push(normalized)
}

function readProcessorIdsFromPipeline(value: unknown): string[] {
  const ids: string[] = []
  const pipeline = asRecord(value)
  if (!pipeline) return ids

  const rawNodes = pipeline.nodes
  const nodesRecord = asRecord(rawNodes)
  const nodes = Array.isArray(rawNodes)
    ? rawNodes
    : (nodesRecord ? Object.values(nodesRecord) : [])

  for (const node of nodes) {
    appendUnique(ids, readNestedProcessorId(node))
  }

  return ids
}

function readProcessorIdsFromAI(ai: unknown): string[] {
  const ids: string[] = []
  const record = asRecord(ai)
  if (!record) return ids

  const corpusRecord = asRecord(record.corpus)
  appendUnique(ids, normalizeText(record.corpus_processor_id))
  appendUnique(ids, normalizeText(record.corpusProcessorId))
  appendUnique(ids, readProcessorId(corpusRecord))

  for (const key of ['processors', 'processor_units', 'processorUnits']) {
    const items = record[key]
    if (!Array.isArray(items)) continue
    for (const item of items) {
      appendUnique(ids, readNestedProcessorId(item))
    }
  }

  for (const key of ['cognitive_pipeline', 'cognitivePipeline', 'pipeline', 'graph']) {
    for (const id of readProcessorIdsFromPipeline(record[key])) {
      appendUnique(ids, id)
    }
  }

  return ids
}

function normalizeFilterReference(value: string): string {
  return value.trim().toLowerCase().replace(/[\s-]+/g, '_')
}

function readReferenceTokens(value: unknown): string[] {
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

  const config = asRecord(record.config)
  if (config) {
    tokens.push(...[
      config.filter_id,
      config.filterId,
      config.filter_type,
      config.filterType,
      config.source_filter,
      config.name,
    ].map(normalizeText).filter(Boolean))
  }

  return Array.from(new Set(tokens))
}

function isCorpusReference(value: string): boolean {
  const normalized = normalizeFilterReference(value)
  if (!normalized) return false
  return normalized === 'corpus'
    || normalized === 'user_corpus'
    || normalized.includes('corpus_filter')
    || normalized.includes('user_corpus')
}

function processorUsesCorpus(processor: unknown, filterTypeById: Map<string, string>): boolean {
  const record = asRecord(processor)
  if (!record) return false

  const config = asRecord(record.config)
  if (config?.corpus_filter != null || config?.user_corpus_filter != null) return true

  const pipelineCandidates = [
    record.perception_pipeline,
    record.perceptionPipeline,
    record.context_pipeline,
    record.contextPipeline,
  ]

  for (const candidate of pipelineCandidates) {
    if (!Array.isArray(candidate)) continue
    for (const item of candidate) {
      for (const token of readReferenceTokens(item)) {
        if (isCorpusReference(token) || isCorpusReference(filterTypeById.get(token) || '')) {
          return true
        }
      }
    }
  }

  const processorType = normalizeText(record.processor_type || record.processorType).toLowerCase()
  return processorType === '' || processorType === 'llm'
}

function buildFilterTypeById(filters: unknown[]): Map<string, string> {
  const map = new Map<string, string>()
  for (const filter of filters) {
    const record = asRecord(filter)
    if (!record) continue
    const type = normalizeText(record.filter_type) || normalizeText(record.filterType) || normalizeText(record.type)
    if (!type) continue
    for (const token of readReferenceTokens(record)) {
      map.set(token, type)
    }
  }
  return map
}

function resolveCorpusProcessor(storeState: unknown): { id?: string; name?: string } {
  const store = asRecord(storeState)
  if (!store) return {}

  const processors = Array.isArray(store.processors) ? store.processors : []
  const processorById = new Map<string, unknown>()
  for (const processor of processors) {
    const processorId = readProcessorId(processor)
    if (processorId) processorById.set(processorId, processor)
  }
  const filterTypeById = buildFilterTypeById(Array.isArray(store.filters) ? store.filters : [])

  const currentLinkedIds = readProcessorIdsFromAI(store.currentAI)
  for (const processorId of currentLinkedIds) {
    const processor = processorById.get(processorId)
    if (processor && !processorUsesCorpus(processor, filterTypeById)) continue
    return {
      id: processorId,
      name: readProcessorName(processor),
    }
  }

  const corpusProcessors = processors.filter((processor) => processorUsesCorpus(processor, filterTypeById))
  if (corpusProcessors.length === 1) {
    const processor = corpusProcessors[0]
    return {
      id: readProcessorId(processor),
      name: readProcessorName(processor),
    }
  }

  return {}
}

export function resolveCorpusPathViewportOpenTarget({
  path,
  storeState,
}: ResolveCorpusPathViewportOpenTargetParams): CorpusPathViewportOpenTarget | null {
  const focusPath = normalizeCorpusVfsPath(path)
  if (!focusPath) return null

  const processor = resolveCorpusProcessor(storeState)
  const initialState: Record<string, unknown> = {
    view_mode: 'graph',
    focus_path: focusPath,
    corpus_path_reference: true,
  }

  if (processor.id) {
    initialState.processor_id = processor.id
  }
  if (processor.name) {
    initialState.processor_name = processor.name
    initialState.corpus_name = processor.name
  }

  return {
    slotType: 'corpus',
    initialState,
    title: 'Corpus',
  }
}

/**
 * Filter → ProcessorUnit.config key binding resolution.
 *
 * A filter's manifest may declare which processor config key its settings are
 * persisted under (`processor_config_key`, plus aliases for legacy keys).
 * Shared by ProcessorEditor and the standalone node quick-binding path so both
 * write filter configs to the same config keys.
 */

export interface FilterConfigBindingSource {
  filter_type?: string
  manifest?: {
    processor_config_key?: unknown
    processor_config_key_aliases?: unknown
    [key: string]: unknown
  } | null
}

export interface FilterConfigBinding {
  primaryKey: string
  aliases: string[]
}

function normalizeFilterConfigKey(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  return normalized.length > 0 ? normalized : null
}

export function resolveFilterConfigBinding(filter: FilterConfigBindingSource): FilterConfigBinding {
  const filterType = String(filter.filter_type || '').trim()
  const defaultKey = filterType ? `${filterType}_filter` : 'filter_config'
  const manifest = filter.manifest || {}

  const primaryKey = normalizeFilterConfigKey(manifest.processor_config_key) || defaultKey
  const aliases = new Set<string>()

  const rawAliasValues = Array.isArray(manifest.processor_config_key_aliases)
    ? manifest.processor_config_key_aliases
    : []
  rawAliasValues.forEach((item) => {
    const key = normalizeFilterConfigKey(item)
    if (key && key !== primaryKey) aliases.add(key)
  })

  if (filterType) {
    const fallbackCandidates = [filterType, `${filterType}_filter`, `${filterType}_config`]
    fallbackCandidates.forEach((candidate) => {
      if (candidate !== primaryKey) aliases.add(candidate)
    })
  }

  return { primaryKey, aliases: Array.from(aliases) }
}

export function buildFilterConfigBindingMap(
  groupedFilters: Record<string, FilterConfigBindingSource[]>
): Record<string, FilterConfigBinding> {
  const map: Record<string, FilterConfigBinding> = {}
  Object.values(groupedFilters).forEach((filters) => {
    filters.forEach((filter) => {
      const filterType = String(filter.filter_type || '').trim()
      if (!filterType) return
      map[filterType] = resolveFilterConfigBinding(filter)
    })
  })
  return map
}

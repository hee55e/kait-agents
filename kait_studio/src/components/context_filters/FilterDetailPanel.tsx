import { useCallback, useEffect, useMemo, useState } from 'react'
import { Settings, Tag, Info, Clock, User, CheckCircle2, Wrench, Link2, ChevronDown, ChevronRight, Lock, Layers, type LucideIcon } from 'lucide-react'
import clsx from 'clsx'
import useStore from '../../stores/useStore'
import { OUTPUT_TYPE_CONFIG, getFilterSelectionLockInfo } from '../../stores/filterBrowserStore'
import FilterConfigRenderer from './FilterConfigRenderer'
import { resolveFilterIcon } from './FilterGrid'
import { useTranslation } from '../../locales'
import { shallow } from 'zustand/shallow'

/** Config schema field */
interface ConfigSchemaField {
  type: string
  label?: string
  description?: string
  default?: unknown
  [key: string]: unknown
}

/** Filter manifest */
interface FilterManifest {
  description?: string
  tags?: string[]
  version?: string
  author?: string
  features?: string[]
  config?: Record<string, unknown>
  config_schema?: Record<string, ConfigSchemaField>
  output_format?: {
    description?: string
    example?: string
  }
  recommended_tool_categories?: string[]
  recommended_tools?: string[]
  recommended_tools_hint?: string
  filter_variant?: string
  [key: string]: unknown
}

/** Filter type */
interface ContextFilter {
  filter_id: string
  name: string
  filter_type: string
  output_type: string
  description?: string
  filter_variant?: 'base' | 'custom' | 'sandbox' | 'plugin' | 'unknown' | string
  filter_scope?: 'system' | 'user' | string
  manifest?: FilterManifest
  [key: string]: unknown
}

/** Component props */
interface FilterDetailPanelProps {
  filter: ContextFilter
  isSelectMode: boolean
  processorId?: string
}

/** Store state slice */
interface StoreState {
  pendingFilterSelection: string[]
  pendingFilterConfigs: Record<string, Record<string, unknown>>
  pendingFilterToolSelection: string[]
  toggleFilterSelection: (filterId: string) => void
  updateFilterConfig: (filterType: string, config: Record<string, unknown>) => void
  togglePendingFilterToolSelection: (toolName: string) => void
  allTools: Array<Record<string, unknown>>
  toolsLoading: boolean
  loadAllTools: (force?: boolean) => Promise<Array<Record<string, unknown>>>
}

interface RecommendedTool {
  name: string
  displayName: string
  description: string
  category: string
  categoryRoot: string
  source: string
  exists: boolean
}

const FILTER_VARIANT_LABEL: Record<string, string> = {
  base: 'BASE',
  custom: 'CUSTOM',
  sandbox: 'SANDBOX',
  plugin: 'PLUGIN',
  unknown: 'UNKNOWN',
}

function normalizeCategoryToken(value: unknown): string {
  if (typeof value !== 'string') return ''
  return value
    .trim()
    .replace(/\\/g, '/')
    .replace(/^\/+|\/+$/g, '')
    .toLowerCase()
}

function resolveToolCategory(rawTool: Record<string, unknown>): { categoryPath: string; categoryRoot: string } {
  const categoryRoot = normalizeCategoryToken(rawTool.category) || 'other'
  const subcategory = normalizeCategoryToken(rawTool.subcategory)
  return {
    categoryRoot,
    categoryPath: subcategory ? `${categoryRoot}/${subcategory}` : categoryRoot,
  }
}

function categoryMatches(categoryPath: string, categoryRoot: string, rules: Set<string>): boolean {
  if (rules.size === 0) return false

  for (const rawRule of rules) {
    const rule = normalizeCategoryToken(rawRule)
    if (!rule) continue

    if (rule.endsWith('/*')) {
      const prefix = rule.slice(0, -2)
      if (!prefix) continue
      if (categoryPath === prefix || categoryPath.startsWith(`${prefix}/`) || categoryRoot === prefix) {
        return true
      }
      continue
    }

    if (rule.includes('/')) {
      if (categoryPath === rule || categoryPath.startsWith(`${rule}/`)) {
        return true
      }
      continue
    }

    if (categoryRoot === rule) {
      return true
    }
  }

  return false
}

function resolveFilterVariant(filter: ContextFilter): string {
  const raw = String(filter.filter_variant || filter.manifest?.filter_variant || 'unknown').trim().toLowerCase()
  if (raw === 'base' || raw === 'custom' || raw === 'sandbox' || raw === 'plugin') {
    return raw
  }
  return 'unknown'
}

function resolveFilterScope(filter: ContextFilter): 'system' | 'user' {
  const raw = String(filter.filter_scope || '').trim().toLowerCase()
  return raw === 'user' ? 'user' : 'system'
}

/**
 * FilterDetailPanel - 필터 상세 Info 및 Settings 패널
 */
function FilterDetailPanel({ filter, isSelectMode, processorId }: FilterDetailPanelProps) {
  const { t } = useTranslation()
  const {
    pendingFilterSelection,
    pendingFilterConfigs,
    pendingFilterToolSelection,
    toggleFilterSelection,
    updateFilterConfig,
    togglePendingFilterToolSelection,
    allTools,
    toolsLoading,
    loadAllTools,
  } = useStore((state) => ({
    pendingFilterSelection: (state as any).pendingFilterSelection,
    pendingFilterConfigs: (state as any).pendingFilterConfigs,
    pendingFilterToolSelection: (state as any).pendingFilterToolSelection,
    toggleFilterSelection: (state as any).toggleFilterSelection,
    updateFilterConfig: (state as any).updateFilterConfig,
    togglePendingFilterToolSelection: (state as any).togglePendingFilterToolSelection,
    allTools: (state as any).allTools,
    toolsLoading: (state as any).toolsLoading,
    loadAllTools: (state as any).loadAllTools,
  }), shallow) as StoreState

  const pendingFilterSelectionSet = useMemo(() => new Set(pendingFilterSelection), [pendingFilterSelection])
  const pendingFilterToolSelectionSet = useMemo(
    () => new Set(pendingFilterToolSelection),
    [pendingFilterToolSelection]
  )

  const [toolLoadError, setToolLoadError] = useState<string | null>(null)
  const [isRecommendedToolsOpen, setIsRecommendedToolsOpen] = useState(false)

  const outputTypeConfig = OUTPUT_TYPE_CONFIG[filter.output_type] || OUTPUT_TYPE_CONFIG.other
  const manifest = filter.manifest || {}
  const variant = resolveFilterVariant(filter)
  const scope = resolveFilterScope(filter)
  const lockInfo = getFilterSelectionLockInfo(filter)
  const selectionLocked = lockInfo.locked
  const isSelected = pendingFilterSelectionSet.has(filter.filter_id)
  const currentConfig = pendingFilterConfigs[filter.filter_type] || manifest.config || {}
  const canToggleRecommendedTools = isSelectMode && isSelected && !selectionLocked

  const recommendedCategories = useMemo(
    () => Array.from(new Set(
      (manifest.recommended_tool_categories || [])
        .map((v) => normalizeCategoryToken(v))
        .filter(Boolean)
    )),
    [manifest.recommended_tool_categories]
  )
  const recommendedToolNames = useMemo(
    () => Array.from(new Set((manifest.recommended_tools || []).map((v) => String(v).trim()).filter(Boolean))),
    [manifest.recommended_tools]
  )
  const hasToolRecommendations = recommendedCategories.length > 0 || recommendedToolNames.length > 0
  const recommendationBadge = t('contextFiltersDetail.recommendedTools.badge', {
    names: recommendedToolNames.length,
    categories: recommendedCategories.length,
  })

  useEffect(() => {
    setIsRecommendedToolsOpen(false)
    setToolLoadError(null)
  }, [filter.filter_id])

  useEffect(() => {
    if (!hasToolRecommendations || !isRecommendedToolsOpen) return
    let mounted = true
    loadAllTools()
      .then(() => {
        if (mounted) setToolLoadError(null)
      })
      .catch((error: unknown) => {
        if (!mounted) return
        const message =
          error instanceof Error
            ? error.message
            : t('contextFiltersDetail.recommendedTools.loadFailed')
        setToolLoadError(message)
      })
    return () => {
      mounted = false
    }
  }, [hasToolRecommendations, isRecommendedToolsOpen, loadAllTools, t])

  const recommendedTools = useMemo((): RecommendedTool[] => {
    if (!hasToolRecommendations) return []

    const categorySet = new Set(recommendedCategories)
    const nameSet = new Set(recommendedToolNames)
    const map = new Map<string, RecommendedTool>()
    for (const rawTool of allTools || []) {
      const name = String(rawTool.name || '').trim()
      if (!name) continue

      const { categoryPath, categoryRoot } = resolveToolCategory(rawTool)
      const categoryMatch = categoryMatches(categoryPath, categoryRoot, categorySet)
      const nameMatch = nameSet.has(name)
      if (!categoryMatch && !nameMatch) continue

      map.set(name, {
        name,
        displayName: String(rawTool.displayName || rawTool.display_name || name),
        description: String(rawTool.description || ''),
        category: categoryPath,
        categoryRoot,
        source: String(rawTool.source || 'utcp'),
        exists: true,
      })
    }

    for (const name of recommendedToolNames) {
      if (map.has(name)) continue
      map.set(name, {
        name,
        displayName: name,
        description: t('contextFiltersDetail.recommendedTools.notFoundYet'),
        category: 'unknown',
        categoryRoot: 'unknown',
        source: 'unknown',
        exists: false,
      })
    }

    return Array.from(map.values()).sort((a, b) => {
      const aSelected = pendingFilterToolSelectionSet.has(a.name) ? 1 : 0
      const bSelected = pendingFilterToolSelectionSet.has(b.name) ? 1 : 0
      if (aSelected !== bSelected) return bSelected - aSelected
      return a.displayName.localeCompare(b.displayName)
    })
  }, [
    allTools,
    hasToolRecommendations,
    recommendedCategories,
    recommendedToolNames,
    t,
    pendingFilterToolSelectionSet,
  ])

  const handleConfigChange = useCallback((newConfig: Record<string, unknown>) => {
    updateFilterConfig(filter.filter_type, newConfig)
  }, [filter.filter_type, updateFilterConfig])

  const handleSelect = useCallback(() => {
    toggleFilterSelection(filter.filter_id)
  }, [filter.filter_id, toggleFilterSelection])

  const handleRecommendedToolToggle = useCallback((toolName: string) => {
    if (!canToggleRecommendedTools) return
    togglePendingFilterToolSelection(toolName)
  }, [canToggleRecommendedTools, togglePendingFilterToolSelection])

  const iconInfo = resolveFilterIcon(filter)
  const HeaderIcon = iconInfo.type === 'icon' ? (iconInfo.value as LucideIcon) : Layers

  return (
    <div
      data-fb-part={filter.output_type || 'other'}
      className="filter-browser-modal__detail flex max-h-[42vh] w-full shrink-0 flex-col overflow-hidden border-t border-ide-border/50 xl:max-h-none xl:w-[400px] xl:border-l xl:border-t-0"
    >
      {/* 헤더 */}
      <div className="border-b border-ide-border/50 p-4">
        <div className="flex items-start gap-3 mb-3">
          <div className="fb-tile w-10 h-10 rounded-[10px]">
            {iconInfo.type === 'image' ? (
              <img src={iconInfo.value as string} alt={filter.name} className="w-full h-full object-cover" />
            ) : (
              <HeaderIcon size={19} />
            )}
          </div>
          <div className="flex-1 min-w-0">
            <h3 className="text-sm font-bold text-ide-text leading-tight">{filter.name}</h3>
            <div className="mt-1 flex flex-wrap items-center gap-1.5">
              <span className="fb-chip fb-chip--hue max-w-[180px] truncate">
                {outputTypeConfig.label}
              </span>
              <span className="fb-chip fb-chip--neutral">
                {FILTER_VARIANT_LABEL[variant] || FILTER_VARIANT_LABEL.unknown}
              </span>
              <span className="fb-chip fb-chip--neutral">
                {scope.toUpperCase()}
              </span>
            </div>
          </div>
          {isSelectMode && (
            <button
              onClick={handleSelect}
              disabled={selectionLocked && !isSelected}
              title={selectionLocked && !isSelected ? lockInfo.reason : undefined}
              className={clsx(
                'fb-select-btn shrink-0',
                isSelected ? 'fb-select-btn--on' : 'fb-select-btn--idle',
                selectionLocked && !isSelected && 'opacity-55 cursor-not-allowed'
              )}
            >
              {selectionLocked && !isSelected
                ? t('contextFiltersDetail.selectButton.comingSoon')
                : (isSelected
                  ? t('contextFiltersDetail.selectButton.selected')
                  : t('contextFiltersDetail.selectButton.select'))}
            </button>
          )}
        </div>
      </div>

      {/* 스크롤 영역 */}
      <div className="flex-1 overflow-y-auto">
        {isSelectMode && selectionLocked && (
          <div className="border-b border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)] p-4">
            <div className="mb-1 flex items-center gap-2 text-[color:var(--status-warning-text)]">
              <Lock size={14} />
              <span className="text-xs font-semibold">{t('contextFiltersDetail.locked.title')}</span>
            </div>
            <p className="text-xs text-[color:var(--status-warning-text)]/90">
              {lockInfo.reason || t('contextFiltersDetail.locked.reasonFallback')}
            </p>
            {!isSelected && (
              <p className="mt-1 text-2xs text-[color:var(--status-warning-text)]/80">
                {t('contextFiltersDetail.locked.newSelectionDisabled')}
              </p>
            )}
          </div>
        )}

        {/* 기본 Info */}
        <div className="p-4 border-b border-ide-border/50">
          <div className="flex items-center gap-2 mb-2 text-ide-muted">
            <Info size={14} />
            <span className="fb-label">{t('contextFiltersDetail.info')}</span>
          </div>
          <p className="text-xs text-ide-text leading-relaxed">
            {filter.description || manifest.description || t('contextFiltersDetail.noDescription')}
          </p>
        </div>

        {/* 특징 */}
        {manifest.features && manifest.features.length > 0 && (
          <div className="p-4 border-b border-ide-border/50">
            <div className="flex items-center gap-2 mb-2 text-ide-muted">
              <CheckCircle2 size={14} />
              <span className="fb-label">{t('contextFiltersDetail.features')}</span>
            </div>
            <ul className="space-y-1.5">
              {manifest.features.map((feature, i) => (
                <li key={i} className="flex items-start gap-2 text-xs text-ide-text">
                  <span className={clsx('mt-1.5 w-1 h-1 rounded-full', outputTypeConfig.color.replace('text-', 'bg-'))} />
                  <span>{feature}</span>
                </li>
              ))}
            </ul>
          </div>
        )}

        {/* Tags */}
        {manifest.tags && manifest.tags.length > 0 && (
          <div className="p-4 border-b border-ide-border/50">
            <div className="flex items-center gap-2 mb-2 text-ide-muted">
              <Tag size={14} />
              <span className="fb-label">{t('contextFiltersDetail.tags')}</span>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {manifest.tags.map(tag => (
                <span key={tag} className="fb-chip fb-chip--neutral">
                  {tag}
                </span>
              ))}
            </div>
          </div>
        )}

        {/* Settings (Select 모드에서만) */}
        {isSelectMode && isSelected && !selectionLocked && manifest.config_schema && (
          <div className="p-4 border-b border-ide-border/50">
            <div className="flex items-center gap-2 mb-3 text-ide-muted">
              <Settings size={14} />
              <span className="fb-label">{t('contextFiltersDetail.settings')}</span>
            </div>
            <FilterConfigRenderer
              manifest={manifest}
              config={currentConfig}
              onChange={handleConfigChange}
              processorId={processorId}
            />
          </div>
        )}

        {/* 출력 형식 예시 */}
        {manifest.output_format && (
          <div className="p-4 border-b border-ide-border/50">
            <div className="flex items-center gap-2 mb-2 text-ide-muted">
              <Settings size={14} />
              <span className="fb-label">{t('contextFiltersDetail.outputFormat')}</span>
            </div>
            {manifest.output_format.description && (
              <p className="text-xs text-ide-muted mb-2">{manifest.output_format.description}</p>
            )}
            {manifest.output_format.example && (
              <pre className="p-2 bg-ide-bg rounded text-2xs text-ide-muted overflow-x-auto">
                {manifest.output_format.example}
              </pre>
            )}
          </div>
        )}

        {/* Recommended tools (하단) */}
        {hasToolRecommendations && (
          <div className="p-4 border-b border-ide-border/50">
            <button
              type="button"
              onClick={() => setIsRecommendedToolsOpen((prev) => !prev)}
              className="w-full flex items-center justify-between gap-2 text-left"
              title={isRecommendedToolsOpen
                ? t('contextFiltersDetail.recommendedTools.collapse')
                : t('contextFiltersDetail.recommendedTools.expand')}
            >
              <div className="flex items-center gap-2 text-ide-muted">
                <Wrench size={14} />
                <span className="fb-label">{t('contextFiltersDetail.recommendedTools.title')}</span>
                <span className="text-2xs px-1.5 py-0.5 rounded border border-ide-border/70 text-ide-muted">
                  {recommendationBadge}
                </span>
              </div>
              {isRecommendedToolsOpen ? (
                <ChevronDown size={14} className="text-ide-muted" />
              ) : (
                <ChevronRight size={14} className="text-ide-muted" />
              )}
            </button>

            {isRecommendedToolsOpen && (
              <div className="mt-3">
                {manifest.recommended_tools_hint && (
                  <p className="text-xs text-ide-muted mb-2">{manifest.recommended_tools_hint}</p>
                )}
                {recommendedCategories.length > 0 && (
                  <div className="flex flex-wrap gap-1.5 mb-3">
                    {recommendedCategories.map((category) => (
                      <span
                        key={category}
                        className="px-2 py-0.5 text-xs text-ide-muted rounded border border-ide-border/70 font-mono"
                      >
                        {category}
                      </span>
                    ))}
                  </div>
                )}

                {toolsLoading && (
                  <p className="text-xs text-ide-muted">{t('contextFiltersDetail.recommendedTools.loading')}</p>
                )}
                {!toolsLoading && toolLoadError && (
                  <p className="text-xs text-[color:var(--status-danger-text)]">{toolLoadError}</p>
                )}
                {!toolsLoading && !toolLoadError && recommendedTools.length === 0 && (
                  <p className="text-xs text-ide-muted">{t('contextFiltersDetail.recommendedTools.noMatch')}</p>
                )}

                {!toolsLoading && !toolLoadError && recommendedTools.length > 0 && (
                  <div className="space-y-2">
                          {recommendedTools.map((tool) => {
                        const isToolSelected = pendingFilterToolSelectionSet.has(tool.name)
                      return (
                        <div
                          key={tool.name}
                          className={clsx(
                            'rounded-md border p-2',
                            isToolSelected
                              ? 'border-ide-border/60 bg-ide-active'
                              : 'border-ide-border/70'
                          )}
                        >
                          <div className="flex items-start justify-between gap-2">
                            <div className="min-w-0">
                              <p className="text-xs text-ide-text truncate font-medium">{tool.displayName}</p>
                              <p className="text-2xs text-ide-muted font-mono truncate">{tool.name}</p>
                              <p className="text-2xs text-ide-muted mt-1 truncate">{tool.category} · {tool.source}</p>
                              {tool.description && (
                                <p className="text-2xs text-ide-muted mt-1 line-clamp-2">{tool.description}</p>
                              )}
                            </div>
                            {isSelectMode ? (
                              <button
                                type="button"
                                disabled={!canToggleRecommendedTools || !tool.exists}
                                onClick={() => {
                                  if (!tool.exists) return
                                  handleRecommendedToolToggle(tool.name)
                                }}
                                className={clsx(
                                  'px-2 py-1 text-2xs rounded border transition-colors shrink-0',
                                  isToolSelected
                                    ? 'border-ide-border/60 bg-ide-active text-ide-accent'
                                    : 'border-ide-border text-ide-muted hover:text-ide-text',
                                  (!canToggleRecommendedTools || !tool.exists) && 'opacity-50 cursor-not-allowed'
                                )}
                                title={
                                  !tool.exists
                                    ? t('contextFiltersDetail.recommendedTools.toggleDisabledNotFound')
                                    : (
                                      canToggleRecommendedTools
                                        ? t('contextFiltersDetail.recommendedTools.toggle')
                                        : t('contextFiltersDetail.recommendedTools.selectFilterFirst')
                                    )
                                }
                              >
                                {isToolSelected
                                  ? t('contextFiltersDetail.recommendedTools.status.active')
                                  : t('contextFiltersDetail.recommendedTools.status.inactive')}
                              </button>
                            ) : (
                              <span
                                className={clsx(
                                  'px-2 py-1 text-2xs rounded border shrink-0',
                                  isToolSelected
                                    ? 'border-ide-border/60 bg-ide-active text-ide-accent'
                                    : 'border-ide-border text-ide-muted'
                                )}
                              >
                                {isToolSelected
                                  ? t('contextFiltersDetail.recommendedTools.status.active')
                                  : t('contextFiltersDetail.recommendedTools.status.inactive')}
                              </span>
                            )}
                          </div>
                          {!tool.exists && (
                            <div className="mt-2 flex items-center gap-1 text-2xs text-[color:var(--status-warning-text)]">
                              <Link2 size={10} />
                              <span>{t('contextFiltersDetail.recommendedTools.notFoundCurrent')}</span>
                            </div>
                          )}
                        </div>
                      )
                    })}
                  </div>
                )}

                {isSelectMode && !isSelected && (
                  <p className="text-2xs text-ide-muted mt-2">
                    {t('contextFiltersDetail.recommendedTools.selectFilterHint')}
                  </p>
                )}
              </div>
            )}
          </div>
        )}

        {/* 메타 Info */}
        <div className="p-4">
          <div className="space-y-2 text-xs text-ide-muted">
            {manifest.author && (
              <div className="flex items-center gap-2">
                <User size={12} />
                <span>{manifest.author}</span>
              </div>
            )}
            {manifest.version && (
              <div className="flex items-center gap-2">
                <Clock size={12} />
                <span>v{manifest.version}</span>
              </div>
            )}
            <div className="flex items-center gap-2">
              <Info size={12} />
              <span className="font-mono text-2xs">{filter.filter_type}</span>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}

export default FilterDetailPanel

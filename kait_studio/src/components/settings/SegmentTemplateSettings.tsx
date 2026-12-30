import { memo, useMemo, useState, lazy, Suspense } from 'react'
import {
  AppWindow,
  Blocks,
  ChevronDown,
  ChevronRight,
  FileDiff,
  Layout,
  Loader2,
  Palette,
  RotateCcw,
  SlidersHorizontal,
  Sparkles,
} from 'lucide-react'
import clsx from 'clsx'
import useSegmentPreferences, {
  type SegmentTemplateSchema,
  type SegmentTypeDefinition,
  type TemplateOption,
} from '../../hooks/useSegmentPreferences'
import { useTranslation, type TranslationKey } from '../../locales'
import SegmentLivePreviewStrip from './SegmentLivePreviewStrip'

const ToolCallStyleEditor = lazy(() => import('./ToolCallStyleEditor'))

type TabType = 'guided' | 'logic' | 'surface'
type CategoryKey = 'cognitive' | 'tool' | 'ui' | 'media' | 'debug'

interface NormalizedTemplateOption {
  name: string
  label: string
  description?: string
}

interface SegmentTypeViewModel {
  typeName: string
  displayName: string
  description?: string
  category: CategoryKey
  templates: NormalizedTemplateOption[]
  defaultTemplate: string
}

const CATEGORY_TEXT_KEYS: Record<CategoryKey, { label: TranslationKey; hint: TranslationKey }> = {
  cognitive: {
    label: 'userSettings.segmentsPanel.categories.cognitive.label',
    hint: 'userSettings.segmentsPanel.categories.cognitive.hint',
  },
  tool: {
    label: 'userSettings.segmentsPanel.categories.tool.label',
    hint: 'userSettings.segmentsPanel.categories.tool.hint',
  },
  ui: {
    label: 'userSettings.segmentsPanel.categories.ui.label',
    hint: 'userSettings.segmentsPanel.categories.ui.hint',
  },
  media: {
    label: 'userSettings.segmentsPanel.categories.media.label',
    hint: 'userSettings.segmentsPanel.categories.media.hint',
  },
  debug: {
    label: 'userSettings.segmentsPanel.categories.debug.label',
    hint: 'userSettings.segmentsPanel.categories.debug.hint',
  },
}

function titleCase(value: string): string {
  return value
    .split(/[_\-\s]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ')
}

function normalizeTemplateOptions(templates: SegmentTypeDefinition['templates'] | unknown): NormalizedTemplateOption[] {
  if (!Array.isArray(templates)) return []

  return templates
    .map((template): NormalizedTemplateOption | null => {
      if (typeof template === 'string') {
        return {
          name: template,
          label: titleCase(template),
        }
      }

      if (!template || typeof template !== 'object') return null
      const record = template as TemplateOption
      if (!record.name) return null

      return {
        name: record.name,
        label: record.display_name || titleCase(record.name),
        description: record.description,
      }
    })
    .filter((value): value is NormalizedTemplateOption => value !== null)
}

function inferCategory(typeName: string, templates: NormalizedTemplateOption[], explicitCategory?: string): CategoryKey {
  const normalizedType = typeName.toLowerCase()
  const templateNames = templates.map((template) => template.name.toLowerCase())
  const explicit = explicitCategory?.toLowerCase()

  if (explicit && explicit in CATEGORY_TEXT_KEYS) return explicit as CategoryKey
  if (normalizedType.includes('thinking') || normalizedType.includes('cognitive') || normalizedType.includes('plan')) return 'cognitive'
  if (normalizedType.includes('error') || normalizedType.includes('debug') || normalizedType.includes('perception')) return 'debug'

  if (
    normalizedType.includes('image') ||
    normalizedType.includes('video') ||
    normalizedType.includes('audio') ||
    normalizedType.includes('artifact') ||
    normalizedType.includes('app') ||
    templateNames.some((name) => ['media', 'artifact', 'app', 'tool_app'].includes(name))
  ) {
    return 'media'
  }

  if (
    normalizedType.includes('tool') ||
    normalizedType.includes('hitl') ||
    templateNames.some((name) => ['default', 'diff', 'filesystem', 'terminal', 'corpus', 'delegate_task', 'fetch_delegation_result', 'fetch'].includes(name))
  ) {
    return 'tool'
  }

  return 'ui'
}

function normalizeSchema(schema: SegmentTemplateSchema | null): Record<CategoryKey, SegmentTypeViewModel[]> {
  const grouped: Record<CategoryKey, SegmentTypeViewModel[]> = {
    cognitive: [],
    tool: [],
    ui: [],
    media: [],
    debug: [],
  }

  if (!schema?.types) return grouped

  for (const [typeName, rawType] of Object.entries(schema.types)) {
    const typeRecord = rawType as SegmentTypeDefinition & { category?: string }
    const templates = normalizeTemplateOptions(typeRecord.templates)
    const category = inferCategory(typeName, templates, typeRecord.category)

    grouped[category].push({
      typeName,
      displayName: typeRecord.display_name || titleCase(typeName),
      description: typeRecord.description,
      category,
      templates,
      defaultTemplate: typeRecord.default_template,
    })
  }

  for (const key of Object.keys(grouped) as CategoryKey[]) {
    grouped[key].sort((a, b) => a.displayName.localeCompare(b.displayName))
  }

  return grouped
}

function SegmentTemplateSettings() {
  const { t } = useTranslation()
  const { preferences, schema, loading, error, updatePreference, resetPreference } = useSegmentPreferences()
  const [activeTab, setActiveTab] = useState<TabType>('guided')
  const [expandedCategory, setExpandedCategory] = useState<CategoryKey | null>('tool')
  const [updating, setUpdating] = useState<string | null>(null)

  const typesByCategory = useMemo(() => normalizeSchema(schema), [schema])
  const totalTypes = useMemo(() => Object.values(typesByCategory).reduce((sum, items) => sum + items.length, 0), [typesByCategory])
  const customizedCount = useMemo(() => Object.keys(preferences || {}).length, [preferences])

  const handleSelect = async (typeName: string, templateName: string) => {
    setUpdating(typeName)
    try {
      await updatePreference(typeName, templateName)
    } finally {
      setUpdating(null)
    }
  }

  const handleReset = async (typeName: string) => {
    setUpdating(typeName)
    try {
      await resetPreference(typeName)
    } finally {
      setUpdating(null)
    }
  }

  if (loading) {
    return (
      <div className="flex items-center justify-center py-8">
        <Loader2 className="w-5 h-5 animate-spin text-ide-muted" />
        <span className="ml-2 text-sm text-ide-muted">{t('userSettings.segmentsPanel.loading')}</span>
      </div>
    )
  }

  if (error) {
    return (
      <div className="p-4 rounded-xl border border-red-500/30 bg-red-500/10 text-sm text-red-300">
        {t('userSettings.segmentsPanel.errorPrefix')} {error}
      </div>
    )
  }

  if (totalTypes === 0) {
    return (
      <div className="p-4 rounded-xl border border-ide-border bg-ide-bg text-sm text-ide-muted">
        {t('userSettings.segmentsPanel.empty')}
      </div>
    )
  }

  const guideCards = [
    {
      title: t('userSettings.segmentsPanel.guided.defaultTitle'),
      description: t('userSettings.segmentsPanel.guided.defaultDesc'),
      badge: t('userSettings.segmentsPanel.guided.surfaceBadge'),
      actionLabel: t('userSettings.segmentsPanel.actions.openSurface'),
      onClick: () => setActiveTab('surface'),
      icon: Blocks,
    },
    {
      title: t('userSettings.segmentsPanel.guided.executionTitle'),
      description: t('userSettings.segmentsPanel.guided.executionDesc'),
      badge: t('userSettings.segmentsPanel.guided.surfaceBadge'),
      actionLabel: t('userSettings.segmentsPanel.actions.openSurface'),
      onClick: () => setActiveTab('surface'),
      icon: SlidersHorizontal,
    },
    {
      title: t('userSettings.segmentsPanel.guided.diffTitle'),
      description: t('userSettings.segmentsPanel.guided.diffDesc'),
      badge: t('userSettings.segmentsPanel.guided.logicBadge'),
      actionLabel: t('userSettings.segmentsPanel.actions.openLogic'),
      onClick: () => {
        setExpandedCategory('tool')
        setActiveTab('logic')
      },
      icon: FileDiff,
    },
    {
      title: t('userSettings.segmentsPanel.guided.appTitle'),
      description: t('userSettings.segmentsPanel.guided.appDesc'),
      badge: t('userSettings.segmentsPanel.guided.logicBadge'),
      actionLabel: t('userSettings.segmentsPanel.actions.openLogic'),
      onClick: () => {
        setExpandedCategory('media')
        setActiveTab('logic')
      },
      icon: AppWindow,
    },
  ]

  return (
    <div className="space-y-4">
      {/* The page opened with a badge pill, a marketing sentence as the title,
          two stat pills and a three-step explainer box with coloured icons.
          The reference settings pages start at the content, so the hero is gone
          and the tab row leads. */}
      <div className="space-y-4">
        <div className="grid gap-4 xl:grid-cols-[minmax(0,1.2fr)_360px]">
          <div className="space-y-4">
            <div className="flex gap-1 w-fit">
              {[
                { id: 'guided', label: t('userSettings.segmentsPanel.tabs.guided'), icon: Sparkles },
                { id: 'logic', label: t('userSettings.segmentsPanel.tabs.logic'), icon: Layout },
                { id: 'surface', label: t('userSettings.segmentsPanel.tabs.surface'), icon: Palette },
              ].map((tab) => {
                const Icon = tab.icon
                const isActive = activeTab === tab.id
                return (
                  <button
                    key={tab.id}
                    onClick={() => setActiveTab(tab.id as TabType)}
                    className={clsx(
                      'inline-flex items-center gap-2 rounded-md px-2.5 py-1.5 text-sm transition-colors',
                      isActive ? 'bg-[var(--surface-selected)] text-ide-text' : 'text-ide-muted hover:text-ide-text hover:bg-[var(--surface-quiet-hover)]'
                    )}
                  >
                    <Icon size={14} />
                    {tab.label}
                  </button>
                )
              })}
            </div>

            {activeTab === 'guided' && (
              <div className="space-y-2">
                <div className="text-sm font-medium text-ide-text">{t('userSettings.segmentsPanel.guided.title')}</div>
                <div className="text-xs text-ide-muted">{t('userSettings.segmentsPanel.guided.subtitle')}</div>
                <div className="grid gap-0 md:grid-cols-2 md:gap-x-6">
                  {guideCards.map((card) => {
                    const Icon = card.icon
                    return (
                      <div key={card.title} className="flex flex-col gap-2 border-b border-[var(--settings-hairline)] py-3 last:border-b-0">
                        <div className="flex items-center gap-2">
                          <Icon size={14} className="shrink-0 text-ide-muted" />
                          <span className="text-sm font-medium text-ide-text">{card.title}</span>
                          <span className="text-xs text-ide-muted">{card.badge}</span>
                        </div>
                        <div className="text-xs leading-5 text-ide-muted">{card.description}</div>
                        <button
                          onClick={card.onClick}
                          className="inline-flex items-center gap-1 self-start text-xs text-ide-muted transition-colors hover:text-ide-text"
                        >
                          {card.actionLabel}
                          <ChevronRight size={14} className="text-ide-muted" />
                        </button>
                      </div>
                    )
                  })}
                </div>
              </div>
            )}

            {activeTab === 'logic' && (
              <div className="space-y-4">
                <div className="space-y-1">
                  <div className="text-sm font-medium text-ide-text">{t('userSettings.segmentsPanel.logic.title')}</div>
                  <div className="text-xs text-ide-muted">{t('userSettings.segmentsPanel.logic.subtitle')}</div>
                </div>

                {(Object.entries(typesByCategory) as [CategoryKey, SegmentTypeViewModel[]][])
                  .filter(([, types]) => types.length > 0)
                  .map(([category, types]) => {
                    const keys = CATEGORY_TEXT_KEYS[category]
                    const isExpanded = expandedCategory === category

                    return (
                      <div key={category} className="border-b border-[var(--settings-hairline)] last:border-b-0">
                        <button
                          onClick={() => setExpandedCategory(isExpanded ? null : category)}
                          className="w-full flex items-center gap-2 px-1 py-3 hover:bg-[var(--surface-quiet-hover)] transition-colors"
                        >
                          {isExpanded ? <ChevronDown size={14} className="text-ide-muted" /> : <ChevronRight size={14} className="text-ide-muted" />}
                          <span className="text-sm font-medium text-ide-text">
                            {t(keys.label)}
                          </span>
                          <div className="min-w-0 text-left">
                            <div className="text-xs text-ide-muted">{t('userSettings.segmentsPanel.logic.typesCount', { count: types.length })}</div>
                            <div className="text-xs text-ide-muted truncate">{t(keys.hint)}</div>
                          </div>
                        </button>

                        {isExpanded && (
                          <div className="divide-y">
                            {types.map((type) => {
                              const currentTemplate = (preferences as Record<string, string>)[type.typeName] || type.defaultTemplate
                              const selectedTemplate = type.templates.find((template) => template.name === currentTemplate)
                              const hasCustom = Boolean((preferences as Record<string, string>)[type.typeName]) && currentTemplate !== type.defaultTemplate
                              const isUpdating = updating === type.typeName

                              return (
                                <div key={type.typeName} className="px-1 py-3 space-y-2">
                                  <div className="flex items-start justify-between gap-3">
                                    <div className="min-w-0">
                                      <div className="flex flex-wrap items-center gap-2">
                                        <div className="text-sm text-ide-text">{type.displayName}</div>
                                        <code className="text-xs text-ide-muted">{type.typeName}</code>
                                        {hasCustom && (
                                          <button
                                            onClick={() => handleReset(type.typeName)}
                                            disabled={isUpdating}
                                            className="inline-flex items-center gap-1 text-xs text-ide-muted hover:text-ide-text transition-colors"
                                            title={t('userSettings.segmentsPanel.actions.reset')}
                                          >
                                            <RotateCcw size={11} />
                                            {t('userSettings.segmentsPanel.actions.reset')}
                                          </button>
                                        )}
                                      </div>
                                      {type.description && <div className="mt-1 text-xs leading-5 text-ide-muted">{type.description}</div>}
                                    </div>
                                    {isUpdating && <Loader2 size={14} className="animate-spin text-ide-muted mt-0.5" />}
                                  </div>

                                  <div className="flex flex-wrap gap-1.5">
                                    {type.templates.map((template) => {
                                      const isSelected = currentTemplate === template.name
                                      const isDefault = template.name === type.defaultTemplate

                                      return (
                                        <button
                                          key={template.name}
                                          onClick={() => handleSelect(type.typeName, template.name)}
                                          disabled={isUpdating}
                                          title={template.description}
                                          className={clsx(
                                            'inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs transition-colors',
                                            isSelected
                                              ? 'bg-[var(--surface-selected)] text-ide-text'
                                              : 'text-ide-muted hover:text-ide-text hover:bg-[var(--surface-quiet-hover)]'
                                          )}
                                        >
                                          <span>{template.label}</span>
                                        </button>
                                      )
                                    })}
                                  </div>

                                  {selectedTemplate?.description && (
                                    <div className="text-xs text-ide-muted">
                                      <span className="text-ide-text">{t('userSettings.segmentsPanel.logic.currentPrefix')}:</span> {selectedTemplate.description}
                                    </div>
                                  )}
                                </div>
                              )
                            })}
                          </div>
                        )}
                      </div>
                    )
                  })}
              </div>
            )}

            {activeTab === 'surface' && (
              <div className="space-y-4">
                <div className="space-y-1">
                  <div className="text-sm font-medium text-ide-text">{t('userSettings.segmentsPanel.surface.title')}</div>
                  <div className="text-xs text-ide-muted">{t('userSettings.segmentsPanel.surface.subtitle')}</div>
                </div>

                <Suspense
                  fallback={
                    <div className="flex items-center justify-center py-8">
                      <Loader2 className="w-5 h-5 animate-spin text-ide-muted" />
                      <span className="ml-2 text-sm text-ide-muted">{t('userSettings.segmentsPanel.loading')}</span>
                    </div>
                  }
                >
                  <ToolCallStyleEditor />
                </Suspense>
              </div>
            )}
          </div>

          <SegmentLivePreviewStrip preferences={preferences} schema={schema} />
        </div>
      </div>
    </div>
  )
}

export default memo(SegmentTemplateSettings)

import { memo, useCallback, useMemo } from 'react'
import { shallow } from 'zustand/shallow'
import {
  ArrowUpRight,
  Bot,
  Cpu,
  Sparkles,
  Wrench,
  type LucideIcon,
} from 'lucide-react'
import {
  INTELLIGENCE_CATEGORY,
  formatIntelligenceCategoryLabel,
  normalizeIntelligenceCategoryOrUncategorized,
} from '../../api/intelligenceTaxonomy.contract'
import apiClient from '../../api/client'
import { useTranslation, type TranslationKey } from '../../locales'
import { normalizeText } from '../../services/storeSync/utils'
import useStore from '../../stores/useStore'
import { AIIdentityAvatar } from '../ui/AIIdentityAvatar'
import { selectAIOptimistically } from '../../utils/selectAIOptimistically'
import WelcomeGraphCanvas from './WelcomeGraphCanvas'
import {
  deriveWelcomeGraphScene,
  type WelcomeGraphAIInstanceLike,
  type WelcomeGraphChatSubscriptionLike,
  type WelcomeGraphEdgeLike,
  type WelcomeGraphNodeLike,
} from './WelcomeGraphScene'
import './WelcomeView.css'

interface AIInstance {
  ai_instance_id: string
  name: string
  profile_image_url?: string
  cognitive_pipeline?: unknown
  updated_at?: string
  created_at?: string
  [key: string]: unknown
}

interface DashboardAction {
  id: 'create-ai' | 'create-processor' | 'browse-tools'
  titleKey: TranslationKey
  descriptionKey: TranslationKey
  icon: LucideIcon
}

type TranslateFn = (key: TranslationKey, params?: Record<string, string | number>) => string

const DASHBOARD_ACTIONS: DashboardAction[] = [
  {
    id: 'create-ai',
    titleKey: 'welcome.actions.createAi.title',
    descriptionKey: 'welcome.actions.createAi.description',
    icon: Bot,
  },
  {
    id: 'create-processor',
    titleKey: 'welcome.actions.createProcessor.title',
    descriptionKey: 'welcome.actions.createProcessor.description',
    icon: Cpu,
  },
  {
    id: 'browse-tools',
    titleKey: 'welcome.actions.tools.title',
    descriptionKey: 'welcome.actions.tools.description',
    icon: Wrench,
  },
]

const DISPLAY_SPACE_PATTERN = /[\s\u00A0\u1680\u2000-\u200A\u202F\u205F\u3000]+/g
const ZERO_WIDTH_PATTERN = /[\u200B-\u200D\uFEFF]/g

function formatAIName(value: unknown): string {
  const normalized = normalizeText(value)
  if (!normalized) return 'AI'

  const cleaned = normalized
    .replace(ZERO_WIDTH_PATTERN, '')
    .replace(DISPLAY_SPACE_PATTERN, ' ')
    .trim()

  return cleaned || 'AI'
}

function resolveAICategoryLabel(ai: AIInstance, t: TranslateFn): string {
  const categorySource =
    ai.category ??
    (typeof ai.intelligence_category === 'string' ? ai.intelligence_category : undefined) ??
    ((ai.profile && typeof ai.profile === 'object' && typeof (ai.profile as { category?: unknown }).category === 'string')
      ? (ai.profile as { category?: string }).category
      : undefined)

  const normalized = normalizeIntelligenceCategoryOrUncategorized(categorySource)
  if (normalized === INTELLIGENCE_CATEGORY.UNCATEGORIZED) {
    return t('aiExplorer.filters.uncategorized')
  }

  return formatIntelligenceCategoryLabel(normalized)
}

function EmptyStateWatermark() {
  return (
    <svg viewBox="0 0 120 120" className="welcome-empty-watermark" aria-hidden="true">
      <path d="M28 70L48 48L70 58L92 34" />
      <path d="M48 48L62 28L92 34" />
      <path d="M48 48L42 84L70 58L86 86" />
      <circle cx="28" cy="70" r="4" />
      <circle cx="48" cy="48" r="5" />
      <circle cx="62" cy="28" r="3.5" />
      <circle cx="70" cy="58" r="4.5" />
      <circle cx="92" cy="34" r="4" />
      <circle cx="42" cy="84" r="3.5" />
      <circle cx="86" cy="86" r="3.5" />
    </svg>
  )
}

interface ActionCardProps {
  action: DashboardAction
  onClick: (actionId: DashboardAction['id']) => void
  t: TranslateFn
}

const ActionCard = memo(function ActionCard({ action, onClick, t }: ActionCardProps) {
  const Icon = action.icon

  return (
    <button
      onClick={() => onClick(action.id)}
      className="welcome-action-card"
      type="button"
    >
      <span className="welcome-action-card__icon" aria-hidden="true">
        <Icon size={17} />
      </span>
      <span className="welcome-action-card__body">
        <span className="welcome-action-card__title">{t(action.titleKey)}</span>
        <span className="welcome-action-card__description">{t(action.descriptionKey)}</span>
      </span>
      <ArrowUpRight size={15} className="welcome-action-card__arrow" aria-hidden="true" />
    </button>
  )
})

interface AIShortcutListProps {
  headingId: string
  title: string
  emptyText: string
  aiList: AIInstance[]
  onSelect: (ai: AIInstance) => void
  formatCount: (value: number) => string
  t: TranslateFn
}

const AIShortcutList = memo(function AIShortcutList({
  headingId,
  title,
  emptyText,
  aiList,
  onSelect,
  formatCount,
  t,
}: AIShortcutListProps) {
  return (
    <section className="welcome-section" aria-labelledby={headingId}>
      <div className="welcome-section__header">
        <h2 id={headingId} className="welcome-section__title">{title}</h2>
        <span className="welcome-section__count">{formatCount(aiList.length)}</span>
      </div>

      {aiList.length === 0 ? (
        <div className="welcome-empty-state">
          <EmptyStateWatermark />
          <p className="welcome-empty-state__text">{emptyText}</p>
        </div>
      ) : (
        <div className="welcome-ai-list">
          {aiList.map((ai) => {
            const displayName = formatAIName(ai.name)
            const categoryLabel = resolveAICategoryLabel(ai, t)

            return (
              <button
                key={ai.ai_instance_id}
                onClick={() => onSelect(ai)}
                className="welcome-ai-row"
                type="button"
              >
                <div className="welcome-ai-row__avatar">
                  <div className="welcome-ai-row__avatar-ring" aria-hidden="true" />
                  <div className="welcome-ai-row__avatar-core">
                    <AIIdentityAvatar
                      ai={ai}
                      alt={displayName}
                      size={24}
                      imageShape="rounded"
                      className="welcome-ai-row__avatar-image"
                    />
                  </div>
                  <div className="welcome-ai-row__status" aria-hidden="true" />
                </div>

                <div className="welcome-ai-row__content">
                  <p className="welcome-ai-row__name" title={displayName}>{displayName}</p>
                  <p className="welcome-ai-row__meta" title={categoryLabel}>{categoryLabel}</p>
                </div>
              </button>
            )
          })}
        </div>
      )}
    </section>
  )
})

interface WelcomeViewProps {
  isActive?: boolean
}

interface StoreState {
  aiInstances: AIInstance[]
  favorites: string[] | Set<string>
  currentAI: AIInstance | null
  nodes: WelcomeGraphNodeLike[]
  edges: WelcomeGraphEdgeLike[]
  triggers: Array<Record<string, unknown>>
  nodeStatuses: Record<string, string>
  chatSubscriptions: Record<string, WelcomeGraphChatSubscriptionLike>
  setCurrentAI: (ai: AIInstance) => void
  loadGraph: (graph: unknown) => void
  openExploreAIModal: () => void
  openProcessorBrowser: (mode: 'browse') => void
  openToolBrowser: () => void
}

function WelcomeView({ isActive = true }: WelcomeViewProps) {
  const { t, locale } = useTranslation()
  const {
    aiInstances,
    favorites,
    currentAI,
    nodes,
    edges,
    triggers,
    nodeStatuses,
    chatSubscriptions,
    setCurrentAI,
    loadGraph,
    openExploreAIModal,
    openProcessorBrowser,
    openToolBrowser,
  } = useStore((state) => ({
    aiInstances: (state as any).aiInstances as AIInstance[],
    favorites: (state as any).favorites as string[] | Set<string>,
    currentAI: ((state as any).currentAI || null) as AIInstance | null,
    nodes: ((state as any).nodes || []) as WelcomeGraphNodeLike[],
    edges: ((state as any).edges || []) as WelcomeGraphEdgeLike[],
    triggers: ((state as any).triggers || []) as Array<Record<string, unknown>>,
    nodeStatuses: ((state as any).nodeStatuses || {}) as Record<string, string>,
    chatSubscriptions: ((state as any).chatSubscriptions || {}) as Record<string, WelcomeGraphChatSubscriptionLike>,
    setCurrentAI: (state as any).setCurrentAI as (ai: AIInstance) => void,
    loadGraph: (state as any).loadGraph as (graph: unknown) => void,
    openExploreAIModal: (state as any).openExploreAIModal as () => void,
    openProcessorBrowser: (state as any).openProcessorBrowser as (mode: 'browse') => void,
    openToolBrowser: (state as any).openToolBrowser as () => void,
  }), shallow) as StoreState

  const orderedAIs = useMemo(() => (
    [...(aiInstances as AIInstance[])].sort(
      (a, b) => new Date(b.updated_at || b.created_at || '').getTime() - new Date(a.updated_at || a.created_at || '').getTime()
    )
  ), [aiInstances])

  const recentAIs = useMemo(() => orderedAIs.slice(0, 4), [orderedAIs])

  const favoriteAIs = useMemo(() => {
    const favoriteSet = favorites instanceof Set
      ? favorites
      : new Set(Array.isArray(favorites) ? favorites : [])

    return orderedAIs.filter((ai) => favoriteSet.has(ai.ai_instance_id)).slice(0, 4)
  }, [favorites, orderedAIs])

  const favoriteIds = useMemo(() => (
    favorites instanceof Set
      ? [...favorites]
      : Array.isArray(favorites)
        ? favorites
        : []
  ), [favorites])

  const welcomeGraphScene = useMemo(() => deriveWelcomeGraphScene({
    aiInstances: orderedAIs as WelcomeGraphAIInstanceLike[],
    currentAI: currentAI as WelcomeGraphAIInstanceLike | null,
    graphNodes: nodes,
    graphEdges: edges,
    graphTriggers: triggers,
    nodeStatuses,
    chatSubscriptions,
    favoriteIds,
    maxActors: 8,
  }), [orderedAIs, currentAI, nodes, edges, triggers, nodeStatuses, chatSubscriptions, favoriteIds])

  const formatCount = useMemo(() => {
    const formatter = new Intl.NumberFormat(locale, { minimumIntegerDigits: 2, useGrouping: false })
    return (value: number) => formatter.format(value)
  }, [locale])

  const handleQuickAction = useCallback((actionId: DashboardAction['id']) => {
    switch (actionId) {
      case 'create-ai':
        openExploreAIModal?.()
        break
      case 'create-processor':
        openProcessorBrowser?.('browse')
        break
      case 'browse-tools':
        openToolBrowser?.()
        break
      default:
        break
    }
  }, [openExploreAIModal, openProcessorBrowser, openToolBrowser])

  const applySelectedAI = useCallback((selectedAI: AIInstance) => {
    setCurrentAI(selectedAI)
    loadGraph?.(selectedAI.cognitive_pipeline ?? null)
  }, [setCurrentAI, loadGraph])

  const handleSelectAI = useCallback((ai: AIInstance) => {
    void selectAIOptimistically({
      currentAIId: currentAI?.ai_instance_id ?? null,
      targetAI: ai,
      applyAI: applySelectedAI,
      hydrateAI: async (aiInstanceId): Promise<AIInstance> => (await apiClient.getAIInstance(aiInstanceId)) as AIInstance,
      readCurrentAIId: () => (useStore.getState().currentAI as AIInstance | null)?.ai_instance_id ?? null,
      onHydrateError: (error) => {
        console.error('[WelcomeView] Failed to hydrate selected AI:', error)
      },
    })
  }, [applySelectedAI, currentAI?.ai_instance_id])

  return (
    <div className="welcome-view flex-1 h-full min-h-0 overflow-y-auto">
      <div className="welcome-view__background" aria-hidden="true">
        <WelcomeGraphCanvas className="welcome-view__canvas" isActive={isActive} scene={welcomeGraphScene} />
      </div>

      <div className="welcome-view__content">
        <div className="welcome-stage">
        <section className="welcome-hero">
          <div className="welcome-badge">
            <span className="welcome-badge__dot" aria-hidden="true" />
            <Sparkles size={13} aria-hidden="true" />
            <span>{t('welcome.badge')}</span>
          </div>

          <h1 className="welcome-title">
            <span className="welcome-title__brand">KAIT</span>
            <span className="welcome-title__suffix">{t('welcome.hero.studio')}</span>
          </h1>

          <p className="welcome-description">{t('welcome.hero.description')}</p>
        </section>

        <section className="welcome-actions">
          {DASHBOARD_ACTIONS.map((action) => (
            <ActionCard
              key={action.id}
              action={action}
              onClick={handleQuickAction}
              t={t}
            />
          ))}
        </section>

        </div>

        <section className="welcome-lower">
          <div className="welcome-lower__main">
            <AIShortcutList
              headingId="welcome-recent-heading"
              title={t('welcome.recent.title')}
              emptyText={t('welcome.empty.recent')}
              aiList={recentAIs}
              onSelect={handleSelectAI}
              formatCount={formatCount}
              t={t}
            />
          </div>

          <div className="welcome-lower__side">
            <AIShortcutList
              headingId="welcome-favorites-heading"
              title={t('welcome.sections.favorites')}
              emptyText={t('welcome.empty.favorites')}
              aiList={favoriteAIs}
              onSelect={handleSelectAI}
              formatCount={formatCount}
              t={t}
            />
          </div>
        </section>
      </div>
    </div>
  )
}

export default memo(WelcomeView)

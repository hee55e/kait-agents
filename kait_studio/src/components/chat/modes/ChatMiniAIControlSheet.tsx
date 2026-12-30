import { Cable, Images, ShieldCheck, Workflow } from 'lucide-react'
import { memo, useCallback, useEffect, useMemo, useRef, useState, type RefObject } from 'react'
import { shallow } from 'zustand/shallow'

import type { AIInstance } from '../../../api/aiCore.contract'
import type { Session } from '../../../api/conversationCorpus.contract'
import { useTranslation, type TranslationKey } from '../../../locales'
import useStore from '../../../stores/useStore'
import {
  hydrateFavoriteAIInstanceIdsFromRuntime,
  toggleFavoriteAIInstanceId,
} from '../../../utils/aiInstanceFavorites'
import {
  compareChatMiniFamilies,
  isChatMiniFamilyGrouped,
  resolveChatMiniCategory,
  splitChatMiniAIName,
} from './ChatMiniAICategory'
import ChatMiniAICurrentHero from './ChatMiniAICurrentHero'
import ChatMiniAIGrid from './ChatMiniAIGrid'
import ChatMiniAIManagementStrip from './ChatMiniAIManagementStrip'
import ChatMiniAISearchBar from './ChatMiniAISearchBar'
import type { ChatMiniAISortOption } from './ChatMiniAISearchBar'
import ChatMiniAITaxonomyNavigator from './ChatMiniAITaxonomyNavigator'
import ChatMiniAIUtilityGrid from './ChatMiniAIUtilityGrid'
import type {
  ChatMiniAIItemViewModel,
  ChatMiniAISectionViewModel,
  ChatMiniAISortMode,
  ChatMiniAITaxonomyOption,
  ChatMiniAIUtilityItem,
} from './ChatMiniAIControlSheet.types'

interface ConnectorSummary {
  id?: string
  is_connected?: boolean
  is_ready?: boolean
  status?: string
}

interface StoreSlice {
  connectors: ConnectorSummary[]
  openConnectorsModal?: () => void
  openGallery?: () => void
}

export interface ChatMiniAIControlSheetProps {
  currentAI: AIInstance | null
  aiInstances: AIInstance[]
  scrollContainerRef: RefObject<HTMLDivElement | null>
  onSelectAI: (ai: AIInstance) => void
  onOpenTriggers?: () => void
  onOpenAIProfile?: (aiInstanceId: string) => void
  onOpenAIChat?: () => void
  onOpenConversationList?: () => void
  onCreateAI?: () => void
  currentSession?: Session | null
  onOpenGovernance?: () => void
}

const FAVORITES_ID = 'favorites'
const ALL_ID = 'all'

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function buildInitials(name: string): string {
  const normalized = normalizeText(name)
  if (!normalized) return 'AI'

  const parts = normalized.split(/\s+/).filter(Boolean)
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase()

  return parts
    .slice(0, 2)
    .map((part) => part.charAt(0).toUpperCase())
    .join('')
}

function matchesSearch(item: ChatMiniAIItemViewModel, query: string): boolean {
  if (!query) return true
  const haystack = [
    item.name,
    item.role || '',
    item.familyLabel,
    item.groupLabel || '',
    normalizeText(item.ai.description),
    item.categoryPath,
  ].join(' ').toLowerCase()
  return haystack.includes(query)
}

function compareAIItems(
  left: ChatMiniAIItemViewModel,
  right: ChatMiniAIItemViewModel,
  mode: ChatMiniAISortMode
): number {
  if (mode === 'active') {
    if (left.isCurrent !== right.isCurrent) return left.isCurrent ? -1 : 1
    if (left.isFavorite !== right.isFavorite) return left.isFavorite ? -1 : 1
    return left.name.localeCompare(right.name, undefined, { sensitivity: 'base' })
  }

  if (mode === 'category') {
    const familyCompare = compareChatMiniFamilies(left.familyId, right.familyId)
    if (familyCompare !== 0) return familyCompare
    const leftGroup = left.groupLabel || ''
    const rightGroup = right.groupLabel || ''
    if (leftGroup !== rightGroup) {
      return leftGroup.localeCompare(rightGroup, undefined, { sensitivity: 'base' })
    }
  }

  return left.name.localeCompare(right.name, undefined, { sensitivity: 'base' })
}

function ChatMiniAIControlSheet({
  currentAI,
  aiInstances,
  scrollContainerRef,
  onSelectAI,
  onOpenTriggers,
  onOpenAIProfile,
  onOpenAIChat,
  onOpenConversationList,
  onCreateAI,
  currentSession,
  onOpenGovernance,
}: ChatMiniAIControlSheetProps) {
  const { t } = useTranslation()
  const {
    connectors,
    openConnectorsModal,
    openGallery,
  } = useStore((state) => ({
    connectors: ((state as any).connectors || []) as ConnectorSummary[],
    openConnectorsModal: (state as any).openConnectorsModal as (() => void) | undefined,
    openGallery: (state as any).openGallery as (() => void) | undefined,
  }), shallow) as StoreSlice

  const [searchValue, setSearchValue] = useState('')
  const [sortMode, setSortMode] = useState<ChatMiniAISortMode>('category')
  const [activeFamilyId, setActiveFamilyId] = useState<string>(ALL_ID)
  const [activeGroupId, setActiveGroupId] = useState<string | null>(null)
  const [favoritePendingIds, setFavoritePendingIds] = useState<Set<string>>(() => new Set())
  const favoritePendingIdsRef = useRef<Set<string>>(new Set())

  useEffect(() => {
    if (aiInstances.length === 0) return
    void hydrateFavoriteAIInstanceIdsFromRuntime(aiInstances)
  }, [aiInstances])

  const connectedConnectorCount = useMemo(
    () => connectors.filter((connector) => connector.is_connected || connector.is_ready || connector.status === 'connected').length,
    [connectors]
  )

  const currentAIId = normalizeText(currentAI?.ai_instance_id)
  const normalizedQuery = searchValue.trim().toLowerCase()

  const aiItems = useMemo<ChatMiniAIItemViewModel[]>(() => {
    return aiInstances
      .map<ChatMiniAIItemViewModel | null>((ai) => {
        const aiId = normalizeText(ai.ai_instance_id)
        if (!aiId) return null

        const taxonomy = resolveChatMiniCategory(ai)
        const isCurrent = aiId === currentAIId
        const rawName = normalizeText(ai.name) || t('chatMini.aiControlSheet.list.aiFallback')
        const { name, role } = splitChatMiniAIName(rawName)

        return {
          ai,
          aiId,
          name: name || rawName,
          role,
          initials: buildInitials(name || rawName),
          familyId: taxonomy.familyId,
          familyLabel: t(taxonomy.familyLabelKey as TranslationKey),
          groupId: taxonomy.groupId,
          groupLabel: taxonomy.groupLabelKey
            ? t(taxonomy.groupLabelKey as TranslationKey)
            : taxonomy.groupLabelFallback,
          categoryPath: taxonomy.categoryPath,
          isCurrent,
          isFavorite: ai.is_favorite === true,
          statusLabel: isCurrent
            ? t('chatMini.aiControlSheet.status.active')
            : t('chatMini.aiControlSheet.status.standby'),
          statusTone: isCurrent ? 'active' : 'standby',
        }
      })
      .filter((item): item is ChatMiniAIItemViewModel => item !== null)
  }, [aiInstances, currentAIId, t])

  const favoriteItems = useMemo(
    () => aiItems.filter((item) => item.isFavorite),
    [aiItems]
  )

  const familyOptions = useMemo<ChatMiniAITaxonomyOption[]>(() => {
    const counts = new Map<string, { label: string; count: number }>()
    aiItems.forEach((item) => {
      const existing = counts.get(item.familyId)
      if (existing) {
        existing.count += 1
        return
      }
      counts.set(item.familyId, { label: item.familyLabel, count: 1 })
    })

    return Array.from(counts.entries())
      .map(([id, value]) => ({ id, label: value.label, count: value.count }))
      .sort((left, right) => compareChatMiniFamilies(left.id, right.id))
  }, [aiItems])

  const rootOptions = useMemo<ChatMiniAITaxonomyOption[]>(() => {
    const options: ChatMiniAITaxonomyOption[] = [
      { id: ALL_ID, label: t('chatMini.aiControlSheet.taxonomy.all'), count: aiItems.length },
    ]

    if (favoriteItems.length > 0) {
      options.push({
        id: FAVORITES_ID,
        label: t('chatMini.aiControlSheet.taxonomy.favorites'),
        count: favoriteItems.length,
      })
    }

    return [...options, ...familyOptions]
  }, [aiItems.length, familyOptions, favoriteItems.length, t])

  useEffect(() => {
    if (rootOptions.some((option) => option.id === activeFamilyId)) return
    setActiveFamilyId(ALL_ID)
    setActiveGroupId(null)
  }, [activeFamilyId, rootOptions])

  const familyFilteredItems = useMemo(() => {
    if (activeFamilyId === FAVORITES_ID) return favoriteItems
    if (activeFamilyId === ALL_ID) return aiItems
    return aiItems.filter((item) => item.familyId === activeFamilyId)
  }, [activeFamilyId, aiItems, favoriteItems])

  /**
   * A second chip row is only worth its height when the active family actually
   * splits into several populated groups. A chip that filters to one AI is
   * noise, so single-member groups are dropped and the row disappears entirely
   * when fewer than two remain.
   */
  const groupOptions = useMemo<ChatMiniAITaxonomyOption[]>(() => {
    if (activeFamilyId === ALL_ID || activeFamilyId === FAVORITES_ID) return []
    if (!isChatMiniFamilyGrouped(activeFamilyId)) return []

    const counts = new Map<string, { label: string; count: number }>()
    familyFilteredItems.forEach((item) => {
      if (!item.groupId) return
      const existing = counts.get(item.groupId)
      if (existing) {
        existing.count += 1
        return
      }
      counts.set(item.groupId, { label: item.groupLabel || item.familyLabel, count: 1 })
    })

    const populated = Array.from(counts.entries())
      .filter(([, value]) => value.count > 1)
      .map(([id, value]) => ({ id, label: value.label, count: value.count }))
      .sort((left, right) => left.label.localeCompare(right.label, undefined, { sensitivity: 'base' }))

    return populated.length >= 2 ? populated : []
  }, [activeFamilyId, familyFilteredItems])

  useEffect(() => {
    if (!activeGroupId) return
    if (groupOptions.some((option) => option.id === activeGroupId)) return
    setActiveGroupId(null)
  }, [activeGroupId, groupOptions])

  const filteredItems = useMemo(() => {
    const searched = familyFilteredItems.filter((item) => matchesSearch(item, normalizedQuery))
    const scoped = activeGroupId
      ? searched.filter((item) => item.groupId === activeGroupId)
      : searched

    return scoped.slice().sort((left, right) => compareAIItems(left, right, sortMode))
  }, [activeGroupId, familyFilteredItems, normalizedQuery, sortMode])

  const sections = useMemo<ChatMiniAISectionViewModel[]>(() => {
    const next: ChatMiniAISectionViewModel[] = []

    // Favorites are pinned above the families only in the unfiltered view: while
    // browsing one family, another family's favorites are noise, not a shortcut.
    if (activeFamilyId === ALL_ID && !activeGroupId) {
      const pinned = filteredItems.filter((item) => item.isFavorite)
      if (pinned.length > 0) {
        next.push({
          id: FAVORITES_ID,
          label: t('chatMini.aiControlSheet.taxonomy.favorites'),
          count: pinned.length,
          items: pinned,
          kind: 'favorites',
        })
      }
    }

    const rest = activeFamilyId === ALL_ID && !activeGroupId
      ? filteredItems.filter((item) => !item.isFavorite)
      : filteredItems

    const grouped = new Map<string, ChatMiniAISectionViewModel>()
    rest.forEach((item) => {
      // Grouped families read by subcategory; flat families read by family.
      const useGroup = Boolean(item.groupId) && isChatMiniFamilyGrouped(item.familyId)
      const sectionId = useGroup ? (item.groupId as string) : item.familyId
      const sectionLabel = useGroup ? (item.groupLabel || item.familyLabel) : item.familyLabel

      const existing = grouped.get(sectionId)
      if (existing) {
        existing.items.push(item)
        existing.count += 1
        return
      }
      grouped.set(sectionId, {
        id: sectionId,
        label: sectionLabel,
        count: 1,
        items: [item],
        kind: 'family',
      })
    })

    const ordered = Array.from(grouped.values()).sort((left, right) => {
      const leftFamily = left.items[0]?.familyId || left.id
      const rightFamily = right.items[0]?.familyId || right.id
      const familyCompare = compareChatMiniFamilies(leftFamily, rightFamily)
      if (familyCompare !== 0) return familyCompare
      return left.label.localeCompare(right.label, undefined, { sensitivity: 'base' })
    })

    return [...next, ...ordered]
  }, [activeFamilyId, activeGroupId, filteredItems, t])

  const currentAIItem = useMemo(
    () => aiItems.find((item) => item.aiId === currentAIId) || null,
    [aiItems, currentAIId]
  )

  const sortOptions = useMemo<ChatMiniAISortOption[]>(() => ([
    { id: 'category', label: t('chatMini.aiControlSheet.sort.category') },
    { id: 'active', label: t('chatMini.aiControlSheet.sort.active') },
    { id: 'name', label: t('chatMini.aiControlSheet.sort.name') },
  ]), [t])

  const handleToggleFavorite = useCallback(async (aiId: string) => {
    const normalizedAiId = normalizeText(aiId)
    if (!normalizedAiId) return
    if (favoritePendingIdsRef.current.has(normalizedAiId)) return

    const nextPendingIds = new Set(favoritePendingIdsRef.current)
    nextPendingIds.add(normalizedAiId)
    favoritePendingIdsRef.current = nextPendingIds
    setFavoritePendingIds(nextPendingIds)

    try {
      await toggleFavoriteAIInstanceId(normalizedAiId)
    } catch (error) {
      console.error('Failed to toggle ChatMini AI favorite:', error)
    } finally {
      const pendingAfterCompletion = new Set(favoritePendingIdsRef.current)
      pendingAfterCompletion.delete(normalizedAiId)
      favoritePendingIdsRef.current = pendingAfterCompletion
      setFavoritePendingIds(pendingAfterCompletion)
    }
  }, [])

  const utilityItems = useMemo<ChatMiniAIUtilityItem[]>(() => {
    const items: ChatMiniAIUtilityItem[] = [
      {
        id: 'connectors',
        icon: <Cable size={18} strokeWidth={2.1} />,
        label: t('chatMini.aiControlSheet.utilities.connectors.label'),
        subtitle: connectedConnectorCount > 0
          ? t('chatMini.aiControlSheet.utilities.connectors.connectedSubtitle', { count: connectedConnectorCount })
          : t('chatMini.aiControlSheet.utilities.connectors.subtitle'),
        statusLabel: connectedConnectorCount > 0 ? String(connectedConnectorCount) : null,
        tone: connectedConnectorCount > 0 ? 'accent' : 'muted',
        onClick: openConnectorsModal,
      },
      {
        id: 'gallery',
        icon: <Images size={18} strokeWidth={2.1} />,
        label: t('chatMini.aiControlSheet.utilities.gallery.label'),
        subtitle: t('chatMini.aiControlSheet.utilities.gallery.subtitle'),
        tone: 'supportB',
        disabled: !openGallery,
        onClick: openGallery,
      },
      {
        id: 'triggers',
        icon: <Workflow size={18} strokeWidth={2.1} />,
        label: t('chatMini.aiControlSheet.utilities.triggers.label'),
        subtitle: currentAI
          ? t('chatMini.aiControlSheet.utilities.triggers.subtitle')
          : t('chatMini.aiControlSheet.utilities.triggers.emptySubtitle'),
        tone: 'supportB',
        disabled: !currentAI || !onOpenTriggers,
        onClick: currentAI && onOpenTriggers ? onOpenTriggers : undefined,
      },
      {
        id: 'governance',
        icon: <ShieldCheck size={18} strokeWidth={2.1} />,
        label: t('chatGovernance.utility.label'),
        subtitle: currentSession?.session_id
          ? t('chatGovernance.utility.subtitle')
          : t('chatGovernance.utility.emptySubtitle'),
        tone: currentSession?.session_id ? 'accent' : 'muted',
        disabled: !currentSession?.session_id || !onOpenGovernance,
        onClick: currentSession?.session_id && onOpenGovernance ? onOpenGovernance : undefined,
      },
    ]

    return items
  }, [connectedConnectorCount, currentAI, currentSession?.session_id, onOpenGovernance, onOpenTriggers, openConnectorsModal, openGallery, t])

  return (
    <div ref={scrollContainerRef} className="chat-mini-ai-sheet absolute inset-0 overflow-y-auto">
      <div className="chat-mini-ai-sheet__content space-y-2 px-3 pb-[calc(env(safe-area-inset-bottom)+1rem)] pt-2.5">
        <ChatMiniAICurrentHero
          currentAI={currentAIItem}
          onOpenAIProfile={currentAIItem && onOpenAIProfile ? () => onOpenAIProfile(currentAIItem.aiId) : undefined}
          onOpenAIChat={currentAIItem && onOpenAIChat ? onOpenAIChat : undefined}
        />

        <div className="chat-mini-ai-picker-tools sticky top-0 z-20 -mx-3 space-y-1.5 px-3 pb-1">
          <ChatMiniAISearchBar
            searchValue={searchValue}
            searchPlaceholder={t('chatMini.aiControlSheet.search.placeholder')}
            onSearchChange={setSearchValue}
            onSearchClear={() => setSearchValue('')}
            sortMode={sortMode}
            sortOptions={sortOptions}
            onSortChange={setSortMode}
            stickyTopClassName="static"
          />

          <ChatMiniAITaxonomyNavigator
            rootOptions={rootOptions}
            activeRootId={activeFamilyId}
            onRootChange={(familyId) => {
              setActiveFamilyId(familyId)
              setActiveGroupId(null)
            }}
            sectionOptions={groupOptions}
            activeSectionId={activeGroupId}
            onSectionChange={setActiveGroupId}
          />
        </div>

        <ChatMiniAIGrid
          sections={sections}
          onSelectAI={(aiId) => {
            const nextAI = aiInstances.find((ai) => normalizeText(ai.ai_instance_id) === aiId)
            if (!nextAI) return
            onSelectAI(nextAI)
          }}
          onOpenProfile={onOpenAIProfile}
          onToggleFavorite={handleToggleFavorite}
          favoritePendingIds={favoritePendingIds}
          emptyTitle={normalizedQuery
            ? t('chatMini.aiControlSheet.list.emptySearchTitle')
            : t('chatMini.aiControlSheet.list.emptyTitle')}
          emptyDescription={normalizedQuery
            ? t('chatMini.aiControlSheet.list.emptySearchDescription')
            : t('chatMini.aiControlSheet.list.emptyDescription')}
        />

        <div className="chat-mini-ai-hub-panel rounded-[22px] px-3 py-3" aria-label={t('chatMini.aiControlSheet.utilities.title')}>
          <ChatMiniAIUtilityGrid
            title={t('chatMini.aiControlSheet.utilities.title')}
            items={utilityItems}
          />

          <ChatMiniAIManagementStrip
            createLabel={t('aiInstanceEditor.header.createTitle')}
            conversationsLabel={t('chatMini.aiControlSheet.management.openConversations')}
            onCreateAI={onCreateAI}
            onOpenConversationList={onOpenConversationList}
          />
        </div>
      </div>
    </div>
  )
}

export default memo(ChatMiniAIControlSheet)

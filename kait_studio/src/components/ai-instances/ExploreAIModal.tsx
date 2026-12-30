import { useState, useEffect, useCallback, useMemo, useRef, type MouseEvent, type PointerEvent as ReactPointerEvent } from 'react'
import { shallow } from 'zustand/shallow'
import {
  X,
  Plus,
  Bot,
  GitBranch,
  Search,
  Edit,
  Trash2,
  FolderTree,
  Tag,
  ChevronDown,
  ChevronRight,
  RefreshCw,
  CalendarDays,
} from 'lucide-react'

import apiClient, { AIInstance } from '../../api/client'
import {
  invalidateAICatalogResourceCaches,
  loadAIInstanceCatalogCached,
} from '../../resources/aiCatalogResource'
import {
  INTELLIGENCE_CATEGORY,
  formatIntelligenceCategoryLabel,
  normalizeIntelligenceCategoryOrUncategorized,
  parseIntelligenceCategoryPath,
} from '../../api/intelligenceTaxonomy.contract'
import {
  buildIntelligenceCategoryVisual,
  type IntelligenceCategoryVisual,
} from './categoryVisuals'
import useStore from '../../stores/useStore'
import { AIIdentityAvatar } from '../ui/AIIdentityAvatar'
import { selectAIOptimistically } from '../../utils/selectAIOptimistically'
import useTranslation from '../../locales'

const ALL_CATEGORY_FILTER = '__all__'

interface ExplorerItem {
  ai: AIInstance
  aiId: string
  category: string
}

interface CategorySection {
  category: string
  label: string
  items: ExplorerItem[]
  visual: IntelligenceCategoryVisual
}

interface DraggingAI {
  aiId: string
  sourceCategory: string
  name: string
}

interface PointerDragState extends DraggingAI {
  pointerId: number
  startX: number
  startY: number
  x: number
  y: number
  active: boolean
}

function canMoveToCategory(
  dragged: DraggingAI | null,
  targetCategory: string,
  movingAiIds: Record<string, boolean>
): boolean {
  if (!dragged) return false
  if (!dragged.aiId) return false
  if (movingAiIds[dragged.aiId]) return false
  return dragged.sourceCategory !== normalizeIntelligenceCategoryOrUncategorized(targetCategory)
}

function resolveDropCategoryFromElement(target: EventTarget | null): string | null {
  if (!(target instanceof Element)) return null
  const dropTarget = target.closest('[data-ai-drop-category]') as HTMLElement | null
  const raw = String(dropTarget?.dataset.aiDropCategory || '').trim()
  if (!raw) return null
  return normalizeIntelligenceCategoryOrUncategorized(raw)
}

function findDropCategoryFromPoint(clientX: number, clientY: number, target: EventTarget | null): string | null {
  const categoryFromTarget = resolveDropCategoryFromElement(target)
  if (categoryFromTarget) return categoryFromTarget
  if (typeof document === 'undefined') return null
  return resolveDropCategoryFromElement(document.elementFromPoint(clientX, clientY))
}

interface CategoryTreeNode {
  path: string
  label: string
  depth: number
  count: number
  directCount: number
  children: CategoryTreeNode[]
}

interface MutableCategoryTreeNode {
  path: string
  label: string
  depth: number
  count: number
  directCount: number
  children: Map<string, MutableCategoryTreeNode>
}

interface TaxonomyTreeNodeShape {
  path?: string
  name?: string
  count?: number
  children?: Record<string, TaxonomyTreeNodeShape>
}

function compareCategoryPath(a: string, b: string): number {
  if (a === b) return 0
  if (a === INTELLIGENCE_CATEGORY.UNCATEGORIZED) return 1
  if (b === INTELLIGENCE_CATEGORY.UNCATEGORIZED) return -1

  const aDepth = a.split('.').length
  const bDepth = b.split('.').length
  if (aDepth !== bDepth) return aDepth - bDepth
  return a.localeCompare(b)
}

function isShallowRecordEqual(
  left: Record<string, unknown>,
  right: Record<string, unknown>
): boolean {
  if (left === right) return true
  const leftKeys = Object.keys(left)
  const rightKeys = Object.keys(right)
  if (leftKeys.length !== rightKeys.length) return false

  for (const key of leftKeys) {
    if (!Object.prototype.hasOwnProperty.call(right, key)) return false
    if (left[key] !== right[key]) return false
  }

  return true
}

function isSameExplorerItems(left: ExplorerItem[] | null, right: ExplorerItem[]): boolean {
  if (left === null) return false
  if (left.length !== right.length) return false

  for (let index = 0; index < left.length; index += 1) {
    const prev = left[index]
    const next = right[index]
    if (prev.aiId !== next.aiId) return false
    if (!isShallowRecordEqual(prev.ai as Record<string, unknown>, next.ai as Record<string, unknown>)) {
      return false
    }
  }

  return true
}

function matchesSelectedCategory(category: string, selectedCategory: string): boolean {
  if (selectedCategory === ALL_CATEGORY_FILTER) return true
  if (selectedCategory === INTELLIGENCE_CATEGORY.UNCATEGORIZED) {
    return category === INTELLIGENCE_CATEGORY.UNCATEGORIZED
  }
  return category === selectedCategory || category.startsWith(`${selectedCategory}.`)
}

function toDisplayDate(value?: string): string {
  const date = new Date(value || '')
  if (Number.isNaN(date.getTime())) return '-'
  return date.toLocaleDateString()
}

function buildCategoryTree(items: ExplorerItem[]): CategoryTreeNode[] {
  const roots = new Map<string, MutableCategoryTreeNode>()

  for (const item of items) {
    if (item.category === INTELLIGENCE_CATEGORY.UNCATEGORIZED) continue

    const parts = parseIntelligenceCategoryPath(item.category)
    let parentMap = roots
    let path = ''

    parts.forEach((part, index) => {
      path = path ? `${path}.${part}` : part
      const existing = parentMap.get(part)

      if (existing) {
        existing.count += 1
        if (index === parts.length - 1) {
          existing.directCount += 1
        }
        parentMap = existing.children
        return
      }

      const node: MutableCategoryTreeNode = {
        path,
        label: formatIntelligenceCategoryLabel(path),
        depth: index,
        count: 1,
        directCount: index === parts.length - 1 ? 1 : 0,
        children: new Map(),
      }

      parentMap.set(part, node)
      parentMap = node.children
    })
  }

  const toSortedTree = (nodeMap: Map<string, MutableCategoryTreeNode>): CategoryTreeNode[] => {
    return Array.from(nodeMap.values())
      .sort((left, right) => compareCategoryPath(left.path, right.path))
      .map((node) => ({
        path: node.path,
        label: node.label,
        depth: node.depth,
        count: node.count,
        directCount: node.directCount,
        children: toSortedTree(node.children),
      }))
  }

  return toSortedTree(roots)
}

function collectTreePaths(nodes: CategoryTreeNode[], output: Set<string>): void {
  for (const node of nodes) {
    output.add(node.path)
    collectTreePaths(node.children, output)
  }
}

function toNumberOrZero(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : 0
}

function mapTaxonomyTree(
  tree: Record<string, TaxonomyTreeNodeShape>,
  depth: number = 0,
  parentPath = ''
): CategoryTreeNode[] {
  const entries = Object.entries(tree || {})

  return entries
    .map(([token, rawNode]) => {
      const normalizedToken = String(token || '').trim().toLowerCase()
      if (!normalizedToken) return null

      const candidatePath = typeof rawNode.path === 'string' ? rawNode.path.trim() : ''
      const path = candidatePath || (parentPath ? `${parentPath}.${normalizedToken}` : normalizedToken)
      const children = mapTaxonomyTree(rawNode.children || {}, depth + 1, path)
      const directCount = toNumberOrZero(rawNode.count)
      const count = directCount + children.reduce((sum, child) => sum + child.count, 0)

      return {
        path,
        label: formatIntelligenceCategoryLabel(path),
        depth,
        count,
        directCount,
        children,
      } as CategoryTreeNode
    })
    .filter((node): node is CategoryTreeNode => node !== null)
    .sort((left, right) => compareCategoryPath(left.path, right.path))
}

export default function ExploreAIModal() {
  const { t } = useTranslation()

  const {
    closeExploreAIModal,
    openAIInstanceEditor,
    aiInstanceEditorOpen,
    setCurrentAI,
    loadGraph,
    setAiInstances,
    aiInstances,
  } = useStore((state) => ({
    closeExploreAIModal: state.closeExploreAIModal,
    openAIInstanceEditor: state.openAIInstanceEditor,
    aiInstanceEditorOpen: state.aiInstanceEditorOpen,
    setCurrentAI: state.setCurrentAI,
    loadGraph: state.loadGraph,
    setAiInstances: state.setAiInstances,
    aiInstances: state.aiInstances,
  }), shallow) as any

  const [loading, setLoading] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [searchTerm, setSearchTerm] = useState('')
  const [selectedCategory, setSelectedCategory] = useState<string>(ALL_CATEGORY_FILTER)
  const [expandedCategories, setExpandedCategories] = useState<Record<string, boolean>>({})
  const [taxonomyTree, setTaxonomyTree] = useState<CategoryTreeNode[] | null>(null)
  const [taxonomyCategoryPaths, setTaxonomyCategoryPaths] = useState<string[]>([])
  const [taxonomyUncategorizedCount, setTaxonomyUncategorizedCount] = useState<number | null>(null)
  const [selectedCategoryItems, setSelectedCategoryItems] = useState<ExplorerItem[] | null>(null)
  const [draggingAI, setDraggingAI] = useState<DraggingAI | null>(null)
  const [dropTargetCategory, setDropTargetCategory] = useState<string | null>(null)
  const [movingAiIds, setMovingAiIds] = useState<Record<string, boolean>>({})
  const [pointerDrag, setPointerDrag] = useState<PointerDragState | null>(null)
  const prevEditorOpenRef = useRef<boolean>(aiInstanceEditorOpen)
  const aiInstancesRef = useRef<AIInstance[]>(aiInstances)
  const movingAiIdsRef = useRef<Record<string, boolean>>(movingAiIds)
  const pointerDragRef = useRef<PointerDragState | null>(pointerDrag)
  const dropTargetCategoryRef = useRef<string | null>(dropTargetCategory)
  const suppressCardClickRef = useRef(false)
  const dragMoveFrameRef = useRef<number | null>(null)
  const pendingPointerMoveRef = useRef<{
    pointerId: number
    clientX: number
    clientY: number
    target: EventTarget | null
  } | null>(null)

  useEffect(() => {
    aiInstancesRef.current = aiInstances
  }, [aiInstances])

  useEffect(() => {
    movingAiIdsRef.current = movingAiIds
  }, [movingAiIds])

  useEffect(() => {
    pointerDragRef.current = pointerDrag
  }, [pointerDrag])

  useEffect(() => {
    dropTargetCategoryRef.current = dropTargetCategory
  }, [dropTargetCategory])

  const fetchInstances = useCallback(async (options?: { force?: boolean }) => {
    const shouldShowLoading = aiInstances.length === 0
    if (shouldShowLoading) {
      setLoading(true)
    } else {
      setRefreshing(true)
    }
    try {
      const resource = await loadAIInstanceCatalogCached({ force: options?.force === true })
      const instancesData = Array.isArray(resource.instances) ? resource.instances : []
      const taxonomyData = resource.taxonomy

      setAiInstances(instancesData as AIInstance[])

      if (taxonomyData && typeof taxonomyData === 'object') {
        const rawTree = (taxonomyData as any).tree as Record<string, TaxonomyTreeNodeShape>
        const rawCategories = (taxonomyData as any).categories
        const uncategorized = (taxonomyData as any).uncategorized_count

        setTaxonomyTree(mapTaxonomyTree(rawTree || {}))
        setTaxonomyCategoryPaths(Array.isArray(rawCategories) ? rawCategories.map((item) => String(item || '')) : [])
        setTaxonomyUncategorizedCount(typeof uncategorized === 'number' ? uncategorized : null)
      } else {
        setTaxonomyTree(null)
        setTaxonomyCategoryPaths([])
        setTaxonomyUncategorizedCount(null)
      }
    } catch (error) {
      console.error('Failed to fetch AI instances:', error)
    } finally {
      if (shouldShowLoading) {
        setLoading(false)
      } else {
        setRefreshing(false)
      }
    }
  }, [aiInstances.length, setAiInstances])

  useEffect(() => {
    fetchInstances()
  }, [fetchInstances])

  useEffect(() => {
    const wasOpen = prevEditorOpenRef.current
    if (wasOpen && !aiInstanceEditorOpen) {
      invalidateAICatalogResourceCaches()
      fetchInstances({ force: true })
    }
    prevEditorOpenRef.current = aiInstanceEditorOpen
  }, [aiInstanceEditorOpen, fetchInstances])

  const explorerItems = useMemo<ExplorerItem[]>(() => {
    return (aiInstances || [])
      .map((ai: AIInstance) => {
        const aiId = ai.ai_instance_id || ai.id
        if (!aiId) return null
        return {
          ai,
          aiId,
          category: normalizeIntelligenceCategoryOrUncategorized(ai.category),
        }
      })
      .filter((item: any): item is ExplorerItem => item !== null)
  }, [aiInstances])

  const localCategoryTree = useMemo(() => buildCategoryTree(explorerItems), [explorerItems])

  const localCategoryPathSet = useMemo(() => {
    const paths = new Set<string>()
    collectTreePaths(localCategoryTree, paths)
    return paths
  }, [localCategoryTree])

  const localUncategorizedCount = useMemo(
    () => explorerItems.filter((item) => item.category === INTELLIGENCE_CATEGORY.UNCATEGORIZED).length,
    [explorerItems]
  )

  const categoryTree = taxonomyTree && taxonomyTree.length > 0 ? taxonomyTree : localCategoryTree

  const categoryPathSet = useMemo(() => {
    if (taxonomyCategoryPaths.length > 0) {
      return new Set(
        taxonomyCategoryPaths
          .map((path) => normalizeIntelligenceCategoryOrUncategorized(path))
          .filter((path) => path !== INTELLIGENCE_CATEGORY.UNCATEGORIZED)
      )
    }
    return localCategoryPathSet
  }, [taxonomyCategoryPaths, localCategoryPathSet])

  const uncategorizedCount =
    typeof taxonomyUncategorizedCount === 'number' ? taxonomyUncategorizedCount : localUncategorizedCount

  useEffect(() => {
    if (selectedCategory === ALL_CATEGORY_FILTER || selectedCategory === INTELLIGENCE_CATEGORY.UNCATEGORIZED) {
      return
    }
    if (!categoryPathSet.has(selectedCategory)) {
      setSelectedCategory(ALL_CATEGORY_FILTER)
    }
  }, [categoryPathSet, selectedCategory])

  useEffect(() => {
    if (categoryTree.length === 0) return
    setExpandedCategories((prev) => {
      const next = { ...prev }
      let hasChanged = false
      for (const root of categoryTree) {
        if (next[root.path] === undefined) {
          next[root.path] = true
          hasChanged = true
        }
      }
      if (selectedCategory !== ALL_CATEGORY_FILTER && selectedCategory !== INTELLIGENCE_CATEGORY.UNCATEGORIZED) {
        let prefix = ''
        parseIntelligenceCategoryPath(selectedCategory).forEach((part) => {
          prefix = prefix ? `${prefix}.${part}` : part
          if (next[prefix] !== true) {
            next[prefix] = true
            hasChanged = true
          }
        })
      }
      return hasChanged ? next : prev
    })
  }, [categoryTree, selectedCategory])

  const normalizedSearchTerm = searchTerm.trim().toLowerCase()

  useEffect(() => {
    if (selectedCategory === ALL_CATEGORY_FILTER) {
      setSelectedCategoryItems((prev) => (prev === null ? prev : null))
      return
    }

    let active = true

    const loadCategoryItems = async () => {
      try {
        const response = await apiClient.searchAIInstancesByCategory(selectedCategory, true)
        if (!active) return

        const rawResults = Array.isArray((response as any)?.results) ? (response as any).results : []
        const aiMap = new Map<string, AIInstance>()
        explorerItems.forEach((item) => {
          aiMap.set(item.aiId, item.ai)
        })

        const mapped = rawResults
          .map((row: any) => {
            const aiId = String(row?.id || '').trim()
            if (!aiId) return null

            const category = normalizeIntelligenceCategoryOrUncategorized(row?.category)
            const known = aiMap.get(aiId)

            const ai = (known
              ? {
                  ...known,
                  category: known.category ?? category,
                }
              : {
                  ai_instance_id: aiId,
                  id: aiId,
                  name: String(row?.name || 'Unnamed AI'),
                  description: typeof row?.description === 'string' ? row.description : '',
                  category,
                }) as AIInstance

            return { ai, aiId, category } as ExplorerItem
          })
          .filter((item: ExplorerItem | null): item is ExplorerItem => item !== null)

        setSelectedCategoryItems((prev) => (isSameExplorerItems(prev, mapped) ? prev : mapped))
      } catch (error) {
        console.warn('[ExploreAI] Category search failed, fallback to local filtering:', error)
        if (active) {
          setSelectedCategoryItems((prev) => (prev === null ? prev : null))
        }
      }
    }

    loadCategoryItems()

    return () => {
      active = false
    }
  }, [selectedCategory, explorerItems])

  const filteredItems = useMemo(() => {
    const sourceItems =
      selectedCategory !== ALL_CATEGORY_FILTER && selectedCategoryItems !== null
        ? selectedCategoryItems
        : explorerItems

    return sourceItems.filter((item) => {
      if (!matchesSelectedCategory(item.category, selectedCategory)) return false

      if (!normalizedSearchTerm) return true

      const name = String(item.ai.name || '').toLowerCase()
      const description = String(item.ai.description || '').toLowerCase()
      return name.includes(normalizedSearchTerm) || description.includes(normalizedSearchTerm)
    })
  }, [explorerItems, selectedCategory, selectedCategoryItems, normalizedSearchTerm])

  const groupedSections = useMemo<CategorySection[]>(() => {
    const grouped = new Map<string, ExplorerItem[]>()
    for (const item of filteredItems) {
      if (!grouped.has(item.category)) grouped.set(item.category, [])
      grouped.get(item.category)!.push(item)
    }

    return Array.from(grouped.entries())
      .sort(([a], [b]) => compareCategoryPath(a, b))
      .map(([category, items]) => ({
        category,
        label: formatIntelligenceCategoryLabel(category),
        items: [...items].sort((left, right) => {
          const leftTime = new Date(left.ai.updated_at || '').getTime() || 0
          const rightTime = new Date(right.ai.updated_at || '').getTime() || 0
          if (leftTime !== rightTime) return rightTime - leftTime
          return String(left.ai.name || '').localeCompare(String(right.ai.name || ''))
        }),
        visual: buildIntelligenceCategoryVisual(category),
      }))
  }, [filteredItems])

  const selectedCategoryLabel = useMemo(() => {
    if (selectedCategory === ALL_CATEGORY_FILTER) return t('aiExplorer.filters.allCategories')
    return formatIntelligenceCategoryLabel(selectedCategory)
  }, [selectedCategory, t])

  const toggleExpanded = (path: string) => {
    setExpandedCategories((prev) => ({ ...prev, [path]: !(prev[path] ?? true) }))
  }

  const handleCreate = () => {
    openAIInstanceEditor(null)
  }

  const handleEdit = (event: MouseEvent, aiId: string) => {
    event.stopPropagation()
    openAIInstanceEditor(aiId)
  }

  const handleDelete = async (event: MouseEvent, aiId: string) => {
    event.stopPropagation()
    if (!confirm('Are you sure you want to delete this AI?')) return

    try {
      await apiClient.deleteAIInstance(aiId)
    } catch (error: any) {
      console.error('Failed to delete AI:', error)
      if (!(error.response && error.response.status === 404)) {
        alert(`Delete Failed: ${error.message || 'Unknown error'}`)
        return
      }
    }

    try {
      const data = await loadAIInstanceCatalogCached({ force: true })
      setAiInstances(Array.isArray(data?.instances) ? data.instances as AIInstance[] : [])
    } catch (refreshError) {
      console.error('Failed to refresh list after delete:', refreshError)
    }
  }

  const applySelectedAI = useCallback((selectedAI: AIInstance) => {
    setCurrentAI(selectedAI)
    loadGraph?.(selectedAI.cognitive_pipeline ?? null)
  }, [setCurrentAI, loadGraph])

  const handleSelect = async (ai: AIInstance) => {
    const aiId = ai.ai_instance_id || ai.id
    if (!aiId) return

    closeExploreAIModal()
    await selectAIOptimistically({
      currentAIId: (useStore.getState().currentAI as AIInstance | null)?.ai_instance_id ?? null,
      targetAI: { ...ai, ai_instance_id: aiId },
      applyAI: applySelectedAI,
      hydrateAI: (aiInstanceId) => apiClient.getAIInstance(aiInstanceId),
      readCurrentAIId: () => (useStore.getState().currentAI as AIInstance | null)?.ai_instance_id ?? null,
      onHydrateError: (error) => {
        console.error('Failed to load AI:', error)
      },
    })
  }

  const setAiMoving = useCallback((aiId: string, moving: boolean) => {
    setMovingAiIds((prev) => {
      if (moving) {
        if (prev[aiId]) return prev
        return { ...prev, [aiId]: true }
      }
      if (!prev[aiId]) return prev
      const next = { ...prev }
      delete next[aiId]
      return next
    })
  }, [])

  const applyLocalCategory = useCallback((aiId: string, nextCategory: string) => {
    const normalizedCategory = normalizeIntelligenceCategoryOrUncategorized(nextCategory)
    const current = aiInstancesRef.current
    const nextInstances = current.map((candidate) => {
      const candidateId = String(candidate.ai_instance_id || candidate.id || '')
      if (candidateId !== aiId) return candidate
      return {
        ...candidate,
        category: normalizedCategory,
      }
    })

    aiInstancesRef.current = nextInstances
    setAiInstances(nextInstances)
    setSelectedCategoryItems(null)

    // Keep explorer tree in sync immediately with the locally updated source list.
    setTaxonomyTree(null)
    setTaxonomyCategoryPaths([])
    setTaxonomyUncategorizedCount(null)
  }, [setAiInstances])

  const moveAIToCategory = useCallback(async (dragged: DraggingAI, targetCategory: string) => {
    const normalizedTarget = normalizeIntelligenceCategoryOrUncategorized(targetCategory)
    if (!dragged.aiId) return
    if (dragged.sourceCategory === normalizedTarget) return
    if (movingAiIdsRef.current[dragged.aiId]) return

    setAiMoving(dragged.aiId, true)
    applyLocalCategory(dragged.aiId, normalizedTarget)

    try {
      const updated = await apiClient.updateAIInstance(dragged.aiId, { category: normalizedTarget })
      const persistedCategory = normalizeIntelligenceCategoryOrUncategorized(
        typeof updated?.category === 'string' ? updated.category : normalizedTarget
      )

      applyLocalCategory(dragged.aiId, persistedCategory)
    } catch (error: any) {
      console.error('Failed to move AI category:', error)
      applyLocalCategory(dragged.aiId, dragged.sourceCategory)
      alert(`Category Move Failed: ${error?.message || 'Unknown error'}`)
    } finally {
      setAiMoving(dragged.aiId, false)
    }
  }, [applyLocalCategory, setAiMoving])

  const canDropOnCategory = useCallback(
    (targetCategory: string) => canMoveToCategory(draggingAI, targetCategory, movingAiIds),
    [draggingAI, movingAiIds]
  )

  const beginCardPointerDrag = useCallback((event: ReactPointerEvent<HTMLDivElement>, item: ExplorerItem) => {
    if (event.button !== 0) return
    if (movingAiIdsRef.current[item.aiId]) return

    const target = event.target as HTMLElement | null
    if (target?.closest('[data-no-card-drag="true"]')) return

    const payload: DraggingAI = {
      aiId: item.aiId,
      sourceCategory: item.category,
      name: String(item.ai.name || 'Unnamed AI'),
    }

    setDraggingAI(payload)
    setDropTargetCategory(null)
    dropTargetCategoryRef.current = null
    const nextPointerDrag: PointerDragState = {
      ...payload,
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      x: event.clientX,
      y: event.clientY,
      active: false,
    }
    pointerDragRef.current = nextPointerDrag
    setPointerDrag(nextPointerDrag)
    event.preventDefault()
  }, [])

  const activePointerId = pointerDrag?.pointerId ?? null

  useEffect(() => {
    if (activePointerId === null) return

    const applyPointerMove = (
      pointerId: number,
      clientX: number,
      clientY: number,
      target: EventTarget | null
    ): { dragged: DraggingAI; active: boolean; nextDropTarget: string | null } | null => {
      const current = pointerDragRef.current
      if (!current || pointerId !== current.pointerId) return null

      const distance = Math.hypot(clientX - current.startX, clientY - current.startY)
      const active = current.active || distance >= 6
      const dragged: DraggingAI = {
        aiId: current.aiId,
        sourceCategory: current.sourceCategory,
        name: current.name,
      }

      let nextDropTarget: string | null = null
      if (active) {
        const candidate = findDropCategoryFromPoint(clientX, clientY, target)
        if (candidate && canMoveToCategory(dragged, candidate, movingAiIdsRef.current)) {
          nextDropTarget = candidate
        }
      }

      if (dropTargetCategoryRef.current !== nextDropTarget) {
        dropTargetCategoryRef.current = nextDropTarget
        setDropTargetCategory(nextDropTarget)
      }

      if (current.x !== clientX || current.y !== clientY || current.active !== active) {
        const nextPointerDrag: PointerDragState = {
          ...current,
          x: clientX,
          y: clientY,
          active,
        }
        pointerDragRef.current = nextPointerDrag
        setPointerDrag((prev) => {
          if (!prev || prev.pointerId !== pointerId) return prev
          if (prev.x === clientX && prev.y === clientY && prev.active === active) return prev
          return nextPointerDrag
        })
      }

      return { dragged, active, nextDropTarget }
    }

    const flushPointerMove = () => {
      dragMoveFrameRef.current = null
      const pending = pendingPointerMoveRef.current
      pendingPointerMoveRef.current = null
      if (!pending) return
      applyPointerMove(pending.pointerId, pending.clientX, pending.clientY, pending.target)
    }

    const handlePointerMove = (event: globalThis.PointerEvent) => {
      const current = pointerDragRef.current
      if (!current || event.pointerId !== current.pointerId) return
      pendingPointerMoveRef.current = {
        pointerId: event.pointerId,
        clientX: event.clientX,
        clientY: event.clientY,
        target: event.target,
      }
      if (dragMoveFrameRef.current !== null) return
      // Batch drag hit-testing and state updates to one frame to avoid flooding layout work.
      dragMoveFrameRef.current = window.requestAnimationFrame(flushPointerMove)
    }

    const finishPointerDrag = (event: globalThis.PointerEvent) => {
      const current = pointerDragRef.current
      if (!current || event.pointerId !== current.pointerId) return

      const dragged: DraggingAI = {
        aiId: current.aiId,
        sourceCategory: current.sourceCategory,
        name: current.name,
      }
      if (dragMoveFrameRef.current !== null) {
        window.cancelAnimationFrame(dragMoveFrameRef.current)
        dragMoveFrameRef.current = null
      }
      pendingPointerMoveRef.current = null

      const finalMove = applyPointerMove(event.pointerId, event.clientX, event.clientY, event.target)
      const wasActive = finalMove?.active ?? current.active
      const targetCategory = finalMove?.nextDropTarget ?? dropTargetCategoryRef.current

      if (wasActive) {
        suppressCardClickRef.current = true
      }

      setPointerDrag(null)
      pointerDragRef.current = null
      setDraggingAI(null)
      setDropTargetCategory(null)
      dropTargetCategoryRef.current = null

      if (wasActive && targetCategory && canMoveToCategory(dragged, targetCategory, movingAiIdsRef.current)) {
        void moveAIToCategory(dragged, targetCategory)
      }
    }

    window.addEventListener('pointermove', handlePointerMove, { passive: true })
    window.addEventListener('pointerup', finishPointerDrag)
    window.addEventListener('pointercancel', finishPointerDrag)

    return () => {
      if (dragMoveFrameRef.current !== null) {
        window.cancelAnimationFrame(dragMoveFrameRef.current)
        dragMoveFrameRef.current = null
      }
      pendingPointerMoveRef.current = null
      window.removeEventListener('pointermove', handlePointerMove)
      window.removeEventListener('pointerup', finishPointerDrag)
      window.removeEventListener('pointercancel', finishPointerDrag)
    }
  }, [activePointerId, moveAIToCategory])

  const renderTreeNode = (node: CategoryTreeNode) => {
    const hasChildren = node.children.length > 0
    const isExpanded = expandedCategories[node.path] ?? true
    const isSelected = selectedCategory === node.path
    const isDropTarget = dropTargetCategory === node.path && canDropOnCategory(node.path)
    const nodeVisual = buildIntelligenceCategoryVisual(node.path)

    return (
      <div key={node.path} className="space-y-1">
        <div className="flex items-center gap-1" style={{ paddingLeft: `${node.depth * 10}px` }}>
          {hasChildren ? (
            <button
              onClick={() => toggleExpanded(node.path)}
              className="h-6 w-6 flex items-center justify-center rounded text-ide-muted hover:text-ide-text hover:bg-ide-elevated transition-colors"
              title={isExpanded ? t('aiExplorer.tree.collapse') : t('aiExplorer.tree.expand')}
        >
              {isExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
            </button>
          ) : (
            <span className="h-6 w-6 flex items-center justify-center">•</span>
          )}

          <button
            onClick={() => setSelectedCategory(node.path)}
            data-ai-drop-category={node.path}
            className={`flex-1 min-w-0 h-7 px-2 rounded-md border text-left transition-colors flex items-center justify-between gap-2 ${
              isSelected
                ? `${nodeVisual.chipBgClass} ${nodeVisual.chipBorderClass} border text-ide-text`
                : 'bg-ide-surface/40 border-ide-border text-ide-muted hover:text-ide-text hover:border-ide-accent/40'
            } ${isDropTarget ? 'ring-2 ring-ide-accent/40 border-ide-accent text-ide-text bg-ide-accent/10' : ''}`}
            title={node.path}
          >
            <span className={`h-2 w-2 rounded-full ${nodeVisual.stripeClass}`} />
            <span className="truncate text-xs">{node.label}</span>
            <span className="text-[10px] px-1.5 py-0.5 rounded border border-ide-border">
              {node.count}
            </span>
          </button>
        </div>

        {hasChildren && isExpanded ? <div>{node.children.map(renderTreeNode)}</div> : null}
      </div>
    )
  }

  return (
    <div className="modal-overlay-heavy modal-overlay-dialog modal-overlay-responsive z-modal">
      <div className="modal-surface-solid mx-2 w-full max-w-7xl h-[92vh] max-h-[calc(100vh-1rem)] flex flex-col overflow-hidden rounded-[28px] sm:mx-4 sm:h-[84vh] sm:rounded-2xl">
        <div className="surface-chrome-header surface-divider-bottom flex items-center justify-between px-4 py-3 sm:px-6 sm:py-4">
          <div className="flex items-center gap-3">
            <div className="w-8 h-8 rounded-lg flex items-center justify-center">
              <Bot size={18} className="text-ide-accent" />
            </div>
            <div>
              <h2 className="text-lg font-semibold text-ide-text">{t('aiExplorer.title')}</h2>
              <p className="text-xs text-ide-muted">{t('aiExplorer.subtitle')}</p>
            </div>
          </div>
          <button
            onClick={closeExploreAIModal}
            className="p-2 hover:bg-ide-elevated rounded-lg text-ide-muted hover:text-ide-text transition-colors"
          >
            <X size={20} />
          </button>
        </div>

        <div className="surface-chrome-header surface-divider-bottom px-4 py-3 sm:px-6 sm:py-4 flex flex-col items-stretch gap-3 sm:flex-row sm:items-center sm:gap-4">
          <div className="focus-owner-shell relative flex-1 min-w-0 rounded-lg bg-ide-elevated">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted" size={16} />
            <input
              type="text"
              placeholder={t('aiExplorer.searchPlaceholder')}
              className="focus-owner-input w-full pl-10 pr-4 py-2 text-sm text-ide-text placeholder:text-ide-muted"
              value={searchTerm}
              onChange={(event) => setSearchTerm(event.target.value)}
            />
          </div>
          <button
            onClick={handleCreate}
            className="btn-primary flex w-full items-center justify-center gap-2 px-4 py-2 rounded-lg sm:w-auto whitespace-nowrap"
          >
            <Plus size={16} />
            <span>{t('aiExplorer.actions.create')}</span>
          </button>
          <button
            onClick={() => {
              void fetchInstances({ force: true })
            }}
            className="h-9 w-9 rounded-lg border border-ide-border bg-ide-elevated text-ide-muted hover:text-ide-text hover:border-ide-accent/40 transition-colors flex items-center justify-center"
            title={t('aiExplorer.refreshTitle')}
            disabled={loading || refreshing}
          >
            <RefreshCw size={14} className={refreshing ? 'animate-spin' : ''} />
          </button>
        </div>

        <div className="flex-1 min-h-0 flex flex-col lg:flex-row">
          <aside className="max-h-[32vh] overflow-y-auto border-b border-ide-border p-4 custom-scrollbar lg:max-h-none lg:w-[320px] lg:border-b-0 lg:border-r">
            <div className="flex items-center justify-between mb-3">
            <div className="flex items-center gap-2">
                <FolderTree size={14} className="text-ide-accent" />
                <h3 className="text-sm font-semibold text-ide-text">{t('aiExplorer.categoryTree')}</h3>
              </div>
              <span className="text-[10px] text-ide-muted">
                {categoryPathSet.size + 1}
              </span>
            </div>

            <div className="space-y-2">
              <button
                onClick={() => setSelectedCategory(ALL_CATEGORY_FILTER)}
                className={`w-full h-8 px-2 rounded-md border text-left transition-colors flex items-center justify-between gap-2 ${
                  selectedCategory === ALL_CATEGORY_FILTER
                    ? `${buildIntelligenceCategoryVisual('all').chipBgClass} ${buildIntelligenceCategoryVisual('all').chipBorderClass} border ${buildIntelligenceCategoryVisual('all').chipTextClass}`
                    : 'bg-ide-surface/40 border-ide-border text-ide-muted hover:text-ide-text hover:border-ide-accent/40'
                }`}
              >
                <span className="text-xs">{t('aiExplorer.filters.allCategories')}</span>
                <span className="text-[10px] px-1.5 py-0.5 rounded border border-ide-border">
                  {explorerItems.length}
                </span>
              </button>

              <button
                onClick={() => setSelectedCategory(INTELLIGENCE_CATEGORY.UNCATEGORIZED)}
                data-ai-drop-category={INTELLIGENCE_CATEGORY.UNCATEGORIZED}
                className={`w-full h-8 px-2 rounded-md border text-left transition-colors flex items-center justify-between gap-2 ${
                  selectedCategory === INTELLIGENCE_CATEGORY.UNCATEGORIZED
                    ? `${buildIntelligenceCategoryVisual(INTELLIGENCE_CATEGORY.UNCATEGORIZED).chipBgClass} ${buildIntelligenceCategoryVisual(INTELLIGENCE_CATEGORY.UNCATEGORIZED).chipBorderClass} border ${buildIntelligenceCategoryVisual(INTELLIGENCE_CATEGORY.UNCATEGORIZED).chipTextClass}`
                    : 'bg-ide-surface/40 border-ide-border text-ide-muted hover:text-ide-text hover:border-ide-accent/40'
                } ${
                  dropTargetCategory === INTELLIGENCE_CATEGORY.UNCATEGORIZED && canDropOnCategory(INTELLIGENCE_CATEGORY.UNCATEGORIZED)
                    ? 'ring-2 ring-ide-accent/40 border-ide-accent text-ide-text bg-ide-accent/10'
                    : ''
                }`}
              >
                <span className="text-xs">{t('aiExplorer.filters.uncategorized')}</span>
                <span className="text-[10px] px-1.5 py-0.5 rounded border border-ide-border">
                  {uncategorizedCount}
                </span>
              </button>
            </div>

            <div className="mt-4 pt-3 border-t border-ide-border space-y-1.5">
              {categoryTree.length > 0 ? (
                categoryTree.map(renderTreeNode)
              ) : (
                <div className="text-xs text-ide-muted px-2 py-3">
                  {t('aiExplorer.filters.noCategoryNodes')}
                </div>
              )}
            </div>
          </aside>

          <main className="flex-1 min-h-0 overflow-y-auto bg-ide-bg p-4 sm:p-6 custom-scrollbar">
            {loading ? (
              <div className="flex flex-col items-center justify-center h-full text-ide-muted">
                <div className="animate-spin w-8 h-8 border-2 border-ide-accent border-t-transparent rounded-full mb-4"></div>
                {t('aiExplorer.loading')}
              </div>
            ) : (
              <div className="space-y-8">
                <div className="flex items-center justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <Tag size={14} className="text-ide-accent" />
                      <h3 className="text-sm font-semibold text-ide-text truncate">{selectedCategoryLabel}</h3>
                    </div>
                    <p className="text-[11px] text-ide-muted mt-1">
                      {t('aiExplorer.stats.showing', {
                        filtered: filteredItems.length,
                        sections: groupedSections.length,
                      })}
                    </p>
                  </div>
                  {selectedCategory !== ALL_CATEGORY_FILTER ? (
                    <code className="text-[10px] px-2 py-1 rounded border border-ide-border text-ide-muted">
                      {selectedCategory}
                    </code>
                  ) : null}
                </div>

                <button
                  onClick={handleCreate}
                  className="group w-full flex items-center justify-center gap-3 px-4 py-2 rounded-xl border border-ide-border/60 transition-all duration-300"
                >
                  <div className="w-9 h-9 rounded-lg bg-ide-elevated flex items-center justify-center transition-colors">
                    <Plus size={18} className="text-ide-muted group-hover:text-ide-accent transition-colors" />
                  </div>
                  <span className="font-medium text-sm text-ide-text group-hover:text-ide-accent transition-colors">
                    {t('aiExplorer.actions.createNew')}
                  </span>
                </button>

                {groupedSections.map((section) => (
                  <section key={section.category} className="space-y-3">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2">
                        <span className={`h-5 w-1.5 rounded-full ${section.visual.stripeClass}`} />
                        <FolderTree size={14} className={section.visual.iconTextClass} />
                        <h4 className="text-sm font-semibold text-ide-text">{section.label}</h4>
                        <span className={`px-2 py-0.5 rounded-full text-[10px] ${section.visual.chipBgClass} border ${section.visual.chipBorderClass} ${section.visual.chipTextClass}`}>
                          {section.items.length}
                        </span>
                      </div>
                      <code className="text-[10px] px-2 py-1 rounded border border-ide-border text-ide-muted">
                        {section.category}
                      </code>
                    </div>

                    <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
                      {section.items.map((item) => {
                        const { ai, aiId } = item
                        const showCategoryBadge = selectedCategory === ALL_CATEGORY_FILTER

                        return (
                          <div
                            key={aiId}
                            onClick={() => {
                              if (suppressCardClickRef.current) {
                                suppressCardClickRef.current = false
                                return
                              }
                              void handleSelect(ai)
                            }}
                            onPointerDown={(event) => beginCardPointerDrag(event, item)}
                            className={`relative group rounded-2xl border border-ide-border/60 bg-ide-surface/40 p-5 py-4 transition-colors duration-200 cursor-pointer flex flex-col items-center text-center overflow-hidden select-none ${section.visual.hoverRingClass} hover:border-ide-accent/35 hover:bg-ide-surface/55 ${
                              draggingAI?.aiId === aiId ? 'opacity-45 scale-[0.98]' : ''
                            } ${
                              movingAiIds[aiId] ? 'cursor-progress opacity-70' : ''
                            }`}
                          >
                            <span className={`absolute inset-x-0 top-0 h-1 ${section.visual.stripeClass} opacity-65`} />

                            <div
                              data-no-card-drag="true"
                              className="absolute top-2 right-2 opacity-0 group-hover:opacity-100 transition-all duration-200 transform translate-y-1 group-hover:translate-y-0 flex gap-1 z-20"
                            >
                              <button
                                data-no-card-drag="true"
                                onClick={(event) => handleEdit(event, aiId)}
                                className="p-1.5 hover:bg-ide-accent hover:text-white rounded-md text-ide-muted border border-ide-border/50 transition-colors"
                                title={t('common.edit')}
                              >
                                <Edit size={13} />
                              </button>
                              <button
                                data-no-card-drag="true"
                                onClick={(event) => handleDelete(event, aiId)}
                                className="p-1.5 hover:bg-red-500 hover:text-white rounded-md text-ide-muted border border-ide-border/50 transition-colors"
                                title={t('common.delete')}
                              >
                                <Trash2 size={13} />
                              </button>
                            </div>

                            <div className="w-16 h-16 mb-3 mt-1 relative">
                              <div
                                className={`relative z-10 flex h-full w-full items-center justify-center overflow-visible rounded-full bg-ide-elevated/90 ring-1 ${section.visual.chipBorderClass}`}
                              >
                                <AIIdentityAvatar
                                  ai={ai}
                                  alt={ai.name}
                                  size={64}
                                />
                              </div>
                            </div>

                            <h3 className="font-semibold text-[15px] leading-tight text-ide-text tracking-tight mb-1 line-clamp-1 transition-colors">
                              {ai.name}
                            </h3>
                            <p className="text-[11px] line-clamp-2 min-h-[2.2em] mb-3 font-normal leading-relaxed px-1.5">
                              {ai.description || t('aiExplorer.card.noDescription')}
                            </p>

                            {showCategoryBadge ? (
                              <div className="w-full mb-3 flex justify-center">
                                <span
                                  className={`px-2 py-1 rounded-md text-[10px] ${section.visual.chipBgClass} border ${section.visual.chipBorderClass} ${section.visual.chipTextClass}`}
                                  title={item.category}
                                >
                                  {formatIntelligenceCategoryLabel(item.category)}
                                </span>
                              </div>
                            ) : null}

                            <div className="mt-auto w-full pt-3 border-t border-ide-border/40 flex items-center justify-between text-[11px] font-medium transition-colors">
                              <div className="flex items-center gap-1.5">
                                <div className={`p-1 rounded ${section.visual.iconBgClass}`}>
                                  <GitBranch size={10} className="" />
                                </div>
                                <span>{t('aiExplorer.card.graph')}</span>
                              </div>
                              <div className="flex items-center gap-1.5">
                                <CalendarDays size={11} className="" />
                                <span>{toDisplayDate(ai.updated_at)}</span>
                              </div>
                            </div>
                          </div>
                        )
                      })}
                    </div>
                  </section>
                ))}

                {groupedSections.length === 0 ? (
                  <div className="py-14 text-center border border-dashed border-ide-border rounded-xl text-ide-muted">
                    {explorerItems.length === 0
                      ? t('aiExplorer.empty.noInstances')
                      : t('aiExplorer.empty.noResult', {
                        searchSuffix: normalizedSearchTerm ? ` ("${searchTerm}")` : '',
                      })}
                  </div>
                ) : null}
              </div>
            )}
          </main>
        </div>
      </div>
      {pointerDrag?.active ? (
        <div
          className="fixed z-[1200] pointer-events-none rounded-md border border-ide-accent/40 px-2.5 py-1.5 text-xs text-ide-text"
          style={{ left: pointerDrag.x + 14, top: pointerDrag.y + 14 }}
        >
          {pointerDrag.name}
        </div>
      ) : null}
    </div>
  )
}

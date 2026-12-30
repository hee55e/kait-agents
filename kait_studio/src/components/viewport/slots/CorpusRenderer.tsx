/**
 * CorpusRenderer - Knowledge Graph Visualization
 *
 * Features:
 * - Interactive Force-Directed Graph for Knowledge Nodes
 * - Mode Switching (Graph / List / Document)
 * - Search & Filter
 * - Node Details Panel
 * - Theme-aware styling
 */
import { useState, useEffect, memo, useCallback, useRef, useMemo } from 'react'
import { shallow } from 'zustand/shallow'
import { Loader2 } from 'lucide-react'
import apiClient, { type SSEEvent } from '../../../api/client'
import { schedulePostPaintIdle } from '../../../utils/postPaintIdle'
import { loadAIInstancesCached } from '../../../resources/aiCatalogResource'
import { loadProcessorsCached } from '../../../resources/processorDiscoveryResource'
import useStore from '../../../stores/useStore'
import {
    buildCanvasBindingSignature,
    resolveAuthUserProfileId,
    resolveCanvasOwnerProfileId,
    withCanvasViewportBindingConfig,
} from '../canvasBinding'
import { useViewportLocalBinding } from '../ViewportLocalProvider'

import {
    createViewportSessionAuthoritySnapshot,
    resolveViewportSessionAuthoritySnapshot,
    type ViewportSessionAuthoritySnapshot,
} from '../viewportSessionAuthority'

// Sub-components
import { CorpusDashboard, CorpusWorkspace } from './corpus'
import { buildCorpusDashboardInventory, mergeCorpusDashboardInventories } from './corpus/dashboardLenses'

import type { ViewportInstance } from '../../../stores/viewportStore'

interface CorpusViewportState {
    query?: string
    view_mode?: 'graph' | 'list' | 'document' | 'dashboard'
    selected_node_id?: string
    processor_id?: string
    focus_path?: string
    dashboard_inventory?: {
        lenses?: any[]
        linked_processors_by_lens_id?: Record<string, any[]>
        linkedProcessorsByLensId?: Record<string, any[]>
    }
    corpora?: Array<{
        id: string
        name: string
        description?: string
        updated_at?: string
        category?: string
    }>
    [key: string]: any
}

interface CorpusRendererProps {
    instance: ViewportInstance
    canvasNodeId?: string
    canvasBindMode?: 'global' | 'pinned'
    canvasTargetAiId?: string
    canvasTargetAiName?: string
}

interface DashboardFallbackState {
    aiInstances: any[] | null
    processors: any[] | null
    filters: any[] | null
}

const EMPTY_DASHBOARD_ITEMS: any[] = []

function normalizeText(value: unknown): string {
    return typeof value === 'string' ? value.trim() : ''
}

function readAiInstanceId(value: unknown): string {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return ''
    const record = value as Record<string, unknown>
    return normalizeText(record.ai_instance_id) || normalizeText(record.id)
}

type CorpusListItem = {
    id: string
    name: string
    description?: string
    updated_at?: string
    category?: string
}

interface MirroredCorpusViewportState {
    view_mode?: CorpusViewportState['view_mode']
    processor_id?: string
    processor_name?: string
    corpus_name?: string
    focus_path?: string
    corpora: CorpusListItem[]
}

function normalizeDashboardInventory(raw: unknown): { lenses: any[]; linkedProcessorsByLensId: Record<string, any[]> } | null {
    if (!raw || typeof raw !== 'object') return null
    const record = raw as Record<string, unknown>
    const lenses = Array.isArray(record.lenses) ? record.lenses : []
    const linkedProcessorsByLensId = (
        record.linkedProcessorsByLensId && typeof record.linkedProcessorsByLensId === 'object'
            ? record.linkedProcessorsByLensId
            : (record.linked_processors_by_lens_id && typeof record.linked_processors_by_lens_id === 'object'
                ? record.linked_processors_by_lens_id
                : null)
    ) as Record<string, any[]> | null

    if (!Array.isArray(lenses) || !linkedProcessorsByLensId) return null
    return {
        lenses,
        linkedProcessorsByLensId,
    }
}

function normalizeCorpusViewportState(
    value: Partial<CorpusViewportState> | null | undefined
): CorpusViewportState {
    if (!value || typeof value !== 'object') return {}

    const next: CorpusViewportState = { ...value }
    if (next.view_mode === 'dashboard') {
        delete next.processor_id
        delete next.selected_node_id
        if (!next.corpus_path_reference) {
            delete next.focus_path
        }
        delete next.processor_name
        delete next.corpus_name
    }
    return next
}

function normalizeCorporaList(value: unknown): CorpusListItem[] | null {
    if (!Array.isArray(value)) return null
    return value.flatMap((item): CorpusListItem[] => {
        if (!item || typeof item !== 'object') return []

        const id = typeof (item as { id?: unknown }).id === 'string'
            ? (item as { id: string }).id.trim()
            : ''
        const name = typeof (item as { name?: unknown }).name === 'string'
            ? (item as { name: string }).name.trim()
            : ''

        if (!id || !name) return []

        const description = typeof (item as { description?: unknown }).description === 'string'
            ? (item as { description: string }).description.trim()
            : ''
        const updatedAt = typeof (item as { updated_at?: unknown }).updated_at === 'string'
            ? (item as { updated_at: string }).updated_at.trim()
            : ''
        const category = typeof (item as { category?: unknown }).category === 'string'
            ? (item as { category: string }).category.trim()
            : ''

        return [{
            id,
            name,
            description: description || undefined,
            updated_at: updatedAt || undefined,
            category: category || undefined,
        }]
    })
}

function buildCorporaSignature(value: CorpusListItem[]): string {
    return value.map((item) => (
        `${item.id}:${item.name}:${item.description ?? ''}:${item.updated_at ?? ''}:${item.category ?? ''}`
    )).join('|')
}

function buildMirroredCorpusViewportState(
    value: Partial<CorpusViewportState> | null | undefined,
    corpora: CorpusListItem[]
): MirroredCorpusViewportState {
    const isDashboard = value?.view_mode === 'dashboard'
    const processorId = !isDashboard && typeof value?.processor_id === 'string' ? value.processor_id : ''
    const matched = processorId
        ? corpora.find((item) => item?.id === processorId)
        : null
    const matchedName = matched && typeof matched.name === 'string' ? matched.name : undefined

    return {
        view_mode: typeof value?.view_mode === 'string' ? value.view_mode : undefined,
        processor_id: processorId || undefined,
        processor_name: matchedName,
        corpus_name: matchedName,
        focus_path: !isDashboard && typeof value?.focus_path === 'string' ? value.focus_path : undefined,
        corpora,
    }
}

function buildMirroredCorpusViewportSignature(value: MirroredCorpusViewportState): string {
    return [
        value.view_mode ?? '',
        value.processor_id ?? '',
        value.processor_name ?? '',
        value.focus_path ?? '',
        buildCorporaSignature(value.corpora),
    ].join('::')
}

function isCorpusListItemEqual(left: CorpusListItem, right: CorpusListItem): boolean {
    return left.id === right.id
        && left.name === right.name
        && left.description === right.description
        && left.updated_at === right.updated_at
        && left.category === right.category
}

function areCorpusListsEqual(left: CorpusListItem[], right: CorpusListItem[]): boolean {
    if (left.length !== right.length) return false
    for (let index = 0; index < left.length; index += 1) {
        const leftItem = left[index]
        const rightItem = right[index]
        if (!leftItem || !rightItem || !isCorpusListItemEqual(leftItem, rightItem)) {
            return false
        }
    }
    return true
}

function areCorporaStateValuesEqual(left: unknown, right: unknown): boolean {
    const leftItems = normalizeCorporaList(left)
    const rightItems = normalizeCorporaList(right)
    if (!leftItems || !rightItems) return Object.is(left, right)
    return areCorpusListsEqual(leftItems, rightItems)
}

function areDashboardInventoryStateValuesEqual(left: unknown, right: unknown): boolean {
    if (Object.is(left, right)) return true

    const leftInventory = normalizeDashboardInventory(left)
    const rightInventory = normalizeDashboardInventory(right)
    if (!leftInventory || !rightInventory) return false

    try {
        return JSON.stringify(leftInventory) === JSON.stringify(rightInventory)
    } catch {
        return false
    }
}

function isCorpusViewportPatchValueEqual(
    key: string,
    currentValue: unknown,
    nextValue: unknown
): boolean {
    if (key === 'corpora') return areCorporaStateValuesEqual(currentValue, nextValue)
    if (key === 'dashboard_inventory') {
        return areDashboardInventoryStateValuesEqual(currentValue, nextValue)
    }
    return Object.is(currentValue, nextValue)
}

function mergeCorpusViewportStatePatch(
    current: CorpusViewportState,
    patch: CorpusViewportState
): CorpusViewportState {
    for (const [key, nextValue] of Object.entries(patch)) {
        if (!isCorpusViewportPatchValueEqual(key, current[key], nextValue)) {
            return { ...current, ...patch }
        }
    }
    return current
}

function buildMirroredCorpusViewportPatch(
    current: MirroredCorpusViewportState,
    next: MirroredCorpusViewportState
): Partial<MirroredCorpusViewportState> | null {
    const patch: Partial<MirroredCorpusViewportState> = {}

    if (current.view_mode !== next.view_mode) {
        patch.view_mode = next.view_mode
    }
    if (current.processor_id !== next.processor_id) {
        patch.processor_id = next.processor_id
    }
    if (current.processor_name !== next.processor_name) {
        patch.processor_name = next.processor_name
    }
    if (current.corpus_name !== next.corpus_name) {
        patch.corpus_name = next.corpus_name
    }
    if (current.focus_path !== next.focus_path) {
        patch.focus_path = next.focus_path
    }
    if (!areCorpusListsEqual(current.corpora, next.corpora)) {
        patch.corpora = next.corpora
    }

    return Object.keys(patch).length > 0 ? patch : null
}

function getErrorMessage(error: unknown): string {
    if (error instanceof Error && typeof error.message === 'string' && error.message.trim()) {
        return error.message
    }

    const axiosMessage = (error as any)?.response?.data?.detail
    if (typeof axiosMessage === 'string' && axiosMessage.trim()) {
        return axiosMessage
    }

    return String(error || 'Unknown error')
}

function isViewportSessionNotFoundError(error: unknown): boolean {
    const status = Number((error as any)?.response?.status || 0)
    if (status === 404) return true

    const message = getErrorMessage(error).trim().toLowerCase()
    return message.includes('404') && message.includes('session not found')
}

function CorpusRenderer({
    instance,
    canvasNodeId,
    canvasBindMode,
    canvasTargetAiId,
    canvasTargetAiName,
}: CorpusRendererProps) {
    // Check if instance has data already
    const initialData = normalizeCorpusViewportState(instance.state as unknown as CorpusViewportState)
    const initialProcessorId = typeof initialData?.processor_id === 'string' ? initialData.processor_id : ''
    const initialNodeId = typeof initialData?.selected_node_id === 'string' ? initialData.selected_node_id : ''
    const initialQuery = typeof initialData?.query === 'string' ? initialData.query : ''
    const initialFocusPath = typeof initialData?.focus_path === 'string' ? initialData.focus_path : ''
    const initialCorpora = normalizeCorporaList(initialData?.corpora) ?? []

    // Manual State Management for responsiveness
    // Merge props state with streamed/fetched state
    const [localState, setLocalState] = useState<CorpusViewportState>(initialData || {})
    const [streamError, setStreamError] = useState<Error | null>(null)

    // Store separate local view for immediate interactions
    const [localCorpora, setLocalCorpora] = useState<CorpusListItem[]>(initialCorpora)
    const [isRefreshing, setIsRefreshing] = useState(false)
    const [isCreating, setIsCreating] = useState(false)
    const [updatingCorpusId, setUpdatingCorpusId] = useState<string | null>(null)
    const [deletingCorpusId, setDeletingCorpusId] = useState<string | null>(null)
    const [createError, setCreateError] = useState<string | null>(null)
    const [sessionError, setSessionError] = useState<string | null>(null)
    const [actionNotice, setActionNotice] = useState<string | null>(null)
    const [sessionInfoResolved, setSessionInfoResolved] = useState(false)
    const [activeSessionId, setActiveSessionId] = useState<string | null>(instance.sessionId || null)
    const activeSessionIdRef = useRef<string | null>(instance.sessionId || null)

    const sessionAuthorityByIdRef = useRef<Map<string, ViewportSessionAuthoritySnapshot>>(new Map())
    const lastPropSessionIdRef = useRef<string | null>(instance.sessionId || null)
    const sessionBootstrapPromiseRef = useRef<Promise<string | null> | null>(null)
    const sessionRecoveryPromiseRef = useRef<Promise<string | null> | null>(null)
    const [dashboardFallback, setDashboardFallback] = useState<DashboardFallbackState>({
        aiInstances: null,
        processors: null,
        filters: null,
    })
    const openTargetSyncKeyRef = useRef<string | null>(null)
    const openTargetRetryCountRef = useRef<number>(0)
    const openTargetBootstrapUntilRef = useRef<number>(0)
    const bindingSignatureRef = useRef<string | null>(null)
    const mirroredViewportPendingSignatureRef = useRef<string | null>(null)
    const mirroredViewportWriteTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)
    const dashboardLockRef = useRef(false)
    const dashboardRefreshCleanupRef = useRef<(() => void) | null>(null)
    const cancelScheduledDashboardRefresh = useCallback(() => {
        if (!dashboardRefreshCleanupRef.current) return
        dashboardRefreshCleanupRef.current()
        dashboardRefreshCleanupRef.current = null
    }, [])
    const localBinding = useViewportLocalBinding()
    const effectiveCanvasBindMode = canvasBindMode ?? localBinding.bindMode
    const effectiveCanvasTargetAiId = canvasTargetAiId || localBinding.aiId
    const effectiveCanvasTargetAiName = canvasTargetAiName || localBinding.aiName
    const effectiveCanvasNodeId = canvasNodeId || localBinding.canvasNodeId
    const {
        updateViewportSession,
        updateViewportState,
        auth,
        aiInstances: storeAiInstances,
        processors: storeProcessors,
        filters: storeFilters,
        currentAI,
    } = useStore((state: any) => ({
        updateViewportSession: state.updateViewportSession,
        updateViewportState: state.updateViewportState,
        auth: state.auth,
        aiInstances: state.aiInstances,
        processors: state.processors,
        filters: state.filters,
        currentAI: state.currentAI,
    }), shallow) as any
    const fallbackOwnerProfileId = resolveAuthUserProfileId(auth?.user)
    const ownerProfileId = resolveCanvasOwnerProfileId({
        canvasNodeId: effectiveCanvasNodeId,
        canvasBindMode: effectiveCanvasBindMode,
        canvasTargetAiId: effectiveCanvasTargetAiId,
        fallbackOwnerProfileId,
    })
    const bindingSignature = buildCanvasBindingSignature({
        canvasNodeId: effectiveCanvasNodeId,
        canvasBindMode: effectiveCanvasBindMode,
        canvasTargetAiId: effectiveCanvasTargetAiId,
        fallbackOwnerProfileId,
    })
    const rememberSessionAuthority = useCallback((
        sessionId: string | null | undefined,
        snapshot: ViewportSessionAuthoritySnapshot,
    ) => {
        const normalizedSessionId = typeof sessionId === 'string' ? sessionId.trim() : ''
        if (!normalizedSessionId) return
        sessionAuthorityByIdRef.current.set(normalizedSessionId, snapshot)
    }, [])
    const getSessionAuthority = useCallback((
        sessionId: string | null | undefined,
        fallback?: ViewportSessionAuthoritySnapshot,
    ): ViewportSessionAuthoritySnapshot => {
        const normalizedSessionId = typeof sessionId === 'string' ? sessionId.trim() : ''
        return (normalizedSessionId && sessionAuthorityByIdRef.current.get(normalizedSessionId))
            || fallback
            || createViewportSessionAuthoritySnapshot()
    }, [])
    const syncSessionBinding = useCallback((
        nextSessionId: string | null,
        authoritySnapshot?: ViewportSessionAuthoritySnapshot,
    ) => {
        activeSessionIdRef.current = nextSessionId
        if (nextSessionId && authoritySnapshot) {
            rememberSessionAuthority(nextSessionId, authoritySnapshot)
        }
        setActiveSessionId(nextSessionId)
        updateViewportSession(instance.id, nextSessionId)
    }, [instance.id, rememberSessionAuthority, updateViewportSession])

    useEffect(() => {
        const propSessionId = typeof instance.sessionId === 'string' ? instance.sessionId : null
        if (lastPropSessionIdRef.current === propSessionId) return
        lastPropSessionIdRef.current = propSessionId
        activeSessionIdRef.current = propSessionId
        if (propSessionId) {
            rememberSessionAuthority(
                propSessionId,
                createViewportSessionAuthoritySnapshot(ownerProfileId, effectiveCanvasTargetAiId),
            )
        }
        cancelScheduledDashboardRefresh()
        setActiveSessionId(propSessionId)
    }, [
        cancelScheduledDashboardRefresh,
        effectiveCanvasTargetAiId,
        instance.sessionId,
        ownerProfileId,
        rememberSessionAuthority,
    ])

    const backendDashboardInventory = useMemo(
        () => normalizeDashboardInventory(localState?.dashboard_inventory),
        [localState?.dashboard_inventory]
    )
    const hasStoreAiInstances = Array.isArray(storeAiInstances) && storeAiInstances.length > 0
    const hasStoreProcessors = Array.isArray(storeProcessors) && storeProcessors.length > 0
    const hasStoreFilters = Array.isArray(storeFilters) && storeFilters.length > 0
    const dashboardAiInstances = hasStoreAiInstances
        ? storeAiInstances
        : (dashboardFallback.aiInstances ?? EMPTY_DASHBOARD_ITEMS)
    const dashboardProcessors = hasStoreProcessors
        ? storeProcessors
        : (dashboardFallback.processors ?? EMPTY_DASHBOARD_ITEMS)
    const dashboardFilters = hasStoreFilters
        ? storeFilters
        : (dashboardFallback.filters ?? EMPTY_DASHBOARD_ITEMS)
    const needsAiFallback = !hasStoreAiInstances && dashboardFallback.aiInstances === null
    const needsProcessorFallback = !hasStoreProcessors && dashboardFallback.processors === null
    const needsFilterFallback = !hasStoreFilters && dashboardFallback.filters === null

    useEffect(() => {
        if (backendDashboardInventory) return
        if (activeSessionId && !sessionInfoResolved) return
        if (!needsAiFallback && !needsProcessorFallback && !needsFilterFallback) return
        let disposed = false

        Promise.all([
            needsAiFallback ? loadAIInstancesCached().catch(() => []) : Promise.resolve(null),
            needsProcessorFallback ? loadProcessorsCached().catch(() => []) : Promise.resolve(null),
            needsFilterFallback ? apiClient.listFilters().catch(() => []) : Promise.resolve(null),
        ])
            .then(([aiItems, processorItems, filterItems]) => {
                if (disposed) return
                setDashboardFallback((prev) => {
                    const next: DashboardFallbackState = {
                        aiInstances: needsAiFallback
                            ? (Array.isArray(aiItems) ? aiItems : [])
                            : prev.aiInstances,
                        processors: needsProcessorFallback
                            ? (Array.isArray(processorItems) ? processorItems : [])
                            : prev.processors,
                        filters: needsFilterFallback
                            ? (Array.isArray(filterItems) ? filterItems : [])
                            : prev.filters,
                    }
                    return (
                        Object.is(prev.aiInstances, next.aiInstances)
                        && Object.is(prev.processors, next.processors)
                        && Object.is(prev.filters, next.filters)
                    )
                        ? prev
                        : next
                })
            })
            .catch(() => {
                // ignore optional dashboard hydration failure
            })

        return () => {
            disposed = true
        }
    }, [
        backendDashboardInventory,
        activeSessionId,
        needsAiFallback,
        needsFilterFallback,
        needsProcessorFallback,
        sessionInfoResolved,
    ])

    const scopedCurrentAIId = normalizeText(effectiveCanvasTargetAiId)
    const globalCurrentAIId = readAiInstanceId(currentAI)
    const dashboardCurrentAIId = scopedCurrentAIId || globalCurrentAIId || null

    const dashboardAiInventory = useMemo(() => {
        const entries = Array.isArray(dashboardAiInstances) ? dashboardAiInstances : []
        const map = new Map<string, any>()

        for (const item of entries) {
            const aiId = readAiInstanceId(item)
            if (!aiId || map.has(aiId)) continue
            map.set(aiId, item)
        }

        if (globalCurrentAIId && (!scopedCurrentAIId || globalCurrentAIId === scopedCurrentAIId)) {
            map.set(globalCurrentAIId, {
                ...map.get(globalCurrentAIId),
                ...currentAI,
                ai_instance_id: globalCurrentAIId,
            })
        }

        if (scopedCurrentAIId) {
            const existing = map.get(scopedCurrentAIId) || {}
            const scopedName = normalizeText(effectiveCanvasTargetAiName)
            const matchingCurrentAI = globalCurrentAIId === scopedCurrentAIId && currentAI && typeof currentAI === 'object'
                ? currentAI
                : {}
            map.set(scopedCurrentAIId, {
                ...existing,
                ...matchingCurrentAI,
                ai_instance_id: scopedCurrentAIId,
                ...(scopedName ? { name: scopedName } : {}),
            })
        }

        return Array.from(map.values())
    }, [
        currentAI,
        dashboardAiInstances,
        effectiveCanvasTargetAiName,
        globalCurrentAIId,
        scopedCurrentAIId,
    ])

    const dashboardInventory = useMemo(() => {
        const frontendDashboardInventory = buildCorpusDashboardInventory({
            corpora: localCorpora,
            processors: dashboardProcessors,
            filters: dashboardFilters,
            aiInstances: dashboardAiInventory,
            authUser: auth?.user,
            currentAIId: dashboardCurrentAIId,
        })

        return mergeCorpusDashboardInventories({
            backendInventory: backendDashboardInventory,
            frontendInventory: frontendDashboardInventory,
            currentAIId: dashboardCurrentAIId,
        })
    }, [
        auth?.user,
        backendDashboardInventory,
        dashboardAiInventory,
        dashboardCurrentAIId,
        dashboardFilters,
        dashboardProcessors,
        localCorpora,
    ])
    const mirroredViewportState = useMemo(() => {
        return buildMirroredCorpusViewportState(
            normalizeCorpusViewportState(instance.state as unknown as CorpusViewportState),
            normalizeCorporaList((instance.state as Record<string, unknown> | undefined)?.corpora) ?? []
        )
    }, [instance.state])
    const mirroredViewportStateSignature = useMemo(() => {
        return buildMirroredCorpusViewportSignature(mirroredViewportState)
    }, [mirroredViewportState])
    const localMirroredViewportState = useMemo(() => {
        return buildMirroredCorpusViewportState(localState, localCorpora)
    }, [localState, localCorpora])
    const localMirroredViewportSignature = useMemo(() => {
        return buildMirroredCorpusViewportSignature(localMirroredViewportState)
    }, [localMirroredViewportState])
    const mirroredViewportPatch = useMemo(() => {
        return buildMirroredCorpusViewportPatch(mirroredViewportState, localMirroredViewportState)
    }, [localMirroredViewportState, mirroredViewportState])
    const applyCorporaList = useCallback((value: unknown) => {
        const next = normalizeCorporaList(value)
        if (!next) return
        const nextSignature = buildCorporaSignature(next)
        setLocalCorpora((prev) => (buildCorporaSignature(prev) === nextSignature ? prev : next))
        setLocalState((prev) => {
            const current = normalizeCorporaList(prev.corpora) ?? []
            return buildCorporaSignature(current) === nextSignature
                ? prev
                : { ...prev, corpora: next }
        })
    }, [])

    // --- Session & Stream Management (Inlined for Control) ---
    const fetchCorporaList = useCallback(async (sessId: string) => {
        setIsRefreshing(true)
        try {
            const res = await apiClient.viewportAction(sessId, 'list_corpora', {}, ownerProfileId) as any
            const corporaList = res.result?.corpora || res.corpora
            const dashboardInventory = res.result?.dashboard_inventory || res.dashboard_inventory
            applyCorporaList(corporaList)
            if (dashboardInventory) {
                setLocalState((prev) => mergeCorpusViewportStatePatch(prev, {
                    dashboard_inventory: dashboardInventory,
                }))
            }
        } catch (e) {
            console.warn("[CorpusRenderer] Fetch failed:", e)
        } finally {
            setIsRefreshing(false)
        }
    }, [applyCorporaList, ownerProfileId])

    const scheduleDashboardRefresh = useCallback((sessId: string) => {
        cancelScheduledDashboardRefresh()
        dashboardRefreshCleanupRef.current = schedulePostPaintIdle(() => {
            dashboardRefreshCleanupRef.current = null
            if (activeSessionIdRef.current !== sessId) return
            void fetchCorporaList(sessId)
        })
    }, [cancelScheduledDashboardRefresh, fetchCorporaList])

    useEffect(() => {
        return () => {
            cancelScheduledDashboardRefresh()
        }
    }, [cancelScheduledDashboardRefresh])

    const disableOpenTargetBootstrap = useCallback(() => {
        openTargetSyncKeyRef.current = null
        openTargetRetryCountRef.current = 0
        openTargetBootstrapUntilRef.current = 0
    }, [])

    const clearDashboardLock = useCallback(() => {
        dashboardLockRef.current = false
    }, [])

    const lockDashboardView = useCallback(() => {
        dashboardLockRef.current = true
    }, [])

    const normalizePassiveViewportState = useCallback((
        value: Partial<CorpusViewportState> | null | undefined
    ): CorpusViewportState => {
        const normalized = normalizeCorpusViewportState(value)
        if (!dashboardLockRef.current) return normalized

        const nextProcessorId = typeof normalized.processor_id === 'string'
            ? normalized.processor_id.trim()
            : ''
        const nextViewMode = typeof normalized.view_mode === 'string'
            ? normalized.view_mode
            : undefined
        const reopensWorkspace = nextViewMode === 'dashboard'
            ? false
            : Boolean(nextProcessorId || nextViewMode)

        if (!reopensWorkspace) return normalized

        return normalizeCorpusViewportState({
            ...normalized,
            view_mode: 'dashboard',
            processor_id: undefined,
            selected_node_id: undefined,
            focus_path: normalized.corpus_path_reference ? normalized.focus_path : undefined,
            processor_name: undefined,
            corpus_name: undefined,
        })
    }, [])

    const mergePassiveViewportState = useCallback((
        value: Partial<CorpusViewportState> | null | undefined
    ) => {
        const next = normalizePassiveViewportState(value)
        if (Object.keys(next).length === 0) return
        setLocalState((prev) => mergeCorpusViewportStatePatch(prev, next))
        applyCorporaList(next.corpora)
    }, [applyCorporaList, normalizePassiveViewportState])

    const syncOpenTargetToSession = useCallback(async (sessId: string) => {
        if (dashboardLockRef.current) return
        if (!initialProcessorId) return

        const syncKey = `${sessId}:${initialProcessorId}:${initialFocusPath}`
        if (openTargetSyncKeyRef.current === syncKey) return
        openTargetSyncKeyRef.current = syncKey

        // Optimistic lock: prevent flicker back to dashboard while backend catches up.
        setLocalState((prev) => ({
            ...prev,
            processor_id: initialProcessorId,
            view_mode: 'graph',
            ...(initialFocusPath ? { focus_path: initialFocusPath } : {}),
        }))

        try {
            const res = await apiClient.viewportAction(sessId, 'select_corpus', {
                processor_id: initialProcessorId,
            }, ownerProfileId) as any
            if (dashboardLockRef.current) {
                openTargetSyncKeyRef.current = null
                return
            }
            const newState = normalizeCorpusViewportState((res.state || res.result?.state) as any)
            if (newState) {
                setLocalState((prev) => ({
                    ...prev,
                    ...newState,
                    ...(initialFocusPath ? { focus_path: initialFocusPath } : {}),
                }))
            }
        } catch (e) {
            console.warn('[CorpusRenderer] Failed to sync open target:', e)
            openTargetSyncKeyRef.current = null
        }
    }, [initialProcessorId, initialFocusPath, ownerProfileId])

    useEffect(() => {
        dashboardLockRef.current = false
    }, [instance.id])

    useEffect(() => {
        openTargetSyncKeyRef.current = null
        openTargetRetryCountRef.current = 0
        openTargetBootstrapUntilRef.current = initialProcessorId ? Date.now() + 5000 : 0
    }, [instance.id, initialProcessorId, initialFocusPath, activeSessionId])

    useEffect(() => {
        mirroredViewportPendingSignatureRef.current = null
        if (mirroredViewportWriteTimeoutRef.current !== null) {
            clearTimeout(mirroredViewportWriteTimeoutRef.current)
            mirroredViewportWriteTimeoutRef.current = null
        }
    }, [instance.id])

    useEffect(() => {
        if (mirroredViewportWriteTimeoutRef.current !== null) {
            clearTimeout(mirroredViewportWriteTimeoutRef.current)
            mirroredViewportWriteTimeoutRef.current = null
        }
        if (mirroredViewportStateSignature === localMirroredViewportSignature) {
            mirroredViewportPendingSignatureRef.current = null
            return
        }
        if (mirroredViewportPendingSignatureRef.current === localMirroredViewportSignature) return
        if (!mirroredViewportPatch) {
            mirroredViewportPendingSignatureRef.current = null
            return
        }

        // Coalesce mirror writes onto the task queue so render-time state projection
        // cannot recurse synchronously back into the viewport store.
        mirroredViewportPendingSignatureRef.current = localMirroredViewportSignature
        const pendingSignature = localMirroredViewportSignature
        const pendingPatch = mirroredViewportPatch
        const pendingInstanceId = instance.id
        mirroredViewportWriteTimeoutRef.current = setTimeout(() => {
            mirroredViewportWriteTimeoutRef.current = null
            if (mirroredViewportPendingSignatureRef.current !== pendingSignature) return
            updateViewportState(pendingInstanceId, pendingPatch)
        }, 0)
    }, [
        instance.id,
        mirroredViewportPatch,
        localMirroredViewportSignature,
        mirroredViewportStateSignature,
        updateViewportState,
    ])

    useEffect(() => {
        return () => {
            if (mirroredViewportWriteTimeoutRef.current !== null) {
                clearTimeout(mirroredViewportWriteTimeoutRef.current)
                mirroredViewportWriteTimeoutRef.current = null
            }
        }
    }, [])

    useEffect(() => {
        if (!activeSessionId || !initialProcessorId) return
        if (Date.now() > openTargetBootstrapUntilRef.current) return
        const onTarget = localState.processor_id === initialProcessorId && localState.view_mode !== 'dashboard'
        if (onTarget) return
        if (openTargetRetryCountRef.current >= 2) return

        openTargetRetryCountRef.current += 1
        openTargetSyncKeyRef.current = null
        void syncOpenTargetToSession(activeSessionId)
    }, [
        activeSessionId,
        initialProcessorId,
        localState.processor_id,
        localState.view_mode,
        syncOpenTargetToSession,
    ])

    const buildInitialSessionConfig = useCallback((): Record<string, unknown> => {
        const initialConfig: Record<string, unknown> = {}
        const shouldBootstrapOpenTarget = !dashboardLockRef.current
        if (shouldBootstrapOpenTarget && initialProcessorId) {
            initialConfig.processor_id = initialProcessorId
        }
        if (shouldBootstrapOpenTarget && initialNodeId) {
            initialConfig.initial_node_id = initialNodeId
        }
        if (initialQuery) {
            initialConfig.initial_query = initialQuery
        }
        if (shouldBootstrapOpenTarget && initialFocusPath) {
            // Frontend-only hint consumed by CorpusWorkspace; harmless if backend ignores it.
            initialConfig.focus_path = initialFocusPath
        }
        return initialConfig
    }, [initialFocusPath, initialNodeId, initialProcessorId, initialQuery])

    const createSession = useCallback(async (): Promise<string | null> => {
        if (sessionBootstrapPromiseRef.current) return sessionBootstrapPromiseRef.current

        const promise = (async () => {
            const requestedAuthority = createViewportSessionAuthoritySnapshot(
                ownerProfileId,
                effectiveCanvasTargetAiId,
            )
            try {
                console.log("[CorpusRenderer] Creating new session...")
                const session = await apiClient.createViewport(
                    'corpus',
                    withCanvasViewportBindingConfig(
                        {
                            ...buildInitialSessionConfig(),
                        },
                        {
                            canvasNodeId: effectiveCanvasNodeId,
                            canvasBindMode: effectiveCanvasBindMode,
                            canvasTargetAiId: effectiveCanvasTargetAiId,
                            fallbackOwnerProfileId,
                        }
                    ),
                    { sessionId: instance.id }
                )

                const nextSessionId = typeof session?.session_id === 'string' && session.session_id.trim()
                    ? session.session_id
                    : instance.id

                const resolvedAuthority = resolveViewportSessionAuthoritySnapshot(session, requestedAuthority)
                console.log("[CorpusRenderer] Session created:", nextSessionId)
                syncSessionBinding(nextSessionId, resolvedAuthority)
                setSessionError(null)
                setStreamError(null)
                await syncOpenTargetToSession(nextSessionId)
                return nextSessionId
            } catch (e) {
                const message = getErrorMessage(e)
                console.error("[CorpusRenderer] Failed to create session:", e)
                setSessionError(message)
                return null
            }
        })().finally(() => {
            sessionBootstrapPromiseRef.current = null
        })

        sessionBootstrapPromiseRef.current = promise
        return promise
    }, [
        buildInitialSessionConfig,
        effectiveCanvasBindMode,
        effectiveCanvasNodeId,
        effectiveCanvasTargetAiId,
        fallbackOwnerProfileId,
        instance.id,
        ownerProfileId,
        syncOpenTargetToSession,
        syncSessionBinding,
    ])

    const recoverSession = useCallback(async (reason: string): Promise<string | null> => {
        if (sessionRecoveryPromiseRef.current) return sessionRecoveryPromiseRef.current

        const promise = (async () => {
            const staleSessionId = activeSessionIdRef.current
            console.warn(`[CorpusRenderer] Recovering session after ${reason}:`, staleSessionId)
            setSessionError(null)
            setStreamError(null)
            setSessionInfoResolved(false)

            if (staleSessionId) {
                const staleAuthority = getSessionAuthority(
                    staleSessionId,
                    createViewportSessionAuthoritySnapshot(ownerProfileId, effectiveCanvasTargetAiId),
                )
                try {
                    await apiClient.closeViewport(
                        staleSessionId,
                        staleAuthority.ownerProfileId,
                        staleAuthority.boundAiId,
                    )
                    sessionAuthorityByIdRef.current.delete(staleSessionId)
                } catch (closeError) {
                    console.warn('[CorpusRenderer] Failed to close stale session during recovery:', closeError)
                }
            }

            syncSessionBinding(null)
            const nextSessionId = await createSession()
            if (nextSessionId) {
                await fetchCorporaList(nextSessionId)
            }
            return nextSessionId
        })().finally(() => {
            sessionRecoveryPromiseRef.current = null
        })

        sessionRecoveryPromiseRef.current = promise
        return promise
    }, [
        createSession,
        effectiveCanvasTargetAiId,
        fetchCorporaList,
        getSessionAuthority,
        ownerProfileId,
        syncSessionBinding,
    ])

    useEffect(() => {
        if (!activeSessionId) return

        let disposed = false
        const aborter = new AbortController()

        setSessionInfoResolved(false)
        setSessionError(null)
        setStreamError(null)

        const requestedAuthority = getSessionAuthority(
            activeSessionId,
            createViewportSessionAuthoritySnapshot(ownerProfileId, effectiveCanvasTargetAiId),
        )
        apiClient.getSessionInfo(
            activeSessionId,
            requestedAuthority.ownerProfileId,
            requestedAuthority.boundAiId,
        ).then(res => {
            if (disposed) return
            rememberSessionAuthority(
                activeSessionId,
                resolveViewportSessionAuthoritySnapshot(res, requestedAuthority),
            )
            mergePassiveViewportState((res.state || res.config) as CorpusViewportState | undefined)
        }).catch(e => {
            if (disposed) return
            if (isViewportSessionNotFoundError(e)) {
                void recoverSession('initial session lookup')
                return
            }
            console.error("Initial session info fetch failed", e)
            setSessionError(getErrorMessage(e))
        }).finally(() => {
            if (!disposed && activeSessionIdRef.current === activeSessionId) {
                setSessionInfoResolved(true)
            }
        })

        apiClient.subscribeViewportStream(activeSessionId, (event: SSEEvent) => {
            if (event.event === 'state_update' && event.data) {
                mergePassiveViewportState(event.data as any)
            } else if (event.event === 'viewport_state_update' && (event.data as any)?.state) {
                mergePassiveViewportState((event.data as any).state)
            }
        }, aborter.signal, requestedAuthority.ownerProfileId, requestedAuthority.boundAiId).catch(err => {
            if (disposed || (err instanceof Error && err.name === 'AbortError')) {
                return
            }
            if (isViewportSessionNotFoundError(err)) {
                void recoverSession('viewport stream miss')
                return
            }
            console.warn("Stream subscription failed", err)
            setStreamError(err instanceof Error ? err : new Error(getErrorMessage(err)))
        })

        return () => {
            disposed = true
            aborter.abort()
        }
    }, [
        activeSessionId,
        effectiveCanvasTargetAiId,
        getSessionAuthority,
        mergePassiveViewportState,
        ownerProfileId,
        recoverSession,
        rememberSessionAuthority,
    ])

    useEffect(() => {
        const initSession = async () => {
            if (activeSessionId) {
                await syncOpenTargetToSession(activeSessionId)
                await fetchCorporaList(activeSessionId)
                return
            }

            await createSession()
        }

        void initSession()
    }, [activeSessionId, createSession, fetchCorporaList, syncOpenTargetToSession])

    useEffect(() => {
        if (bindingSignatureRef.current === null) {
            bindingSignatureRef.current = bindingSignature
            return
        }
        if (bindingSignatureRef.current === bindingSignature) return
        bindingSignatureRef.current = bindingSignature

        const existingSessionId = activeSessionIdRef.current
        const existingAuthority = getSessionAuthority(existingSessionId)
        if (existingSessionId) {
            void apiClient.closeViewport(
                existingSessionId,
                existingAuthority.ownerProfileId,
                existingAuthority.boundAiId,
            ).then(() => {
                sessionAuthorityByIdRef.current.delete(existingSessionId)
            }).catch(() => {
                // ignore close race
            })
        }
        syncSessionBinding(null)
        setSessionError(null)
        setStreamError(null)
        setSessionInfoResolved(false)
    }, [bindingSignature, getSessionAuthority, syncSessionBinding])

    // --- Actions ---

    const handleSelectCorpus = useCallback(async (id: string) => {
        if (!activeSessionId) return
        cancelScheduledDashboardRefresh()
        clearDashboardLock()
        disableOpenTargetBootstrap()
        try {
            const res = await apiClient.viewportAction(activeSessionId, 'select_corpus', { processor_id: id }, ownerProfileId) as any
            const actionFailed = res?.success === false || res?.result?.success === false
            if (actionFailed) {
                const detail = res?.error || res?.result?.error || 'Failed to access corpus'
                throw new Error(String(detail))
            }

            const newState = normalizeCorpusViewportState((res?.state || res?.result?.state) as any)
            if (newState) {
                setLocalState(prev => ({ ...prev, ...newState }))
                applyCorporaList(newState.corpora)
                setActionNotice(null)
                console.log("[CorpusRenderer] Immediate state update applied:", newState)
            } else {
                setLocalState(prev => ({ ...prev, processor_id: id, view_mode: 'graph' }))
                setActionNotice(null)
            }
        } catch (e) {
            console.error("Failed to select corpus:", e)
            setActionNotice(e instanceof Error ? e.message : 'Failed to access corpus.')
        }
    }, [
        activeSessionId,
        applyCorporaList,
        cancelScheduledDashboardRefresh,
        clearDashboardLock,
        disableOpenTargetBootstrap,
        ownerProfileId,
    ])

    const handleSelectLinkedProcessor = useCallback(async (processorId: string) => {
        await handleSelectCorpus(processorId)
    }, [handleSelectCorpus])

    const handleCreateCorpus = useCallback(async (title: string) => {
        const normalizedTitle = title.trim()
        if (!normalizedTitle) {
            setCreateError('Corpus name is required.')
            return
        }
        if (!activeSessionId) {
            setCreateError('Corpus session is not ready yet.')
            return
        }

        cancelScheduledDashboardRefresh()
        clearDashboardLock()
        disableOpenTargetBootstrap()
        setCreateError(null)
        setIsCreating(true)
        try {
            const res = await apiClient.viewportAction(activeSessionId, 'create_corpus', { title: normalizedTitle }, ownerProfileId) as any
            const actionFailed = res?.success === false || res?.result?.success === false
            if (actionFailed) {
                const detail = res?.error || res?.result?.error || 'Failed to create corpus'
                throw new Error(String(detail))
            }

            // Immediate Update
            if (res.state || res.result?.state) {
                const newState = normalizeCorpusViewportState((res.state || res.result?.state) as any)
                setLocalState(prev => ({ ...prev, ...newState }))
                applyCorporaList(newState.corpora)
            }

            await fetchCorporaList(activeSessionId)
            setCreateError(null)
            setActionNotice(null)
        } catch (e: any) {
            const message = e instanceof Error ? e.message : String(e)
            setCreateError(message)
        } finally {
            setIsCreating(false)
        }
    }, [
        activeSessionId,
        applyCorporaList,
        cancelScheduledDashboardRefresh,
        clearDashboardLock,
        disableOpenTargetBootstrap,
        fetchCorporaList,
        ownerProfileId,
    ])

    const handleUpdateCorpus = useCallback(async (
        id: string,
        details: { name: string; description: string },
    ) => {
        const normalizedName = details.name.trim()
        const normalizedDescription = details.description.trim()
        if (!normalizedName) {
            throw new Error('Corpus name is required.')
        }
        if (!activeSessionId) {
            const message = 'Corpus session is not ready yet.'
            setActionNotice(message)
            throw new Error(message)
        }

        cancelScheduledDashboardRefresh()
        setUpdatingCorpusId(id)
        try {
            const res = await apiClient.viewportAction(
                activeSessionId,
                'update_corpus',
                {
                    processor_id: id,
                    name: normalizedName,
                    description: normalizedDescription,
                },
                ownerProfileId
            ) as any
            const actionFailed = res?.success === false || res?.result?.success === false
            if (actionFailed) {
                const detail = res?.error || res?.result?.error || 'Failed to update corpus details'
                throw new Error(String(detail))
            }

            const nextDetails = {
                name: normalizedName,
                description: normalizedDescription || undefined,
            }
            setLocalCorpora((prev) => prev.map((item) => (
                item.id === id ? { ...item, ...nextDetails } : item
            )))
            setLocalState((prev) => {
                const current = normalizeCorporaList(prev.corpora) ?? []
                if (current.length === 0) return prev
                return {
                    ...prev,
                    corpora: current.map((item) => (
                        item.id === id ? { ...item, ...nextDetails } : item
                    )),
                }
            })

            const newState = normalizeCorpusViewportState((res?.state || res?.result?.state) as any)
            if (newState) {
                setLocalState(prev => ({ ...prev, ...newState }))
                applyCorporaList(newState.corpora)
            }
            await fetchCorporaList(activeSessionId)
            setActionNotice(null)
        } catch (e: any) {
            const message = e instanceof Error ? e.message : String(e)
            setActionNotice(`Failed to update corpus details: ${message}`)
            throw new Error(message)
        } finally {
            setUpdatingCorpusId(null)
        }
    }, [activeSessionId, applyCorporaList, cancelScheduledDashboardRefresh, fetchCorporaList, ownerProfileId])

    const handleDeleteCorpus = useCallback(async (id: string) => {
        if (deletingCorpusId) return
        if (!window.confirm('Delete corpus? All nodes and relations in this corpus will be removed.')) return
        if (!activeSessionId) {
            setActionNotice('Corpus session is not ready yet.')
            return
        }

        cancelScheduledDashboardRefresh()
        setDeletingCorpusId(id)
        try {
            const res = await apiClient.viewportAction(activeSessionId, 'delete_corpus', { processor_id: id }, ownerProfileId) as any
            const actionFailed = res?.success === false || res?.result?.success === false
            if (actionFailed) {
                const detail = res?.error || res?.result?.error || 'Failed to delete corpus'
                throw new Error(String(detail))
            }

            setLocalCorpora(prev => prev.filter((item) => item.id !== id))
            const newState = normalizeCorpusViewportState((res?.state || res?.result?.state) as any)
            if (newState) {
                setLocalState(prev => ({ ...prev, ...newState }))
                applyCorporaList(newState.corpora)
            }
            await fetchCorporaList(activeSessionId)
            setActionNotice(null)
        } catch (e: any) {
            const message = e instanceof Error ? e.message : String(e)
            setActionNotice(`Failed to delete corpus: ${message}`)
        } finally {
            setDeletingCorpusId(null)
        }
    }, [
        activeSessionId,
        applyCorporaList,
        cancelScheduledDashboardRefresh,
        deletingCorpusId,
        fetchCorporaList,
        ownerProfileId,
    ])

    const handleRefreshCorpus = useCallback(() => {
        if (!activeSessionId) return
        cancelScheduledDashboardRefresh()
        void fetchCorporaList(activeSessionId)
    }, [activeSessionId, cancelScheduledDashboardRefresh, fetchCorporaList])

    const handleBackToDashboard = useCallback(async () => {
        lockDashboardView()
        disableOpenTargetBootstrap()

        // Optimistic transition: avoid waiting for SSE/roundtrip
        setLocalState(prev => ({
            ...prev,
            view_mode: 'dashboard',
            processor_id: undefined,
            selected_node_id: undefined,
        }))

        if (!activeSessionId) return

        try {
            const res = await apiClient.viewportAction(
                activeSessionId,
                'set_view_mode',
                { mode: 'dashboard' },
                ownerProfileId
            ) as any

            const newState = normalizeCorpusViewportState((res.state || res.result?.state) as any)
            if (newState) {
                setLocalState(prev => ({
                    ...prev,
                    ...newState,
                    view_mode: newState.view_mode || 'dashboard',
                }))
                applyCorporaList(newState.corpora)
            }
        } catch (e) {
            console.warn('[CorpusRenderer] Failed to set dashboard view mode:', e)
        } finally {
            // Keep the click frame responsive; consistency refresh can wait until after paint.
            scheduleDashboardRefresh(activeSessionId)
        }
    }, [activeSessionId, applyCorporaList, disableOpenTargetBootstrap, lockDashboardView, ownerProfileId, scheduleDashboardRefresh])

    // Determine View
    // If we have a processor_id AND view_mode is NOT dashboard, show workspace
    // Note: localState.processor_id comes from backend session
    const pendingCorpusPathReference = !localState?.processor_id
        && typeof localState?.focus_path === 'string'
        && localState.focus_path.trim().length > 0
        && Boolean(localState?.corpus_path_reference)
    const showWorkspace = localState?.processor_id && localState?.view_mode !== 'dashboard'
    const renderActionNotice = () => actionNotice ? (
        <div className="border-b border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] px-3 py-2 text-xs text-[color:var(--status-danger-text)]" role="status" aria-live="polite">
            {actionNotice}
        </div>
    ) : null

    if (streamError || sessionError) {
        return (
            <div className="flex h-full items-center justify-center bg-ide-bg px-6 text-ide-text">
                <div className="w-full max-w-md rounded-2xl border border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] p-5 text-center">
                    <p className="text-sm font-semibold text-[color:var(--status-danger-text)]">Corpus session issue</p>
                    <p className="mt-2 text-sm text-[color:var(--status-danger-text)]">{streamError?.message || sessionError}</p>
                    <button
                        onClick={() => {
                            void recoverSession('manual retry')
                        }}
                        className="mt-4 inline-flex items-center justify-center rounded-lg border border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] px-3 py-1.5 text-xs font-medium text-[color:var(--status-danger-text)] transition-colors hover:bg-[color:var(--status-danger-surface-hover)]"
                    >
                        Reload session
                    </button>
                </div>
            </div>
        )
    }

    // Loading state for initial session connection
    if (!activeSessionId && !sessionError) {
        return (
            <div className="flex h-full flex-col items-center justify-center bg-ide-bg text-ide-muted">
                <Loader2 className="mb-2 animate-spin" />
                <span className="text-xs">Connecting to Corpus Session...</span>
            </div>
        )
    }

    if (pendingCorpusPathReference) {
        return (
            <div className="flex h-full min-h-0 flex-col bg-ide-bg">
                {renderActionNotice()}
                <CorpusDashboard
                    corpora={localCorpora}
                    profileLenses={dashboardInventory.lenses}
                    linkedProcessorsByLensId={dashboardInventory.linkedProcessorsByLensId}
                    onSelect={handleSelectCorpus}
                    onSelectProcessor={handleSelectLinkedProcessor}
                    onCreate={handleCreateCorpus}
                    onUpdate={handleUpdateCorpus}
                    onDelete={handleDeleteCorpus}
                    onRefresh={handleRefreshCorpus}
                    isRefreshing={isRefreshing}
                    isCreating={isCreating}
                    createError={createError || `Select a corpus to open ${localState.focus_path}.`}
                    updatingCorpusId={updatingCorpusId}
                    deletingCorpusId={deletingCorpusId}
                />
            </div>
        )
    }

    if (showWorkspace) {
        const validProcessorId = localState!.processor_id!
        const corpusName = localCorpora.find(c => c.id === validProcessorId)?.name
            || dashboardProcessors.find((processor) => {
                const processorId = typeof processor?.processor_id === 'string'
                    ? processor.processor_id
                    : (typeof processor?.id === 'string' ? processor.id : '')
                return processorId === validProcessorId
            })?.name
        return (
            <div className="flex h-full min-h-0 flex-col bg-ide-bg">
                {renderActionNotice()}
                <div className="min-h-0 flex-1">
                    <CorpusWorkspace
                        processorId={validProcessorId}
                        onBack={handleBackToDashboard}
                        corpusName={corpusName}
                        focusPath={typeof localState?.focus_path === 'string' ? localState.focus_path : undefined}
                    />
                </div>
            </div>
        )
    }

    return (
        <div className="flex h-full min-h-0 flex-col bg-ide-bg">
            {renderActionNotice()}
            <div className="min-h-0 flex-1">
                <CorpusDashboard
                    corpora={localCorpora}
                    profileLenses={dashboardInventory.lenses}
                    linkedProcessorsByLensId={dashboardInventory.linkedProcessorsByLensId}
                    onSelect={handleSelectCorpus}
                    onSelectProcessor={handleSelectLinkedProcessor}
                    onCreate={handleCreateCorpus}
                    onUpdate={handleUpdateCorpus}
                    onDelete={handleDeleteCorpus}
                    onRefresh={handleRefreshCorpus}
                    isRefreshing={isRefreshing}
                    isCreating={isCreating}
                    createError={createError}
                    updatingCorpusId={updatingCorpusId}
                    deletingCorpusId={deletingCorpusId}
                />
            </div>
        </div>
    )
}

export default memo(CorpusRenderer)

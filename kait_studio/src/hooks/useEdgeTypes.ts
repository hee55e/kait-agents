/**
 * useEdgeTypes - Edge Type Registry Hook
 *
 * 백엔드 manifest에서 엣지 타입 Info를 로드하고 캐싱합니다.
 * EdgeCreatorPanel 등에서 사용합니다.
 */
import { useState, useEffect, useCallback, useRef } from 'react'
import apiClient, { type EdgeTypeInfo } from '../api/client'
import { applyEdgeTypeCssVars } from '../utils/edgeTypeUtils'

interface UseEdgeTypesReturn {
  /** 모든 엣지 타입 목록 */
  edgeTypes: EdgeTypeInfo[]
  /** 카테고리별 그룹핑된 엣지 타입 */
  groupedEdgeTypes: Record<string, EdgeTypeInfo[]>
  /** 로딩 상태 */
  loading: boolean
  /** 에러 메시지 */
  error: string | null
  /** 특정 타입 이름으로 엣지 타입 찾기 */
  getEdgeType: (typeName: string) => EdgeTypeInfo | undefined
  /** 강제 Refresh */
  refresh: () => Promise<void>
}

interface UseEdgeTypesOptions {
  enabled?: boolean
}

// 전역 캐시 (싱글톤)
let cachedEdgeTypes: EdgeTypeInfo[] | null = null
let cacheTimestamp = 0
const CACHE_TTL_MS = 30 * 1000
const DEFAULT_LOAD_ERROR = 'Failed to load edge types'

// 캐시 무효화 함수 (외부에서 호출 가능)
export function invalidateEdgeTypesCache() {
  cachedEdgeTypes = null
  cacheTimestamp = 0
}

function hasFreshCache(now: number): boolean {
  return cachedEdgeTypes !== null && now - cacheTimestamp < CACHE_TTL_MS
}

function applyEdgeTypes(edgeTypes: EdgeTypeInfo[], setEdgeTypes: (next: EdgeTypeInfo[]) => void): void {
  applyEdgeTypeCssVars(edgeTypes)
  setEdgeTypes(edgeTypes)
}

function groupByCategory(edgeTypes: EdgeTypeInfo[]): Record<string, EdgeTypeInfo[]> {
  return edgeTypes.reduce((acc, edgeType) => {
    const category = edgeType.category || 'general'
    if (!acc[category]) {
      acc[category] = []
    }
    acc[category].push(edgeType)
    return acc
  }, {} as Record<string, EdgeTypeInfo[]>)
}

export function useEdgeTypes(options: UseEdgeTypesOptions = {}): UseEdgeTypesReturn {
  const { enabled = true } = options
  const [edgeTypes, setEdgeTypes] = useState<EdgeTypeInfo[]>(cachedEdgeTypes || [])
  const [loading, setLoading] = useState(enabled && !cachedEdgeTypes)
  const [error, setError] = useState<string | null>(null)
  const isMounted = useRef(true)

  const loadEdgeTypes = useCallback(async (force = false) => {
    // 캐시 유효성 체크
    const now = Date.now()
    if (!force && hasFreshCache(now) && cachedEdgeTypes) {
      applyEdgeTypes(cachedEdgeTypes, setEdgeTypes)
      setLoading(false)
      return
    }

    setLoading(true)
    setError(null)

    try {
      const response = await apiClient.listEdgeTypes()
      cachedEdgeTypes = response.edge_types
      cacheTimestamp = Date.now()

      if (isMounted.current) {
        applyEdgeTypes(response.edge_types, setEdgeTypes)
      }
    } catch (err) {
      if (isMounted.current) {
        setError(err instanceof Error ? err.message : DEFAULT_LOAD_ERROR)
        if (cachedEdgeTypes) {
          applyEdgeTypes(cachedEdgeTypes, setEdgeTypes)
        } else {
          setEdgeTypes([])
        }
      }
    } finally {
      if (isMounted.current) {
        setLoading(false)
      }
    }
  }, [])

  useEffect(() => {
    isMounted.current = true
    if (!enabled) {
      setLoading(false)
      return () => {
        isMounted.current = false
      }
    }
    void loadEdgeTypes()
    return () => {
      isMounted.current = false
    }
  }, [enabled, loadEdgeTypes])

  const getEdgeType = useCallback((typeName: string): EdgeTypeInfo | undefined => {
    return edgeTypes.find(t => t.type_name === typeName)
  }, [edgeTypes])

  const refresh = useCallback(async () => {
    await loadEdgeTypes(true)
  }, [loadEdgeTypes])

  // 카테고리별 그룹핑
  const groupedEdgeTypes = groupByCategory(edgeTypes)

  return {
    edgeTypes,
    groupedEdgeTypes,
    loading,
    error,
    getEdgeType,
    refresh,
  }
}

export default useEdgeTypes

/**
 * useLinkPreview - URL 링크 프리뷰 데이터를 가져오는 훅
 *
 * 주요 기능:
 * - 전역 인메모리 캐시 (TTL: 30분)
 * - Debounce 지원 (기본 300ms)
 * - In-flight 요청 중복 방지
 * - 프리페치 API
 * - 에러 시 graceful degradation
 *
 * 베스트 프랙티스 참조 (2025):
 * - https://www.opengraph.io/unfurl-url
 * - https://developer.mozilla.org/en-US/docs/Glossary/Debounce
 */
import { useState, useEffect, useCallback, useRef } from 'react'
import apiClient from '../api/client'
import type { LinkPreviewData } from '../api/uiRuntime.contract'

// ============================================================
// Types & Interfaces
// ============================================================

/** Cache entry */
interface CacheEntry {
  data: LinkPreviewData
  expiresAt: number
  isError: boolean
}

/** Cache statistics */
export interface CacheStats {
  total: number
  valid: number
  errors: number
  inFlight: number
}

/** Hook options */
export interface UseLinkPreviewOptions {
  enabled?: boolean
  debounceMs?: number
  prefetch?: boolean
}

/** Hook return type */
export interface UseLinkPreviewReturn {
  preview: LinkPreviewData | null
  isLoading: boolean
  error: string | null
  refetch: () => Promise<LinkPreviewData | null>
}

// ============================================================
// 전역 캐시 (모듈 레벨 싱글톤)
// ============================================================

const CACHE_TTL = 30 * 60 * 1000 // 30분
const ERROR_TTL = 5 * 60 * 1000 // 5분
const MAX_CACHE_SIZE = 200
const PREFETCH_CONCURRENCY = 4

class LinkPreviewCache {
  private cache: Map<string, CacheEntry>
  private inFlight: Map<string, Promise<LinkPreviewData>>

  constructor() {
    this.cache = new Map()
    this.inFlight = new Map()
  }

  get(url: string): LinkPreviewData | null {
    const entry = this.cache.get(url)
    if (!entry) return null

    // TTL 체크
    if (Date.now() > entry.expiresAt) {
      this.cache.delete(url)
      return null
    }

    return entry.data
  }

  set(url: string, data: LinkPreviewData, isError: boolean = false): void {
    // LRU 스타일 - 기존 항목 Delete 후 재Add
    if (this.cache.has(url)) {
      this.cache.delete(url)
    }

    // 캐시 크기 제한
    if (this.cache.size >= MAX_CACHE_SIZE) {
      // 가장 오래된 항목 Delete (Map은 삽입 순서 보장)
      const firstKey = this.cache.keys().next().value
      if (firstKey) {
        this.cache.delete(firstKey)
      }
    }

    this.cache.set(url, {
      data,
      expiresAt: Date.now() + (isError ? ERROR_TTL : CACHE_TTL),
      isError,
    })
  }

  // In-flight 요청 관리 (중복 요청 방지)
  getInFlight(url: string): Promise<LinkPreviewData> | undefined {
    return this.inFlight.get(url)
  }

  setInFlight(url: string, promise: Promise<LinkPreviewData>): void {
    this.inFlight.set(url, promise)
    // Done 후 자동 정리
    promise.finally(() => {
      this.inFlight.delete(url)
    })
  }

  clear(): void {
    this.cache.clear()
    this.inFlight.clear()
  }

  getStats(): CacheStats {
    let validCount = 0
    let errorCount = 0
    const now = Date.now()

    for (const entry of this.cache.values()) {
      if (entry.expiresAt > now) {
        if (entry.isError) errorCount++
        else validCount++
      }
    }

    return {
      total: this.cache.size,
      valid: validCount,
      errors: errorCount,
      inFlight: this.inFlight.size,
    }
  }
}

// 전역 싱글톤 인스턴스
const globalCache = new LinkPreviewCache()

// ============================================================
// 유틸리티
// ============================================================

/**
 * URL 유효성 검사
 */
export function isPreviewFetchableHttpUrl(url: unknown): url is string {
  if (!url || typeof url !== 'string') return false
  try {
    const parsed = new URL(url)
    if (!['http:', 'https:'].includes(parsed.protocol)) return false

    const hostname = parsed.hostname.toLowerCase().replace(/\.$/, '')
    if (!hostname || hostname === 'localhost' || hostname.endsWith('.localhost')) return false
    if (hostname.includes(':') || /^\d+(?:\.\d+){3}$/.test(hostname)) return true
    return hostname.includes('.')
  } catch {
    return false
  }
}

/**
 * URL 정규화
 */
function normalizeUrl(url: string): string {
  try {
    const parsed = new URL(url)
    // 트레일링 슬래시 제거
    const normalized = parsed.href.replace(/\/$/, '')
    return normalized
  } catch {
    return url
  }
}

/**
 * 제한된 동시성으로 Promise 작업 실행
 */
async function runWithConcurrencyLimit<T>(
  tasks: Array<() => Promise<T>>,
  limit: number
): Promise<T[]> {
  if (tasks.length === 0) return []

  const results = new Array<T>(tasks.length)
  let cursor = 0
  const workerCount = Math.min(Math.max(limit, 1), tasks.length)

  const workers = Array.from({ length: workerCount }, async () => {
    while (cursor < tasks.length) {
      const taskIndex = cursor
      cursor += 1
      results[taskIndex] = await tasks[taskIndex]()
    }
  })

  await Promise.all(workers)
  return results
}

// ============================================================
// Hook
// ============================================================

/**
 * 링크 프리뷰 데이터를 가져오는 React Hook
 *
 * @param url - 프리뷰를 가져올 URL
 * @param options - 옵션
 * @returns { preview, isLoading, error, refetch }
 */
export function useLinkPreview(
  url: string | null | undefined,
  { enabled = true, debounceMs = 300, prefetch = false }: UseLinkPreviewOptions = {}
): UseLinkPreviewReturn {
  const [preview, setPreview] = useState<LinkPreviewData | null>(null)
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const debounceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const mountedRef = useRef(true)
  const lastUrlRef = useRef<string | null | undefined>(null)

  // 실제 fetch 함수
  const fetchPreview = useCallback(
    async (targetUrl: string, skipCache: boolean = false): Promise<LinkPreviewData | null> => {
      if (!isPreviewFetchableHttpUrl(targetUrl)) {
        if (mountedRef.current) {
          setPreview(null)
          setError(null)
          setIsLoading(false)
        }
        return null
      }

      const normalized = normalizeUrl(targetUrl)

      // 캐시 Confirm
      if (!skipCache) {
        const cached = globalCache.get(normalized)
        if (cached) {
          if (mountedRef.current) {
            setPreview(cached)
            setError(null)
            setIsLoading(false)
          }
          return cached
        }
      }

      // In-flight 요청 Confirm (중복 방지)
      const inFlight = globalCache.getInFlight(normalized)
      if (inFlight) {
        if (mountedRef.current) setIsLoading(true)
        try {
          const result = await inFlight
          if (mountedRef.current) {
            setPreview(result)
            setError(null)
            setIsLoading(false)
          }
          return result
        } catch (err) {
          if (mountedRef.current) {
            setError((err as Error).message)
            setIsLoading(false)
          }
          return null
        }
      }

      // 새 요청
      if (mountedRef.current && !prefetch) setIsLoading(true)

      const fetchPromise = apiClient
        .getLinkPreview(normalized, { noCache: skipCache })
        .then((data: LinkPreviewData) => {
          globalCache.set(normalized, data, false)
          if (mountedRef.current && lastUrlRef.current === targetUrl) {
            setPreview(data)
            setError(null)
          }
          return data
        })
        .catch((err: Error) => {
          // 폴백 데이터 Create
          const fallback: LinkPreviewData = {
            url: normalized,
            title: new URL(normalized).hostname,
            description: undefined,
            image: undefined,
            site_name: new URL(normalized).hostname,
            favicon: `${new URL(normalized).origin}/favicon.ico`,
          }
          globalCache.set(normalized, fallback, true)
          if (mountedRef.current && lastUrlRef.current === targetUrl) {
            setPreview(fallback)
            setError(err.message)
          }
          return fallback
        })
        .finally(() => {
          if (mountedRef.current && lastUrlRef.current === targetUrl) {
            setIsLoading(false)
          }
        })

      globalCache.setInFlight(normalized, fetchPromise)
      return fetchPromise
    },
    [prefetch]
  )

  // Debounced fetch
  useEffect(() => {
    mountedRef.current = true
    lastUrlRef.current = url

    if (!enabled || !url) {
      setPreview(null)
      setError(null)
      setIsLoading(false)
      return
    }

    // 즉시 캐시 Confirm
    const normalized = normalizeUrl(url)
    const cached = globalCache.get(normalized)
    if (cached) {
      setPreview(cached)
      setError(null)
      setIsLoading(false)
      return
    }

    // Debounce Apply
    if (debounceTimerRef.current) {
      clearTimeout(debounceTimerRef.current)
    }

    debounceTimerRef.current = setTimeout(() => {
      fetchPreview(url)
    }, debounceMs)

    return () => {
      mountedRef.current = false
      if (debounceTimerRef.current) {
        clearTimeout(debounceTimerRef.current)
      }
    }
  }, [url, enabled, debounceMs, fetchPreview])

  // 수동 refetch
  const refetch = useCallback((): Promise<LinkPreviewData | null> => {
    if (url) {
      return fetchPreview(url, true)
    }
    return Promise.resolve(null)
  }, [url, fetchPreview])

  return { preview, isLoading, error, refetch }
}

// ============================================================
// 유틸리티 함수들
// ============================================================

/**
 * URL 프리페치 (hover 전 미리 로드)
 * @param urls - 프리페치할 URL(들)
 */
export async function prefetchLinkPreviews(
  urls: string | string[]
): Promise<(LinkPreviewData | null)[]> {
  const urlArray = Array.isArray(urls) ? urls : [urls]
  const normalizedUniqueUrls = [...new Set(
    urlArray
      .filter((url): url is string => isPreviewFetchableHttpUrl(url))
      .map((url) => normalizeUrl(url))
  )]

  const tasks = normalizedUniqueUrls.map((normalized) => async () => {
    // 이미 캐시되어 있으면 스킵
    if (globalCache.get(normalized)) {
      return null
    }

    // 이미 요청 중이면 기존 요청 반환
    const inFlight = globalCache.getInFlight(normalized)
    if (inFlight) {
      return inFlight
    }

    // 새 요청
    const fetchPromise = apiClient
      .getLinkPreview(normalized)
      .then((data: LinkPreviewData) => {
        globalCache.set(normalized, data, false)
        return data
      })
      .catch(() => {
        const fallback: LinkPreviewData = {
          url: normalized,
          title: new URL(normalized).hostname,
          description: undefined,
          image: undefined,
          site_name: new URL(normalized).hostname,
          favicon: `${new URL(normalized).origin}/favicon.ico`,
        }
        globalCache.set(normalized, fallback, true)
        return fallback
      })

    globalCache.setInFlight(normalized, fetchPromise)
    return fetchPromise
  })

  return runWithConcurrencyLimit(tasks, PREFETCH_CONCURRENCY)
}

/**
 * 캐시에서 프리뷰 가져오기 (동기)
 */
export function getCachedPreview(url: string): LinkPreviewData | null {
  if (!isPreviewFetchableHttpUrl(url)) return null
  return globalCache.get(normalizeUrl(url))
}

/**
 * 전역 캐시 통계
 */
export function getLinkPreviewCacheStats(): CacheStats {
  return globalCache.getStats()
}

/**
 * 전역 캐시 클리어
 */
export function clearLinkPreviewCache(): void {
  globalCache.clear()
}

// ============================================================
// 스트리밍 URL 감지 (Streaming URL Detection)
// ============================================================

/**
 * 텍스트에서 URL 추출
 */
export function extractUrls(text: unknown): string[] {
  if (!text || typeof text !== 'string') return []

  // URL 패턴: http:// 또는 https://로 시작하는 URL
  const urlPattern = /https?:\/\/[^\s<>"{}|\\^`[\]]+/gi
  const matches = text.match(urlPattern) || []

  // 중복 제거 및 유효성 검사
  const uniqueUrls = [...new Set(matches)].filter((url) => {
    try {
      return isPreviewFetchableHttpUrl(url)
    } catch {
      return false
    }
  })

  return uniqueUrls
}

/**
 * 스트리밍 URL 감지기 클래스
 * 스트리밍 중 새로 등장한 URL만 감지하고 프리페치
 */
export class StreamingUrlDetector {
  private seenUrls: Set<string>
  private pendingPrefetch: Set<string>
  private lastContentSnapshot: string
  private tailBuffer: string
  private readonly tailBufferSize: number
  private readonly fallbackRescanWindow: number

  constructor() {
    this.seenUrls = new Set()
    this.pendingPrefetch = new Set()
    this.lastContentSnapshot = ''
    this.tailBuffer = ''
    this.tailBufferSize = 512
    this.fallbackRescanWindow = 4096
  }

  /**
   * 새 콘텐츠에서 URL 감지 및 프리페치
   * @param content - 현재까지 누적된 콘텐츠
   * @returns 새로 발견된 URL 배열
   */
  detectAndPrefetch(content: string): string[] {
    if (!content) {
      this.lastContentSnapshot = ''
      this.tailBuffer = ''
      return []
    }

    if (content === this.lastContentSnapshot) {
      return []
    }

    let scanTarget: string
    if (content.startsWith(this.lastContentSnapshot)) {
      const delta = content.slice(this.lastContentSnapshot.length)
      scanTarget = this.tailBuffer + delta
    } else {
      // 비단조 업데이트(스트리밍 보정/치환) 시 전체 재스캔 대신 최근 구간만 재스캔
      scanTarget = content.slice(-this.fallbackRescanWindow)
    }

    this.lastContentSnapshot = content
    this.tailBuffer = content.slice(-this.tailBufferSize)

    if (!scanTarget.includes('http://') && !scanTarget.includes('https://')) {
      return []
    }

    const trailingUrlMatch = scanTarget.match(/https?:\/\/[^\s<>"{}|\\^`[\]]+$/i)
    const trailingUrl = trailingUrlMatch?.[0] || null
    const trailingUrlStart = trailingUrlMatch?.index ?? -1
    const urls = extractUrls(scanTarget).filter((url) => {
      if (!trailingUrl || url !== trailingUrl) return true

      // Streaming can expose syntactically valid but incomplete prefixes such as
      // https://km and https://kmong before the final URL token is complete.
      // Wait for a delimiter; an end-of-message URL is still fetched on hover.
      return scanTarget.indexOf(url) < trailingUrlStart
    })
    const newUrls: string[] = []

    for (const url of urls) {
      if (!this.seenUrls.has(url) && !this.pendingPrefetch.has(url)) {
        this.pendingPrefetch.add(url)
        newUrls.push(url)
      }
    }

    // 새 URL 프리페치 (비동기, 에러 무시)
    if (newUrls.length > 0) {
      prefetchLinkPreviews(newUrls)
        .then(() => {
          newUrls.forEach((url) => {
            this.seenUrls.add(url)
            this.pendingPrefetch.delete(url)
          })
        })
        .catch(() => {
          // 에러 무시, 렌더링 시 다시 시도됨
          newUrls.forEach((url) => this.pendingPrefetch.delete(url))
        })
    }

    return newUrls
  }

  /**
   * 감지기 리셋 (새 메시지 시작 시)
   */
  reset(): void {
    this.seenUrls.clear()
    this.pendingPrefetch.clear()
    this.lastContentSnapshot = ''
    this.tailBuffer = ''
  }
}

/**
 * 싱글톤 스트리밍 URL 감지기
 */
let streamingDetector: StreamingUrlDetector | null = null

export function getStreamingUrlDetector(): StreamingUrlDetector {
  if (!streamingDetector) {
    streamingDetector = new StreamingUrlDetector()
  }
  return streamingDetector
}

export default useLinkPreview

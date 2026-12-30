import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import errorLedgerApi from '../../api/errorLedgerApi'
import type {
  ErrorLedgerGroup,
  ErrorLedgerResponse,
} from '../../api/errorLedger.contract'

/** Only these two reach the default view: a failed fix, or a stopped request. */
export const SIGNAL_STATUS = 'recurred_after_ack'
export const SIGNAL_SEVERITY = 'blocking'

export interface ErrorLedgerModel {
  ledger: ErrorLedgerResponse | null
  visibleGroups: ErrorLedgerGroup[]
  hiddenGroupCount: number
  loading: boolean
  error: string | null
  signalOnly: boolean
  setSignalOnly: (next: boolean) => void
  includeWarningTier: boolean
  setIncludeWarningTier: (next: boolean) => void
  expandedFingerprint: string | null
  toggleExpanded: (fingerprint: string) => void
  detailOf: (fingerprint: string) => ErrorLedgerGroup | null
  detailLoading: boolean
  detailError: string | null
  acknowledge: (fingerprint: string, note: string, action: string | null) => Promise<void>
  ackPending: boolean
  ackError: string | null
  refresh: () => void
}

const GROUP_LIMIT = 200

function describeError(cause: unknown): string {
  if (cause && typeof cause === 'object') {
    const response = (cause as { response?: { data?: { detail?: unknown } } }).response
    const detail = response?.data?.detail
    if (typeof detail === 'string' && detail.trim()) return detail
    const message = (cause as { message?: unknown }).message
    if (typeof message === 'string' && message.trim()) return message
  }
  return String(cause)
}

function isSignal(group: ErrorLedgerGroup): boolean {
  return group.status === SIGNAL_STATUS || group.explanation.severity === SIGNAL_SEVERITY
}

export function useErrorLedger(): ErrorLedgerModel {
  const [ledger, setLedger] = useState<ErrorLedgerResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [signalOnly, setSignalOnly] = useState(true)
  const [includeWarningTier, setIncludeWarningTier] = useState(true)
  const [reloadToken, setReloadToken] = useState(0)

  const [expandedFingerprint, setExpandedFingerprint] = useState<string | null>(null)
  const [details, setDetails] = useState<Record<string, ErrorLedgerGroup>>({})
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)

  const [ackPending, setAckPending] = useState(false)
  const [ackError, setAckError] = useState<string | null>(null)

  // A ledger read is a full JSONL scan (~1s). Nothing polls it on a timer; the
  // owner refreshes when the owner wants to, so a background loop cannot pin
  // the backend to a permanent scan.
  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    setLoading(true)
    errorLedgerApi
      .readLedger(
        { includeWarningTier, limit: GROUP_LIMIT, detail: 'compact' },
        { signal: controller.signal },
      )
      .then((next) => {
        if (cancelled) return
        setLedger(next)
        setError(null)
      })
      .catch((cause) => {
        if (cancelled || controller.signal.aborted) return
        setError(describeError(cause))
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })

    return () => {
      cancelled = true
      controller.abort()
    }
  }, [includeWarningTier, reloadToken])

  // A new read invalidates the cached detail bodies: the fingerprint survives a
  // refresh but its occurrence counts and ack state do not.
  const generatedAt = ledger?.generated_at ?? null
  const lastGeneratedAt = useRef<string | null>(null)
  useEffect(() => {
    if (generatedAt === null || generatedAt === lastGeneratedAt.current) return
    lastGeneratedAt.current = generatedAt
    setDetails({})
  }, [generatedAt])

  const loadDetail = useCallback(
    (fingerprint: string) => {
      setDetailLoading(true)
      setDetailError(null)
      errorLedgerApi
        .readGroup(fingerprint, { includeWarningTier })
        .then((group) => {
          setDetails((current) => ({ ...current, [fingerprint]: group }))
        })
        .catch((cause) => {
          setDetailError(describeError(cause))
        })
        .finally(() => setDetailLoading(false))
    },
    [includeWarningTier],
  )

  const toggleExpanded = useCallback(
    (fingerprint: string) => {
      setAckError(null)
      setExpandedFingerprint((current) => {
        if (current === fingerprint) return null
        setDetailError(null)
        return fingerprint
      })
    },
    [],
  )

  useEffect(() => {
    if (!expandedFingerprint) return
    if (details[expandedFingerprint]) return
    loadDetail(expandedFingerprint)
  }, [expandedFingerprint, details, loadDetail])

  const acknowledge = useCallback(
    async (fingerprint: string, note: string, action: string | null) => {
      setAckPending(true)
      setAckError(null)
      try {
        await errorLedgerApi.acknowledge({
          fingerprint,
          ack_note: note,
          ack_action_taken: action,
        })
        // Re-read rather than patch in place: acking can flip a group straight
        // to `recurred_after_ack`, and the backend is the one that decides that.
        setReloadToken((token) => token + 1)
      } catch (cause) {
        setAckError(describeError(cause))
        throw cause
      } finally {
        setAckPending(false)
      }
    },
    [],
  )

  const groups = useMemo(() => ledger?.groups ?? [], [ledger])
  const visibleGroups = useMemo(
    () => (signalOnly ? groups.filter(isSignal) : groups),
    [groups, signalOnly],
  )

  return {
    ledger,
    visibleGroups,
    hiddenGroupCount: groups.length - visibleGroups.length,
    loading,
    error,
    signalOnly,
    setSignalOnly,
    includeWarningTier,
    setIncludeWarningTier,
    expandedFingerprint,
    toggleExpanded,
    detailOf: (fingerprint: string) => details[fingerprint] ?? null,
    detailLoading,
    detailError,
    acknowledge,
    ackPending,
    ackError,
    refresh: () => setReloadToken((token) => token + 1),
  }
}

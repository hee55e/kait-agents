import { AlertTriangle, BellRing, CheckCircle2, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useTranslation } from '../../locales'
import {
  REALTIME_ACTIVITY_COMPLETION_DEDUPE_WINDOW_MS,
  REALTIME_ACTIVITY_EVENT_NAMES,
  REALTIME_ACTIVITY_NOTIFICATION_TYPES,
  type RealtimeActivityEventDetail,
} from '../../services/realtimeActivity.contracts'
import {
  buildCompletionDedupeKey,
} from '../../services/realtimeActivityConnector'
import { forwardMiniNativeRealtimeNotification } from '../../services/miniNativeActivityBridge'

interface ToastItem extends RealtimeActivityEventDetail {
  toastId: string
}

const MAX_TOAST_ITEMS = 6
const AUTO_CLOSE_MS = 6000

function resolveIcon(detail: RealtimeActivityEventDetail) {
  if (detail.kind === 'completion') return CheckCircle2
  if (detail.action === 'deleted' || detail.action === 'error') return AlertTriangle
  return BellRing
}

function resolveAccentClass(detail: RealtimeActivityEventDetail): string {
  if (detail.kind === 'completion') return 'border-emerald-400/40 bg-emerald-500/10'
  if (detail.action === 'deleted' || detail.action === 'error') return 'border-rose-400/40 bg-rose-500/10'
  return 'border-sky-400/40 bg-sky-500/10'
}

function parseDetail(value: unknown): RealtimeActivityEventDetail | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const detail = value as Partial<RealtimeActivityEventDetail>
  if (!detail.id || !detail.title || !detail.message || !detail.target || !detail.eventType) return null
  return detail as RealtimeActivityEventDetail
}

export default function RealtimeActivityOverlay() {
  const { t } = useTranslation()
  const [items, setItems] = useState<ToastItem[]>([])
  const timeoutByIdRef = useRef<Map<string, number>>(new Map())
  const recentCompletionByKeyRef = useRef<Map<string, number>>(new Map())

  useEffect(() => {
    const removeToast = (toastId: string) => {
      const timeoutId = timeoutByIdRef.current.get(toastId)
      if (timeoutId) {
        window.clearTimeout(timeoutId)
        timeoutByIdRef.current.delete(toastId)
      }
      setItems((prev) => prev.filter((item) => item.toastId !== toastId))
    }

    const onRealtimeNotification = (event: Event) => {
      const detail = parseDetail((event as CustomEvent).detail)
      if (!detail) return
      forwardMiniNativeRealtimeNotification(detail)
      if (detail.notificationType !== REALTIME_ACTIVITY_NOTIFICATION_TYPES.COMPLETION) return

      const dedupeKey = buildCompletionDedupeKey(detail)
      const now = Date.now()
      const prevTs = recentCompletionByKeyRef.current.get(dedupeKey) || 0
      if (now - prevTs < REALTIME_ACTIVITY_COMPLETION_DEDUPE_WINDOW_MS) return
      recentCompletionByKeyRef.current.set(dedupeKey, now)

      const toastId = `${detail.id}-${Date.now()}`
      const next: ToastItem = { ...detail, toastId }
      setItems((prev) => [next, ...prev].slice(0, MAX_TOAST_ITEMS))

      const timeoutId = window.setTimeout(() => {
        removeToast(toastId)
      }, AUTO_CLOSE_MS)
      timeoutByIdRef.current.set(toastId, timeoutId)
    }

    const timeoutById = timeoutByIdRef.current
    const recentCompletionByKey = recentCompletionByKeyRef.current
    window.addEventListener(REALTIME_ACTIVITY_EVENT_NAMES.NOTIFICATION, onRealtimeNotification as EventListener)
    return () => {
      window.removeEventListener(REALTIME_ACTIVITY_EVENT_NAMES.NOTIFICATION, onRealtimeNotification as EventListener)
      timeoutById.forEach((timeoutId) => window.clearTimeout(timeoutId))
      timeoutById.clear()
      recentCompletionByKey.clear()
    }
  }, [])

  if (items.length === 0) return null

  return (
    <div
      data-shell-overlay="realtime-activity"
      className="pointer-events-none fixed right-4 top-16 z-[90] flex w-[360px] max-w-[calc(100vw-2rem)] flex-col gap-2"
    >
      {items.map((item) => {
        const Icon = resolveIcon(item)
        const accentClass = resolveAccentClass(item)
        return (
          <div
            key={item.toastId}
            className={`pointer-events-auto panel-theme-stable rounded-lg border bg-ide-bg/96 px-3 py-2 ${accentClass}`}
          >
            <div className="flex items-start gap-2">
              <Icon size={16} className="mt-0.5 shrink-0 text-ide-text" />
              <div className="min-w-0 flex-1">
                <div className="truncate text-xs font-semibold text-ide-text">{item.title}</div>
                <div className="truncate text-[11px]">{item.message}</div>
              </div>
              <button
                onClick={() => {
                  const timeoutId = timeoutByIdRef.current.get(item.toastId)
                  if (timeoutId) {
                    window.clearTimeout(timeoutId)
                    timeoutByIdRef.current.delete(item.toastId)
                  }
                  setItems((prev) => prev.filter((candidate) => candidate.toastId !== item.toastId))
                }}
                className="rounded p-1 hover:text-ide-text"
                title={t('common.close')}
              >
                <X size={12} />
              </button>
            </div>
          </div>
        )
      })}
    </div>
  )
}

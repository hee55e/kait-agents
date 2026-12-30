import { useEffect, useRef, useState } from 'react'
import { AlertTriangle, Gauge, X } from 'lucide-react'
import { DESKTOP_PERFORMANCE_ALERT_EVENT, type DesktopPerformanceAlert } from '../dashboard/services/desktopPerformance'

const AUTO_CLOSE_MS = 8000
const MAX_ALERT_ITEMS = 6

export default function DesktopPerformanceAlertOverlay() {
  const [items, setItems] = useState<DesktopPerformanceAlert[]>([])
  const timeoutByIdRef = useRef<Map<string, number>>(new Map())

  useEffect(() => {
    const removeAlert = (alertId: string) => {
      const timeoutId = timeoutByIdRef.current.get(alertId)
      if (timeoutId) {
        window.clearTimeout(timeoutId)
        timeoutByIdRef.current.delete(alertId)
      }
      setItems((prev) => prev.filter((item) => item.id !== alertId))
    }

    const onAlert = (event: Event) => {
      const detail = (event as CustomEvent).detail as DesktopPerformanceAlert | undefined
      if (!detail || !detail.id) return

      setItems((prev) => {
        const next = [detail, ...prev.filter((item) => item.id !== detail.id)]
        return next.slice(0, MAX_ALERT_ITEMS)
      })

      const existingTimeout = timeoutByIdRef.current.get(detail.id)
      if (existingTimeout) {
        window.clearTimeout(existingTimeout)
      }
      const timeoutId = window.setTimeout(() => {
        removeAlert(detail.id)
      }, AUTO_CLOSE_MS)
      timeoutByIdRef.current.set(detail.id, timeoutId)
    }

    window.addEventListener(DESKTOP_PERFORMANCE_ALERT_EVENT, onAlert as EventListener)
    return () => {
      window.removeEventListener(DESKTOP_PERFORMANCE_ALERT_EVENT, onAlert as EventListener)
      timeoutByIdRef.current.forEach((timeoutId) => window.clearTimeout(timeoutId))
      timeoutByIdRef.current.clear()
    }
  }, [])

  if (items.length === 0) return null

  return (
    <div
      data-shell-overlay="desktop-performance-alert"
      className="pointer-events-none fixed right-4 top-20 z-[80] flex w-[min(92vw,26rem)] flex-col gap-2"
    >
      {items.map((item) => {
        const critical = item.severity === 'critical'
        return (
          <div
            key={item.id}
            className={[
              'pointer-events-auto rounded-xl border px-3 py-3 backdrop-blur-sm',
              critical
                ? 'border-status-error/40 bg-status-error/12 text-status-error'
                : 'border-status-warning/40 bg-status-warning/12 text-status-warning',
            ].join(' ')}
          >
            <div className="flex items-start gap-2">
              <div className="mt-0.5 shrink-0">
                {critical ? <AlertTriangle size={16} /> : <Gauge size={16} />}
              </div>
              <div className="min-w-0 flex-1">
                <div className="flex items-center justify-between gap-2">
                  <p className="truncate text-sm font-semibold">{item.title}</p>
                  <button
                    type="button"
                    className="rounded p-1 text-current/80 hover:bg-black/10"
                    onClick={() => {
                      const timeoutId = timeoutByIdRef.current.get(item.id)
                      if (timeoutId) {
                        window.clearTimeout(timeoutId)
                        timeoutByIdRef.current.delete(item.id)
                      }
                      setItems((prev) => prev.filter((candidate) => candidate.id !== item.id))
                    }}
                  >
                    <X size={14} />
                  </button>
                </div>
                <p className="mt-1 text-xs">{item.message}</p>
                <div className="mt-2 flex flex-wrap gap-2 text-[11px]">
                  {item.windowId !== undefined ? <span>window #{item.windowId ?? 'n/a'}</span> : null}
                  {item.processId !== undefined ? <span>pid {item.processId ?? 'n/a'}</span> : null}
                  <span>{new Date(item.createdAt).toLocaleTimeString()}</span>
                </div>
              </div>
            </div>
          </div>
        )
      })}
    </div>
  )
}

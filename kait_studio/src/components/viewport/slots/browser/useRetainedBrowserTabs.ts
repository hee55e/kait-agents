import { useCallback, useEffect, useRef, useState } from 'react'

export type RetainedBrowserTab = { slotId: string; src: string; title: string }
type Target = { target_id: string; target_generation: number; [key: string]: any }
const failure = (error_code: string, error: string) => ({ success: false, error_code, error, side_effect_started: false })
// Past the backend's longest wait for one command (~35s for a page overview) nobody can use its answer.
export const COMMAND_STALL_RELEASE_MS = 40_000
// One painted frame lets a newly shown or hidden tab reach the screen before control moves.
// A minimized or tray-hidden window paints no frames, so never wait longer than a frame budget.
export const PAINT_WAIT_LIMIT_MS = 100
const afterNextPaint = () => new Promise<void>((resolve) => {
  const limit = setTimeout(resolve, PAINT_WAIT_LIMIT_MS)
  requestAnimationFrame(() => { clearTimeout(limit); resolve() })
})

/** One viewport/session/WS owns real retained guests. Slot IDs never cross the control API. */
export function useRetainedBrowserTabs(viewportId: string | null, partition: string | null, initialSrc: string, onActiveWebview: (node: any) => void) {
  const [tabs, setTabs] = useState<RetainedBrowserTab[]>([{ slotId: 'initial', src: initialSrc, title: 'New tab' }])
  const [activeSlotId, setActiveSlotId] = useState('initial')
  const [ready, setReady] = useState(false)
  const current = useRef({ viewportId, partition, initialSrc, onActiveWebview })
  current.current = { viewportId, partition, initialSrc, onActiveWebview }
  const tabsRef = useRef(tabs)
  const active = useRef('initial')
  const nodes = useRef(new Map<string, any>())
  const targets = useRef(new Map<string, Target>())
  const cleanups = useRef(new Map<string, () => void>())
  const registrations = useRef(new Map<string, Promise<void>>())
  const tail = useRef<Promise<unknown>>(Promise.resolve())
  const api = () => window.kaitDesktop?.aiBrowser
  const enqueue = useCallback(<T,>(work: () => Promise<T>): Promise<T> => {
    const previous = tail.current
    const next = previous.then(work, work)
    // Commands still run one at a time, but one that never settles (a hung page script) must
    // not hold every later command, tab close included, behind it forever.
    tail.current = previous.then(() => new Promise<void>((release) => {
      const stalled = setTimeout(release, COMMAND_STALL_RELEASE_MS)
      const settle = () => { clearTimeout(stalled); release() }
      next.then(settle, settle)
    }))
    return next
  }, [])
  const commitTabs = (next: RetainedBrowserTab[]) => { tabsRef.current = next; setTabs(next) }

  const registerNode = useCallback((slotId: string, node: any) => {
    if (!node || nodes.current.get(slotId) === node) {
      if (node && active.current === slotId) current.current.onActiveWebview(node)
      return
    }
    cleanups.current.get(slotId)?.()
    nodes.current.set(slotId, node)
    let cancelled = false
    let registerAgain = false
    const register = () => {
      if (cancelled) return
      const preceding = registrations.current.get(slotId)
      if (preceding) {
        if (!registerAgain) { registerAgain = true; void preceding.finally(() => { registerAgain = false; register() }) }
        return
      }
      const { viewportId: id } = current.current
      const bridge = api()
      if (!id || !bridge?.registerTarget) return
      let guestId: number
      try { guestId = node.getWebContentsId() } catch { return }
      if (!Number.isInteger(guestId) || guestId <= 0) return
      const pending = bridge.registerTarget(id, guestId, slotId).then(async (result) => {
        if (!result.success || !result.target_id) return
        const target = result as Target
        if (cancelled) { await bridge.unregisterTarget?.(id, target); return }
        targets.current.set(slotId, target)
        if (active.current === slotId) {
          current.current.onActiveWebview(node)
          const selected = await bridge.selectTarget?.(id, target)
          if (selected?.success) setReady(true)
        }
      }).catch(() => { /* registration failure is retried by the next guest lifecycle event */ }).finally(() => { if (registrations.current.get(slotId) === pending) registrations.current.delete(slotId) })
      registrations.current.set(slotId, pending)
    }
    const updateTitle = () => {
      try {
        const title = node.getTitle() || node.getURL() || 'New tab'
        commitTabs(tabsRef.current.map(tab => tab.slotId === slotId && tab.title !== title ? { ...tab, title } : tab))
      } catch { /* guest not ready */ }
      register()
    }
    for (const event of ['dom-ready', 'did-finish-load', 'page-title-updated']) node.addEventListener(event, updateTitle)
    cleanups.current.set(slotId, () => {
      cancelled = true
      for (const event of ['dom-ready', 'did-finish-load', 'page-title-updated']) node.removeEventListener(event, updateTitle)
    })
    if (active.current === slotId) current.current.onActiveWebview(node)
    register()
  }, [])

  const select = async (slotId: string) => {
    const target = targets.current.get(slotId)
    const id = current.current.viewportId
    if (!target || !id) return failure('browser_target_not_found', 'Tab guest is not ready')
    // Commit real visible selection before acknowledging backend control activation.
    const previous = active.current
    active.current = slotId
    setActiveSlotId(slotId)
    current.current.onActiveWebview(nodes.current.get(slotId))
    await afterNextPaint()
    let result: Record<string, any>
    try { result = await api()?.selectTarget?.(id, target) || failure('browser_target_unavailable', 'Desktop target bridge unavailable') }
    catch { result = failure('browser_target_unavailable', 'Desktop selection acknowledgement failed') }
    if (!result.success) { active.current = previous; setActiveSlotId(previous); current.current.onActiveWebview(nodes.current.get(previous)) }
    return result
  }
  const runTabCommand = async (command: string, params: Record<string, any> = {}) => {
    const id = current.current.viewportId
    if (!id || !api()?.registerTarget) return failure('browser_tabs_unavailable', 'Updated Desktop bridge is required')
    if (command === 'tab_new') {
      if (tabsRef.current.length >= 16) return failure('browser_tab_limit', 'Maximum 16 tabs per session')
      const slotId = crypto.randomUUID()
      commitTabs([...tabsRef.current, { slotId, src: String(params.url || 'about:blank'), title: 'New tab' }])
      const deadline = Date.now() + 10000
      while (!targets.current.has(slotId) && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 25))
      if (!targets.current.has(slotId)) {
        cleanups.current.get(slotId)?.(); nodes.current.delete(slotId)
        commitTabs(tabsRef.current.filter(tab => tab.slotId !== slotId))
        return failure('browser_target_not_ready', 'New webview did not register before deadline')
      }
      // Like a browser's background tab: what the user is looking at stays in front unless asked.
      if (params.foreground !== true) return { ...targets.current.get(slotId)!, success: true, active: false, background_target: true }
      const selected = await select(slotId)
      if (!selected.success) {
        const createdTarget = targets.current.get(slotId)
        if (createdTarget) await api()?.unregisterTarget?.(id, createdTarget)
        cleanups.current.get(slotId)?.(); cleanups.current.delete(slotId)
        nodes.current.delete(slotId); targets.current.delete(slotId)
        commitTabs(tabsRef.current.filter(tab => tab.slotId !== slotId))
      }
      return selected
    }
    const targetId = params.target_id || params.targetId
    if (!targetId || !Number.isInteger(params.target_generation)) return failure('browser_target_generation_required', 'Tab selection/close requires target_id and target_generation')
    const match = Array.from(targets.current.entries()).find(([, target]) => target.target_id === targetId)
    if (!match) return failure('browser_target_not_found', 'Target is not in this browser session')
    const [slotId, target] = match
    if (target.target_generation !== params.target_generation) return failure('browser_target_stale', 'Target generation changed')
    if (command === 'tab_select') return select(slotId)
    if (command !== 'tab_close') return failure('browser_action_unsupported', 'Unknown tab command')
    const result = await api()?.unregisterTarget?.(id, target)
    if (!result?.success) return result || failure('browser_target_unavailable', 'Desktop bridge unavailable')
    cleanups.current.get(slotId)?.(); cleanups.current.delete(slotId)
    nodes.current.delete(slotId); targets.current.delete(slotId)
    const remaining = tabsRef.current.filter(tab => tab.slotId !== slotId)
    commitTabs(remaining)
    if (active.current === slotId) {
      active.current = ''; setActiveSlotId('')
      current.current.onActiveWebview(null)
      // Never silently transfer control to a neighbouring tab. Caller selects explicitly.
    }
    await afterNextPaint()
    return { ...result, visible_surface_closed: true }
  }

  useEffect(() => {
    for (const [slotId, node] of Array.from(nodes.current)) {
      cleanups.current.get(slotId)?.(); nodes.current.delete(slotId)
      registerNode(slotId, node)
    }
  }, [viewportId, registerNode])
  useEffect(() => () => {
    for (const cleanup of cleanups.current.values()) cleanup()
    const id = current.current.viewportId
    const ownedTargets = Array.from(targets.current.values())
    targets.current.clear()
    if (id) for (const target of ownedTargets) void api()?.unregisterTarget?.(id, target)
  }, [])

  return { tabs, activeSlotId, ready, registerNode, enqueue, runTabCommand,
    selectTab: (slotId: string) => enqueue(() => select(slotId)),
    newTab: () => enqueue(() => runTabCommand('tab_new', { foreground: true })),
    closeTab: (slotId: string) => enqueue(() => runTabCommand('tab_close', targets.current.get(slotId))),
    setActiveSrc: (src: string) => commitTabs(tabsRef.current.map(tab => tab.slotId === active.current ? { ...tab, src } : tab)),
    activeTarget: () => targets.current.get(active.current),
    // Every retained guest, the hidden ones included: they keep rendering for AI control.
    nodes: () => Array.from(nodes.current.values()),
    slotIdForTarget: (targetId: string) => Array.from(targets.current.entries()).find(([, target]) => target.target_id === targetId)?.[0] ?? null,
  }
}

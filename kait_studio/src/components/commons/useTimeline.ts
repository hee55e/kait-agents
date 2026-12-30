import { useCallback, useEffect, useRef, useState } from 'react'
import type { Activity, CommonsApi, Entry, FeedOptions, Person, Profile, Room, View } from '../../api/commonsApi'
import { failure, type Label } from './shared'

export type PageKind = View | 'profile' | 'thread' | 'notifications' | 'people' | 'search'
export interface Location { page: PageKind; id?: string; query?: string; reply?: Entry; music?: boolean; focus?: boolean }
interface Results {
  posts: Entry[]; next: number | null; notices: Activity[]; through: number; unread: number
  person?: Profile; focused?: Entry | null; clock?: number
}
const initial = (): Results => ({ posts: [], next: null, notices: [], through: 0, unread: 0 })

export function useTimeline(api: CommonsApi, room: Room, route: Location, error: (e?: Label) => void,
  syncRooms: (space: string, items: Room[]) => void) {
  const space = room.space
  const [data, setData] = useState<Results>(initial)
  const [members, setMembers] = useState<Person[]>([])
  const [loading, setLoading] = useState(true)
  const [revision, update] = useState(0)
  const [newer, setNewer] = useState(false)
  const [count, setCount] = useState(room.unread)
  const pending = useRef<AbortController | null>(null)
  const request = useRef(0)
  const routeRef = useRef(route)
  const refresh = useCallback(() => update(x => x + 1), [])
  const fetchPage = useCallback(async (cursor = 0) => {
    pending.current?.abort()
    const controller = new AbortController()
    pending.current = controller
    const token = ++request.current
    const signal = controller.signal
    const append = cursor > 0
    if (routeRef.current !== route) { routeRef.current = route; setData(initial()) }
    setLoading(true); error(undefined)
    const { page, query, id } = route
    try {
      const output = initial()
      if (page === 'notifications') {
        const inbox = await api.notifications(space, cursor, signal)
        Object.assign(output, { notices: inbox.items, next: inbox.next, unread: inbox.unread, through: inbox.through })
      } else if (page === 'thread' && id) {
        const thread = await api.thread(space, id, cursor, signal)
        Object.assign(output, { posts: append ? thread.items : [thread.root, ...thread.items], next: thread.next, focused: thread.focused, clock: thread.clock })
      } else if (page !== 'people' && !(page === 'search' && !query)) {
        const options: FeedOptions = { view: page === 'profile' || page === 'search' || page === 'thread' ? 'all' : page }
        if (page === 'profile') options.author = id
        if (query) options.query = query
        if (cursor) options.cursor = cursor
        const [feed, person] = await Promise.all([
          api.feed(space, options, signal),
          page === 'profile' && !append ? api.profile(space, id, signal) : undefined,
        ])
        Object.assign(output, { posts: feed.items, next: feed.next, person, clock: feed.clock })
      }
      if (signal.aborted || token !== request.current) return
      if (page === 'notifications') setCount(output.unread)
      if (output.person) setMembers(output.person.members)
      setData(old => append ? {
        ...old, next: output.next, posts: [...old.posts, ...output.posts], notices: [...old.notices, ...output.notices],
        focused: output.posts.some(p => p.id === old.focused?.id) ? null : old.focused,
      } : output)
      if (!append) setNewer(false)
    } catch (e) {
      if (!signal.aborted && token === request.current) error(failure(e))
    } finally { if (!signal.aborted && token === request.current) setLoading(false) }
  }, [api, space, route, error])

  useEffect(() => {
    void fetchPage()
    return () => pending.current?.abort()
  }, [fetchPage, revision])
  useEffect(() => {
    const controller = new AbortController()
    api.profile(space, undefined, controller.signal).then(result => {
      if (!controller.signal.aborted) setMembers(result.members)
    }).catch(e => { if (!controller.signal.aborted) error(failure(e)) })
    return () => controller.abort()
  }, [api, space, revision, room.version, error])
  useEffect(() => {
    // Only inspect while visible. Do not move the timeline, consume notices or wake an AI.
    const controller = new AbortController()
    let busy = false
    const check = async () => {
      if (document.hidden || busy) return
      busy = true
      try {
        const { items } = await api.spaces(controller.signal)
        const found = items.find(r => r.space === space)
        if (controller.signal.aborted) return
        if (!found) { error('blocked'); setData(initial()); setMembers([]); return }
        if (found.version < room.version) return
        syncRooms(space, items)
        setCount(found.unread)
        if (data.clock != null && found.clock > data.clock) setNewer(true)
      } catch { /* Keep the last successful view, refreshed explicitly on demand. */ }
      finally { busy = false }
    }
    const interval = window.setInterval(check, 45000)
    window.addEventListener('focus', check)
    document.addEventListener('visibilitychange', check)
    return () => {
      window.clearInterval(interval); window.removeEventListener('focus', check)
      document.removeEventListener('visibilitychange', check); controller.abort()
    }
  }, [api, space, data.clock, room.version, error, syncRooms])

  const mark = async (post: Entry, kind: 'like' | 'save') => {
    const enabled = kind === 'like' ? !post.liked : !post.saved
    try {
      const { item } = await api.mark(space, kind, post.id, enabled)
      const merge = (p: Entry): Entry => p.id === item.id ? { ...p, liked: item.liked, saved: item.saved, likes: item.likes }
        : p.preview?.id === item.id ? { ...p, preview: merge(p.preview) } : p
      setData(prev => ({ ...prev, posts: prev.posts.filter(p => !(route.page === 'saved' && kind === 'save' && !enabled && post.id === p.id)).map(merge),
        focused: prev.focused ? merge(prev.focused) : undefined }))
    } catch (e) { error(failure(e)) }
  }
  const remove = async (post: Entry) => {
    try { await api.remove(space, post.id); refresh() } catch (e) { error(failure(e)) }
  }
  const follow = async (person: Person) => {
    try {
      const { following } = await api.follow(space, person.id, !person.following)
      setMembers(old => old.map(p => p.id === person.id ? { ...p, following } : p))
      if (route.page === 'profile' || route.page === 'following') refresh()
    } catch (e) { error(failure(e)) }
  }
  const change = (profile: Profile) => { setMembers(profile.members); setData(old => ({ ...old, person: profile })) }
  const readAll = async () => {
    try {
      const { through } = await api.seen(space, data.through)
      setData(prev => ({ ...prev, notices: prev.notices.map(n => n.seq <= through ? { ...n, unread: false } : n), unread: 0 }))
      setCount(old => Math.max(0, old - data.unread))
    } catch (e) { error(failure(e)) }
  }
  return { data: routeRef.current === route ? data : initial(), members, loading, newer, count, refresh, mark, remove, follow, change, readAll,
    more: () => { if (data.next && !loading) void fetchPage(data.next) } }
}

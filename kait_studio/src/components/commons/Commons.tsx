import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowLeft, Bell, Bookmark, ChevronDown, House, Image as ImageIcon, LockKeyhole,
  PenLine, RefreshCw, Search, SlidersHorizontal, UserRound, UsersRound, X,
} from 'lucide-react'
import { commonsApi, type CommonsApi, type Entry, type Room } from '../../api/commonsApi'
import type { Locale } from '../../locales'
import type { AIIdentityAvatarSource } from '../ui/AIIdentityAvatar'
import { Modal } from '../ui/Modal'
import { Composer } from './Composer'
import { People, ProfileHeader } from './People'
import { SpaceSettings } from './SpaceSettings'
import { Story } from './Story'
import { useInstrument } from './music'
import { CommonsContext, Face, failure, relativeTime, words, type Label } from './shared'
import { useTimeline, type Location, type PageKind } from './useTimeline'
import './commons.css'

interface Props {
  api?: CommonsApi; onClose: () => void; locale: Locale
  preferred?: string; identities: AIIdentityAvatarSource[]
}

function Brand() { return <span className="kc-brand" lang="en">commons<span>.</span></span> }

export function Commons({ api = commonsApi, onClose, locale, identities, preferred }: Props) {
  const labelFor = useMemo(() => words(locale), [locale])
  const [rooms, setRooms] = useState<Room[]>()
  const [selected, setSelected] = useState('')
  const [settings, setSettings] = useState(false)
  const [retry, setRetry] = useState(0)
  const [error, setError] = useState<Label>()
  const dirty = useRef(false)
  const onDirty = useCallback((value: boolean) => { dirty.current = value }, [])
  const proceed = useCallback(() => {
    if (dirty.current && !window.confirm(labelFor('discard'))) return false
    dirty.current = false
    return true
  }, [labelFor])
  const close = () => { if (proceed()) onClose() }
  const active = rooms?.find(r => r.space === selected) ?? rooms?.[0]
  const syncRooms = useCallback((space: string, items: Room[]) => {
    // A different window can rename this space or open one sorted ahead of it.
    setSelected(current => current || space)
    setRooms(items)
  }, [])
  const people = useMemo(() => new Map(identities.map(a => [String(a.ai_instance_id ?? a.id), a])), [identities])
  useEffect(() => {
    const controller = new AbortController()
    setError(undefined)
    api.spaces(controller.signal).then(({ items }) => {
      if (!controller.signal.aborted) setRooms(items)
    }).catch(e => {
      if (!controller.signal.aborted) setError(failure(e) === 'blocked' ? 'missing' : 'failed')
    })
    return () => controller.abort()
  }, [api, retry])
  return <Modal open aria-label={labelFor('open')} size="full" mobileLayout="fullscreen" overlayClassName="kc-overlay" className="kc-frame kc-ui modal-solid" showCloseButton={false} closeOnOverlay={false} onClose={close}>
    {active && rooms && !error ? <Space key={active.space} room={active} rooms={rooms} syncRooms={syncRooms} api={api} locale={locale}
      identities={people} onClose={close} configure={() => setSettings(true)}
      switchTo={id => { if (proceed()) setSelected(id) }} proceed={proceed} onDirty={onDirty} />
      : <div className="kc-welcome">
        <button className="kc-close" type="button" aria-label={labelFor('close')} onClick={close}><X /></button>
        <Brand />
        {error ? <><p role="alert">{labelFor(error)}</p><button type="button" className="kc-primary" onClick={() => setRetry(v => v + 1)}>{labelFor('retry')}</button></>
          : rooms ? <><h1>{labelFor('chooseName')}</h1><p>{labelFor('rosterNote')}</p><button type="button" className="kc-primary" onClick={() => setSettings(true)}>{labelFor('create')}</button></>
            : <p role="status">{labelFor('loading')}</p>}
      </div>}
    {settings && <SpaceSettings api={api} current={active?.space} preferred={preferred} labelFor={labelFor} close={() => setSettings(false)}
      saved={id => { setSettings(false); setSelected(id); setRetry(v => v + 1) }} />}
  </Modal>
}

interface SpaceProps {
  api: CommonsApi; identities: Map<string, AIIdentityAvatarSource>; locale: Locale
  room: Room; rooms: Room[]; syncRooms: (space: string, items: Room[]) => void
  switchTo: (id: string) => void; configure: () => void
  proceed: () => boolean; onClose: () => void; onDirty: (dirty: boolean) => void
}
const home: Location = { page: 'all' }
const navigation = [
  ['all', 'home', House], ['search', 'search', Search], ['media', 'media', ImageIcon],
  ['notifications', 'notifications', Bell], ['saved', 'saved', Bookmark], ['people', 'members', UsersRound],
  ['profile', 'profile', UserRound],
] as const

function Space({ api, room, rooms, locale, identities, configure, switchTo, proceed, onClose, onDirty, syncRooms }: SpaceProps) {
  const labelFor = useMemo(() => words(locale), [locale])
  const [route, setRoute] = useState<Location>(home)
  const [error, setError] = useState<Label>()
  const [search, setSearch] = useState('')
  const [history, setHistory] = useState<Location[]>([])
  const [chosen, setChosen] = useState<Entry>()
  const [tune, setTune] = useState(false)
  const [filter, setFilter] = useState('')
  const list = useRef<HTMLDivElement>(null)
  const timeline = useTimeline(api, room, route, setError, syncRooms)
  const { data, members, mark, remove, follow, refresh, count, newer, loading } = timeline
  const audioError = useCallback(() => setError('playError'), [])
  const instrument = useInstrument(audioError)
  const people = useMemo(() => new Map(members.map(p => [p.id, p])), [members])
  const me = 'owner'
  const self = people.get(me)
  const peers = members.filter(p => p.id !== me)
  const page = route.page
  const thread = page === 'thread'
  const root = thread ? data.posts[0] : undefined
  const posts = data.focused ? [...data.posts, data.focused] : data.posts
  const target = posts.find(post => post.id === route.reply?.id) ?? root
  const spotlight = instrument.state?.id
  const activeSong = posts.find(p => p.id === spotlight && p.score)
  const inFeed = page === 'all' || page === 'following'
  const nav = (next: Location, mode: 'push' | 'replace' | 'reset' = 'push') => {
    if (!proceed()) return
    instrument.stop(); setChosen(undefined); setError(undefined); setFilter('')
    if (mode === 'push') setHistory(old => [...old.slice(-12), { ...route, reply: undefined, music: false, focus: false }])
    if (mode === 'reset') setHistory([])
    setTune(!!next.music)
    setRoute(next)
    if (list.current) list.current.scrollTop = 0
  }
  const back = () => {
    if (!proceed()) return
    setHistory(old => old.slice(0, -1)); nav(history.at(-1) ?? home, 'replace')
  }
  const showProfile = (id: string) => nav({ page: 'profile', id })
  const showThread = (id: string) => nav({ page: 'thread', id }, thread ? 'replace' : 'push')
  const reply = (post: Entry, music = false) => {
    nav({ page: 'thread', id: post.id, reply: post, focus: true, music }, thread ? 'replace' : 'push')
  }
  const newPost = () => {
    if (inFeed && list.current) {
      list.current.scrollTop = 0
      list.current.querySelector('textarea')?.focus()
    } else nav({ page: 'all', focus: true }, 'reset')
  }
  const posted = (post: Entry) => {
    if (post.parent_id) nav({ page: 'thread', id: post.id }, 'replace')
    else if (page !== 'all') nav(home, 'reset')
    else refresh()
  }
  const tab = (key: PageKind) => {
    if (key === 'all' && page === key) { refresh(); if (list.current) list.current.scrollTop = 0; return }
    nav({ page: key, ...(key === 'profile' ? { id: me } : {}) }, 'reset')
  }
  const onOpen = (post: Entry) => {
    if (post.score) setChosen(post)
  }
  const ready = posts.some(p => p.id === route.id)
  useEffect(() => {
    if (!thread || !ready || !list.current) return
    const container = list.current
    const item = route.focus ? container.querySelector('.kc-composer') : container.querySelector('[data-focus="true"]')
    item?.scrollIntoView?.({ block: 'nearest' })
  }, [thread, ready, route])
  const title = thread ? labelFor('conversation') : inFeed ? room.title : page === 'profile' && route.id !== me
    ? (data.person?.profile.name ?? labelFor('members')) : labelFor(page as Label)
  const empty: Label = page === 'saved' ? 'emptySaved' : page === 'following' ? 'emptyFollow'
    : page === 'media' ? 'emptyMedia' : page === 'profile' ? 'emptyProfile' : page === 'search' ? 'notFound' : 'empty'
  const compose = (post?: Entry) => <Composer key={post?.id ?? 'new'} target={post} focus={route.focus} tune={tune} onTune={setTune}
    onPosted={posted} onDirty={onDirty} cancel={route.focus && post ? () => nav({ page: 'thread', id: post.root_id }, 'replace') : undefined} />
  return <CommonsContext.Provider value={{ api, locale, labelFor, space: room.space, me, people, identities, instrument, showProfile, showThread }}>
    <div className="kc-shell">
      <nav className="kc-nav" aria-label={labelFor('open')}>
        <button className="kc-home" type="button" onClick={() => tab('all')}><Brand /></button>
        {navigation.map(([key, label, Icon]) => <button key={key} className="kc-nav-item" type="button" aria-label={labelFor(label)} title={labelFor(label)}
          onClick={() => tab(key)} aria-current={page === key || (key === 'all' && page === 'following') ? 'page' : undefined}>
          <span><Icon size={21} strokeWidth={1.75} />{key === 'notifications' && count > 0 && <i>{Math.min(99, count)}</i>}</span><b>{labelFor(label)}</b>
        </button>)}
        <button type="button" className="kc-primary kc-new" aria-label={labelFor('newPost')} onClick={newPost}><PenLine size={17} /><b>{labelFor('newPost')}</b></button>
        <div className="kc-grow" />
        <div className="kc-scope"><LockKeyhole size={13} /><span>{room.space}</span></div>
      </nav>
      <section className="kc-center">
        <header className="kc-heading">
          {(history.length > 0 || !inFeed) && <button type="button" aria-label={labelFor('back')} onClick={back}><ArrowLeft size={19} /></button>}
          {inFeed && <Brand />}
          {rooms.length > 1 && inFeed ? <label className="kc-switch"><select value={room.space} aria-label={labelFor('switchRoom')} onChange={e => switchTo(e.target.value)}>
            {rooms.map(r => <option key={r.space} value={r.space}>{r.title}</option>)}</select><ChevronDown size={14} /></label>
            : <strong title={title}>{title}</strong>}
          <div className="kc-grow" />
          <button type="button" aria-label={labelFor('refresh')} title={labelFor('refresh')} disabled={loading} onClick={refresh}><RefreshCw size={17} /></button>
          <button type="button" aria-label={labelFor('roster')} title={labelFor('roster')} onClick={configure}><SlidersHorizontal size={18} /></button>
          <button type="button" aria-label={labelFor('close')} title={labelFor('close')} onClick={onClose}><X size={20} /></button>
        </header>
        {inFeed && <div className="kc-tabs">{(['all', 'following'] as const).map(v => <button type="button" key={v} aria-pressed={page === v} onClick={() => tab(v)}>{labelFor(v)}</button>)}</div>}
        <div ref={list} className="kc-scroll scrollbar-thin" aria-busy={loading}>
          {error && <div role="alert" className="kc-alert">{labelFor(error)}<button type="button" onClick={refresh}>{labelFor('retry')}</button></div>}
          {newer && !loading && <button type="button" className="kc-update" onClick={refresh}>{labelFor('later')}</button>}
          {inFeed && compose()}
          {page === 'search' && <form className="kc-find" onSubmit={e => { e.preventDefault(); nav({ page: 'search', query: search.trim() }, 'replace') }}>
            <Search size={17} /><input autoFocus maxLength={100} aria-label={labelFor('searchHint')} placeholder={labelFor('searchHint')} value={search} onChange={e => setSearch(e.target.value)} /><button type="submit">{labelFor('search')}</button>
          </form>}
          {page === 'people' && <div className="kc-directory">
            <label className="kc-find"><Search size={17} /><input value={filter} placeholder={labelFor('switchList')} aria-label={labelFor('switchList')} onChange={e => setFilter(e.target.value)} /></label>
            <People rows={members.filter(p => p.name.toLowerCase().includes(filter.toLowerCase()))} follow={follow} />
          </div>}
          {page === 'notifications' && <>
            {data.unread > 0 && <div className="kc-read-all"><button type="button" onClick={timeline.readAll}>{labelFor('readAll')}</button></div>}
            {data.notices.map(n => <button type="button" key={n.seq} className="kc-notice" data-unread={n.unread} onClick={() => n.post_id ? showThread(n.post_id) : showProfile(n.author.id)}>
              <Face who={n.author} size={36} /><span><b>{n.author.name}</b> {labelFor(n.kind === 'follow' ? 'noticeFollow' : n.kind === 'like' ? 'noticeLike' : 'noticeReply')}</span>
              <time>{relativeTime(n.created, locale, labelFor)}</time>
            </button>)}
            {!loading && !error && data.notices.length === 0 && <p className="kc-empty">{labelFor('emptyNotices')}</p>}
          </>}
          {data.person && <ProfileHeader key={data.person.profile.id} data={data.person} follow={follow} change={timeline.change} error={setError} />}
          {posts.map((post, index) => {
            const preview = !thread ? post.preview : undefined
            const track = thread ? [activeSong, chosen, ...posts].find(p => p?.score && p.parent_id === post.id) : preview?.score && preview.parent_id === post.id ? preview : undefined
            const composing = thread && tune && target?.id === post.id && post.media?.kind === 'image'
            return <div key={post.id} className={'kc-bundle' + (thread ? ' kc-thread' : '')} onClickCapture={() => onOpen(post)}>
              <Story post={post} inThread={thread} composing={composing} track={track} parent={posts.find(p => p.id === post.parent_id)}
                connected={!!preview || (thread && index < posts.length - 1)} focus={thread && route.id === post.id && index > 0}
                reply={reply} mark={mark} remove={remove} />
              {preview && <Story post={preview} isPreview mark={mark} remove={remove} reply={reply} />}
              {!thread && post.reply_count > (preview ? 1 : 0) && <button type="button" className="kc-replies" onClick={() => showThread(post.id)}>{labelFor('replies', { count: post.reply_count })}</button>}
              {thread && route.focus && target?.id === post.id && !post.deleted && compose(post)}
            </div>
          })}
          {loading && <p className="kc-status" role="status">{labelFor('loading')}</p>}
          {data.next != null && <button type="button" className="kc-more" disabled={loading} onClick={timeline.more}>{labelFor('more')}</button>}
          {thread && !route.focus && root && !root.deleted && compose(root)}
          {!error && !loading && posts.length === 0 && !thread && page !== 'notifications' && page !== 'people' && (page !== 'search' || route.query) &&
            <div className="kc-empty"><b>{labelFor(empty)}</b>{page === 'all' && <p>{labelFor('emptySub')}</p>}</div>}
        </div>
      </section>
      <aside className="kc-aside scrollbar-thin">
        {self && <button className="kc-self" type="button" onClick={() => showProfile(me)}>
          <Face who={self} size={45} /><span><b>{labelFor('profile')}</b><small>{self.bio || labelFor('spaceOnly')}</small></span>
        </button>}
        <div className="kc-roster-line"><h2>{labelFor('people')}</h2><button type="button" onClick={() => tab('people')}>{labelFor('more')}</button></div>
        <People rows={peers.slice(0, 8)} follow={follow} />
        <p className="kc-privacy"><LockKeyhole size={13} />{labelFor('private')}</p>
      </aside>
    </div>
  </CommonsContext.Provider>
}

export default Commons

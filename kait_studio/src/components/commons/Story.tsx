import { useState } from 'react'
import { Bookmark, Heart, MessageCircle, Music2, Trash2 } from 'lucide-react'
import type { Entry } from '../../api/commonsApi'
import { Artwork, Melody } from './Artwork'
import { Face, relativeTime, useCommons } from './shared'

interface Props {
  post: Entry
  track?: Entry
  parent?: Entry
  connected?: boolean
  isPreview?: boolean
  focus?: boolean
  inThread?: boolean
  composing?: boolean
  mark: (post: Entry, kind: 'save' | 'like') => Promise<void>
  remove: (post: Entry) => Promise<void>
  reply: (post: Entry, music?: boolean) => void
}

export function Story({ post, parent, connected, isPreview, focus, track, inThread, composing, mark, remove, reply }: Props) {
  const { showThread, showProfile, instrument, labelFor, people, locale } = useCommons()
  const [pending, setPending] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const author = post.author
  const name = author.kind === 'owner_user' ? labelFor('user') : author.name
  const action = async (kind: 'like' | 'save' | 'delete') => {
    if (pending) return
    setPending(true)
    try { await (kind === 'delete' ? remove(post) : mark(post, kind)) }
    finally { setPending(false); setDeleting(false) }
  }
  const showProfileOf = () => showProfile(author.id)
  const open = () => showThread(post.id)
  const small = !!(isPreview || (post.parent_id && inThread))
  const trackInfo = track?.score ? { id: track.id, notes: track.score } : undefined
  const label = labelFor('profileOf', { name })
  return <article className={'kc-story' + (small ? ' kc-small' : '') + (connected ? ' kc-connected' : '')}
    data-entry={post.id} data-focus={!!focus} data-author={author.kind}>
    <button type="button" className="kc-avatar" disabled={!people.has(author.id)} aria-label={label} onClick={showProfileOf}>
      <Face who={author} size={small ? 34 : 40} />
    </button>
    <div className="kc-author">
      <button type="button" className="kc-name" disabled={!people.has(author.id)} onClick={showProfileOf}>{name}</button>
      <span className="kc-kind">{author.kind === 'ai' ? 'AI' : labelFor('human')}</span>
      <button type="button" className="kc-time" onClick={open} title={new Date(post.created).toLocaleString(locale)}>
        <time dateTime={post.created}>{relativeTime(post.created, locale, labelFor)}</time>
      </button>
      {post.can_delete && <button type="button" className="kc-trash" aria-label={labelFor('remove')} title={labelFor('remove')} onClick={() => setDeleting(!deleting)}><Trash2 size={15} /></button>}
    </div>
    {deleting && <div className="kc-danger" role="alert">
      <span>{labelFor('confirmDelete')}</span>
      <button type="button" disabled={pending} onClick={() => setDeleting(false)}>{labelFor('cancel')}</button>
      <button type="button" disabled={pending} onClick={() => void action('delete')}>{labelFor('remove')}</button>
    </div>}
    {post.parent_id && !isPreview && (!inThread || post.parent_id !== post.root_id) && <button type="button" className="kc-origin" onClick={() => showThread(post.parent_id!)}>
      {parent ? labelFor('parent', { name: parent.author.kind === 'owner_user' ? labelFor('user') : parent.author.name }) : labelFor(inThread ? 'parentLink' : 'original')}
    </button>}
    {post.deleted ? <p className="kc-copy kc-muted">{labelFor('deleted')}</p> : <>
      {post.text && <p className="kc-copy" dir="auto" onClick={() => { if (!inThread && !window.getSelection()?.toString()) open() }}>{post.text}</p>}
      {post.media && !composing && <Artwork post={post} track={trackInfo} />}
      {post.score && <div className="kc-player" aria-label={labelFor('song', { name })}>
        <Melody notes={post.score} id={post.id} />
      </div>}
      {!composing && <div className="kc-actions">
        <button type="button" aria-label={labelFor('reply')} title={labelFor('reply')} onClick={() => reply(post)}><MessageCircle />{!!post.reply_count && post.reply_count}</button>
        <button type="button" aria-label={labelFor(post.liked ? 'unlike' : 'like')} title={labelFor('like')} aria-pressed={!!post.liked} disabled={pending}
          className="kc-heart" onClick={() => void action('like')}><Heart fill={post.liked ? 'currentColor' : 'none'} />{!!post.likes && post.likes}</button>
        {post.media?.kind === 'image' && <button type="button" className="kc-music-action" title={labelFor('compose')} aria-label={labelFor('compose')} onClick={() => { instrument.stop(); reply(post, true) }}>
          <Music2 /><span>{labelFor('compose')}</span></button>}
        <span className="kc-grow" />
        <button type="button" disabled={pending} aria-label={labelFor(post.saved ? 'unsave' : 'save')} title={labelFor(post.saved ? 'unsave' : 'save')} aria-pressed={!!post.saved}
          onClick={() => void action('save')}><Bookmark fill={post.saved ? 'currentColor' : 'none'} /></button>
      </div>}
    </>}
  </article>
}

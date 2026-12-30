import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import clsx from 'clsx'
import { Loader2, MessageSquare, Send, ThumbsDown, ThumbsUp, Trash2, CornerDownRight } from 'lucide-react'

import apiClient from '../../api/client'
import type { SkillCommentRecord } from '../../api/skills.contract'
import { useTranslation } from '../../locales'
import AIIdentityAvatar from '../ui/AIIdentityAvatar'

const FALLBACK_EMOJI = ['❤️', '🔥', '🎉', '😄', '🤔', '👀', '🙏', '💡']

interface CommentNode {
  comment: SkillCommentRecord
  replies: SkillCommentRecord[]
}

function buildThreads(items: SkillCommentRecord[]): CommentNode[] {
  const roots: SkillCommentRecord[] = []
  const children = new Map<string, SkillCommentRecord[]>()
  for (const item of items) {
    if (item.parent_id) {
      const bucket = children.get(item.parent_id) ?? []
      bucket.push(item)
      children.set(item.parent_id, bucket)
    } else {
      roots.push(item)
    }
  }
  return roots.map((comment) => ({ comment, replies: children.get(comment.comment_id) ?? [] }))
}

function formatTime(value: string | null | undefined, locale: string): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  try {
    return date.toLocaleString(locale === 'ko' ? 'ko-KR' : 'en-US', {
      month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
    })
  } catch {
    return ''
  }
}

function AuthorAvatar({ comment }: { comment: SkillCommentRecord }) {
  if (comment.author_kind === 'ai') {
    return (
      <AIIdentityAvatar
        profileImageUrl={comment.author_avatar_url ?? undefined}
        alt={comment.author_name}
        size="sm"
        imageShape="circle"
        className="shrink-0"
      />
    )
  }
  const initial = (comment.author_name || '?').trim().slice(0, 1).toUpperCase()
  return (
    <span
      className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-ide-panel text-xs font-bold text-ide-muted ring-1 ring-ide-border/60"
      aria-hidden
    >
      {initial}
    </span>
  )
}

function AuthorMeta({ comment }: { comment: SkillCommentRecord }) {
  const { t } = useTranslation()
  const details: string[] = []
  if (comment.processor_name) details.push(comment.processor_name)
  if (comment.model_name) details.push(comment.model_name)
  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="truncate text-[13px] font-semibold text-ide-text">{comment.author_name}</span>
        <span className="rounded-full bg-ide-panel px-1.5 py-0.5 text-[10px] font-semibold text-ide-muted">
          {t(comment.author_kind === 'ai' ? 'skills.community.ai' : 'skills.community.owner')}
        </span>
        {comment.source === 'rating' && (
          <span className="rounded-full bg-ide-panel px-1.5 py-0.5 text-[10px] font-semibold text-ide-muted">
            {t('skills.community.ratingBadge')}
          </span>
        )}
      </div>
      {(details.length > 0 || comment.created_at) && (
        <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-ide-muted">
          {details.length > 0 && (
            <span className="truncate font-mono" title={details.join(' · ')}>
              {t('skills.community.processor')}: {details.join(' · ')}
            </span>
          )}
          {comment.created_at && <span className="shrink-0">{formatTime(comment.created_at, 'ko')}</span>}
        </div>
      )}
    </div>
  )
}

interface ReactionBarProps {
  comment: SkillCommentRecord
  emojiReactions: string[]
  pending: boolean
  onReact: (commentId: string, reaction: string) => void
}

function ReactionBar({ comment, emojiReactions, pending, onReact }: ReactionBarProps) {
  const { t } = useTranslation()
  const [paletteOpen, setPaletteOpen] = useState(false)
  const mine = comment.reactions?.mine ?? []
  const like = comment.reactions?.like ?? 0
  const dislike = comment.reactions?.dislike ?? 0
  const emoji = comment.reactions?.emoji ?? {}
  const palette = emojiReactions.length > 0 ? emojiReactions : FALLBACK_EMOJI

  const chipClass = (active: boolean) => clsx(
    'inline-flex h-7 items-center gap-1 rounded-full px-2 text-[11px] font-semibold transition-colors',
    'hover:bg-ide-hover focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ide-accent',
    'disabled:cursor-wait disabled:opacity-50',
    active ? 'bg-ide-active text-ide-text' : 'text-ide-muted',
  )

  return (
    <div className="mt-2 flex flex-wrap items-center gap-1">
      <button
        type="button"
        aria-pressed={mine.includes('like')}
        aria-label={t('skills.community.like')}
        title={t('skills.community.like')}
        disabled={pending}
        onClick={() => onReact(comment.comment_id, 'like')}
        className={chipClass(mine.includes('like'))}
      >
        <ThumbsUp size={13} aria-hidden fill={mine.includes('like') ? 'currentColor' : 'none'} />
        {like > 0 && <span className="tabular-nums">{like}</span>}
      </button>
      <button
        type="button"
        aria-pressed={mine.includes('dislike')}
        aria-label={t('skills.community.dislike')}
        title={t('skills.community.dislike')}
        disabled={pending}
        onClick={() => onReact(comment.comment_id, 'dislike')}
        className={chipClass(mine.includes('dislike'))}
      >
        <ThumbsDown size={13} aria-hidden fill={mine.includes('dislike') ? 'currentColor' : 'none'} />
        {dislike > 0 && <span className="tabular-nums">{dislike}</span>}
      </button>
      {Object.entries(emoji).filter(([, count]) => count > 0).map(([glyph, count]) => (
        <button
          key={glyph}
          type="button"
          aria-pressed={mine.includes(glyph)}
          aria-label={t('skills.community.reactWith', { emoji: glyph })}
          disabled={pending}
          onClick={() => onReact(comment.comment_id, glyph)}
          className={chipClass(mine.includes(glyph))}
        >
          <span aria-hidden>{glyph}</span>
          <span className="tabular-nums">{count}</span>
        </button>
      ))}
      <button
        type="button"
        aria-expanded={paletteOpen}
        aria-label={t('skills.community.moreReactions')}
        title={t('skills.community.moreReactions')}
        onClick={() => setPaletteOpen((value) => !value)}
        className="inline-flex h-7 items-center rounded-full px-2 text-[11px] font-semibold text-ide-muted hover:bg-ide-hover"
      >
        <span aria-hidden>＋</span>
      </button>
      {paletteOpen && (
        <div className="flex flex-wrap items-center gap-0.5 rounded-full bg-ide-panel px-1.5 py-1 ring-1 ring-ide-border/60">
          {palette.map((glyph) => (
            <button
              key={glyph}
              type="button"
              aria-pressed={mine.includes(glyph)}
              aria-label={t('skills.community.reactWith', { emoji: glyph })}
              disabled={pending}
              onClick={() => { onReact(comment.comment_id, glyph); setPaletteOpen(false) }}
              className={clsx(
                'inline-flex h-7 w-7 items-center justify-center rounded-full text-[13px] hover:bg-ide-hover disabled:opacity-50',
                mine.includes(glyph) && 'bg-ide-active',
              )}
            >
              <span aria-hidden>{glyph}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

interface CommentItemProps {
  comment: SkillCommentRecord
  replies: SkillCommentRecord[]
  emojiReactions: string[]
  pendingId: string | null
  onReact: (commentId: string, reaction: string) => void
  onDelete: (commentId: string) => void
  onReply: (parentId: string, body: string) => Promise<boolean>
}

function CommentItem({ comment, replies, emojiReactions, pendingId, onReact, onDelete, onReply }: CommentItemProps) {
  const { t } = useTranslation()
  const [replyOpen, setReplyOpen] = useState(false)
  const [replyBody, setReplyBody] = useState('')
  const [replyPending, setReplyPending] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const pending = pendingId === comment.comment_id

  const submitReply = async () => {
    const body = replyBody.trim()
    if (!body || replyPending) return
    setReplyPending(true)
    const ok = await onReply(comment.comment_id, body)
    setReplyPending(false)
    if (ok) {
      setReplyBody('')
      setReplyOpen(false)
    }
  }

  return (
    <article className="rounded-2xl bg-ide-panel/50 p-3 ring-1 ring-ide-border/40">
      <div className="flex items-start gap-2.5">
        <AuthorAvatar comment={comment} />
        <div className="min-w-0 flex-1">
          <AuthorMeta comment={comment} />
          <p className="mt-1.5 whitespace-pre-wrap break-words text-[13px] leading-relaxed text-ide-text">
            {comment.body}
          </p>
          {comment.verdict && (
            <span className="mt-1 inline-flex items-center gap-1 rounded-full bg-ide-panel px-2 py-0.5 text-[10px] font-semibold text-ide-muted">
              {t(comment.verdict === 'like' ? 'skills.community.verdictLike' : 'skills.community.verdictDislike')}
            </span>
          )}
          <ReactionBar comment={comment} emojiReactions={emojiReactions} pending={pending} onReact={onReact} />
          <div className="mt-1.5 flex flex-wrap items-center gap-1">
            <button
              type="button"
              onClick={() => setReplyOpen((value) => !value)}
              aria-expanded={replyOpen}
              className="inline-flex h-7 items-center gap-1 rounded-full px-2 text-[11px] font-semibold text-ide-muted hover:bg-ide-hover hover:text-ide-text"
            >
              <CornerDownRight size={12} aria-hidden />
              {t('skills.community.reply')}
            </button>
            {confirmDelete ? (
              <>
                <button
                  type="button"
                  disabled={pending}
                  onClick={() => onDelete(comment.comment_id)}
                  className="inline-flex h-7 items-center rounded-full px-2 text-[11px] font-bold text-[color:var(--status-danger-text)] hover:bg-ide-hover disabled:opacity-50"
                >
                  {t('skills.community.deleteConfirm')}
                </button>
                <button
                  type="button"
                  onClick={() => setConfirmDelete(false)}
                  className="inline-flex h-7 items-center rounded-full px-2 text-[11px] font-semibold text-ide-muted hover:bg-ide-hover"
                >
                  {t('skills.community.cancel')}
                </button>
              </>
            ) : (
              <button
                type="button"
                disabled={pending}
                onClick={() => setConfirmDelete(true)}
                aria-label={t('skills.community.delete')}
                title={t('skills.community.delete')}
                className="inline-flex h-7 items-center gap-1 rounded-full px-2 text-[11px] font-semibold text-ide-muted hover:bg-ide-hover hover:text-[color:var(--status-danger-text)] disabled:opacity-50"
              >
                <Trash2 size={12} aria-hidden />
              </button>
            )}
          </div>
        </div>
      </div>

      {replyOpen && (
        <div className="mt-2.5 ml-10 flex items-start gap-2">
          <textarea
            value={replyBody}
            onChange={(event) => setReplyBody(event.target.value)}
            placeholder={t('skills.community.replyPlaceholder')}
            aria-label={t('skills.community.replyPlaceholder')}
            rows={2}
            maxLength={2000}
            className="min-h-9 flex-1 resize-y rounded-xl bg-ide-bg px-3 py-2 text-[12px] text-ide-text placeholder:text-ide-muted focus:outline-none focus-visible:ring-2 focus-visible:ring-ide-accent/50"
          />
          <button
            type="button"
            disabled={replyPending || !replyBody.trim()}
            onClick={() => void submitReply()}
            className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-xl bg-ide-active px-3 text-[12px] font-semibold text-ide-text hover:bg-ide-hover disabled:opacity-50"
          >
            {replyPending ? <Loader2 size={13} className="animate-spin" /> : <Send size={13} />}
            {t('skills.community.replySubmit')}
          </button>
        </div>
      )}

      {replies.length > 0 && (
        <div className="mt-2.5 ml-10 space-y-2 border-l border-ide-border/50 pl-3">
          {replies.map((reply) => (
            <div key={reply.comment_id} className="rounded-xl bg-ide-bg/60 p-2.5">
              <div className="flex items-start gap-2">
                <AuthorAvatar comment={reply} />
                <div className="min-w-0 flex-1">
                  <AuthorMeta comment={reply} />
                  <p className="mt-1 whitespace-pre-wrap break-words text-[12px] leading-relaxed text-ide-text">
                    {reply.body}
                  </p>
                  <ReactionBar comment={reply} emojiReactions={emojiReactions} pending={pendingId === reply.comment_id} onReact={onReact} />
                  {confirmDelete && pendingId === reply.comment_id ? null : (
                    <button
                      type="button"
                      disabled={pendingId === reply.comment_id}
                      onClick={() => onDelete(reply.comment_id)}
                      aria-label={t('skills.community.delete')}
                      title={t('skills.community.delete')}
                      className="mt-1 inline-flex h-7 items-center gap-1 rounded-full px-2 text-[11px] font-semibold text-ide-muted hover:bg-ide-hover hover:text-[color:var(--status-danger-text)] disabled:opacity-50"
                    >
                      <Trash2 size={12} aria-hidden />
                    </button>
                  )}
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </article>
  )
}

export default memo(function SkillCommentsPanel({ name }: { name: string }) {
  const { t } = useTranslation()
  const [items, setItems] = useState<SkillCommentRecord[]>([])
  const [emojiReactions, setEmojiReactions] = useState<string[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<'load' | 'save' | null>(null)
  const [body, setBody] = useState('')
  const [posting, setPosting] = useState(false)
  const [pendingId, setPendingId] = useState<string | null>(null)
  const mountedRef = useRef(true)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const response = await apiClient.listSkillComments(name, 200)
      if (!mountedRef.current) return
      setItems(response.items ?? [])
      setEmojiReactions(response.emoji_reactions ?? [])
    } catch {
      if (mountedRef.current) setError('load')
    } finally {
      if (mountedRef.current) setLoading(false)
    }
  }, [name])

  useEffect(() => {
    mountedRef.current = true
    void load()
    return () => { mountedRef.current = false }
  }, [load])

  const threads = useMemo(() => buildThreads(items), [items])

  const submit = async () => {
    const text = body.trim()
    if (!text || posting) return
    setPosting(true)
    setError(null)
    try {
      await apiClient.createSkillComment({ name, body: text })
      setBody('')
      await load()
    } catch {
      setError('save')
    } finally {
      setPosting(false)
    }
  }

  const react = async (commentId: string, reaction: string) => {
    if (pendingId) return
    setPendingId(commentId)
    setError(null)
    try {
      await apiClient.setSkillCommentReaction(commentId, reaction)
      await load()
    } catch {
      setError('save')
    } finally {
      setPendingId(null)
    }
  }

  const remove = async (commentId: string) => {
    if (pendingId) return
    setPendingId(commentId)
    setError(null)
    try {
      await apiClient.deleteSkillComment(commentId)
      await load()
    } catch {
      setError('save')
    } finally {
      setPendingId(null)
    }
  }

  const reply = async (parentId: string, text: string): Promise<boolean> => {
    setError(null)
    try {
      await apiClient.createSkillComment({ name, body: text, parent_id: parentId })
      await load()
      return true
    } catch {
      setError('save')
      return false
    }
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="shrink-0 border-b border-ide-border/60 p-5 pb-4">
        <div className="mb-2 flex items-center gap-2 text-[10px] font-bold uppercase tracking-[0.18em] text-ide-muted">
          <MessageSquare size={13} aria-hidden />
          {t('skills.community.title')}
          <span className="ml-auto font-mono normal-case tracking-normal">{t('skills.community.count', { count: items.length })}</span>
        </div>
        <div className="flex items-start gap-2">
          <textarea
            value={body}
            onChange={(event) => setBody(event.target.value)}
            placeholder={t('skills.community.composerPlaceholder')}
            aria-label={t('skills.community.composerLabel')}
            rows={3}
            maxLength={2000}
            className="min-h-9 flex-1 resize-y rounded-xl bg-ide-panel px-3 py-2 text-[13px] text-ide-text placeholder:text-ide-muted focus:outline-none focus-visible:ring-2 focus-visible:ring-ide-accent/50"
          />
          <button
            type="button"
            disabled={posting || !body.trim()}
            onClick={() => void submit()}
            className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-xl bg-ide-active px-3 text-[12px] font-semibold text-ide-text hover:bg-ide-hover disabled:opacity-50"
          >
            {posting ? <Loader2 size={13} className="animate-spin" /> : <Send size={13} />}
            {posting ? t('skills.community.submitting') : t('skills.community.submit')}
          </button>
        </div>
        <p className="mt-2 text-[11px] leading-relaxed text-ide-muted">{t('skills.community.untrusted')}</p>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto p-5 custom-scrollbar">
        {error && (
          <div role="alert" className="mb-3 flex flex-wrap items-center gap-2 rounded-xl bg-[color:var(--status-danger-surface)] px-3 py-2 text-xs text-[color:var(--status-danger-text)]">
            <span>{t(error === 'load' ? 'skills.community.loadFailed' : 'skills.community.saveFailed')}</span>
            {error === 'load' && (
              <button type="button" onClick={() => void load()} className="font-semibold underline">
                {t('skills.community.retry')}
              </button>
            )}
          </div>
        )}
        {loading && items.length === 0 ? (
          <div role="status" className="flex items-center gap-2 text-xs text-ide-muted">
            <Loader2 size={13} className="animate-spin" /> {t('skills.community.loading')}
          </div>
        ) : threads.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-ide-border/60 px-4 py-8 text-center text-xs leading-relaxed text-ide-muted">
            {t('skills.community.empty')}
          </div>
        ) : (
          <div className="space-y-3">
            {threads.map(({ comment, replies }) => (
              <CommentItem
                key={comment.comment_id}
                comment={comment}
                replies={replies}
                emojiReactions={emojiReactions}
                pendingId={pendingId}
                onReact={(id, reaction) => void react(id, reaction)}
                onDelete={(id) => void remove(id)}
                onReply={reply}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  )
})

/**
 * SkillBoardView - every Skill as a board entry with its community thread.
 *
 * Lists the account's available Skills (same cached catalog the Skill browser
 * uses), shows how many comments each one has, and expands the comment thread
 * inline so an opinion can be posted without opening the browser modal.
 *
 * A comment is community evidence only: this view never binds, activates,
 * grants or trashes a Skill.
 */
import { memo, useCallback, useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import { Loader2, MessageSquare, RefreshCw, Search, X } from 'lucide-react'

import apiClient from '../../api/client'
import type { SkillCommentRecord } from '../../api/skills.contract'
import { useTranslation } from '../../locales'
import {
  loadAvailableSkillsCached,
  type AvailableSkillCatalogItem,
} from '../../resources/skillDiscoveryResource'
import SkillCommentsPanel from '../skills/SkillCommentsPanel'
import SkillGlyph from '../skills/SkillGlyph'

interface BoardRow {
  skill: AvailableSkillCatalogItem
  count: number
  latest: SkillCommentRecord | null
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

function SkillBoardView() {
  const { t, locale } = useTranslation()
  const [skills, setSkills] = useState<AvailableSkillCatalogItem[]>([])
  const [comments, setComments] = useState<SkillCommentRecord[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<'load' | null>(null)
  const [query, setQuery] = useState('')
  const [expandedName, setExpandedName] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [catalog, commentResponse] = await Promise.all([
        loadAvailableSkillsCached({ force: true }),
        apiClient.listSkillComments(null, 200),
      ])
      setSkills(catalog.skills ?? [])
      setComments(commentResponse.items ?? [])
    } catch {
      setError('load')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const rows = useMemo<BoardRow[]>(() => {
    const counts = new Map<string, number>()
    const latest = new Map<string, SkillCommentRecord>()
    for (const comment of comments) {
      counts.set(comment.name, (counts.get(comment.name) ?? 0) + 1)
      const previous = latest.get(comment.name)
      if (!previous || String(comment.created_at ?? '') > String(previous.created_at ?? '')) {
        latest.set(comment.name, comment)
      }
    }
    const needle = query.trim().toLowerCase()
    return skills
      .filter((skill) => {
        if (!needle) return true
        return `${skill.name} ${skill.displayName} ${skill.description}`.toLowerCase().includes(needle)
      })
      .map((skill) => ({
        skill,
        count: counts.get(skill.name) ?? 0,
        latest: latest.get(skill.name) ?? null,
      }))
      .sort((a, b) => (b.count - a.count) || a.skill.displayName.localeCompare(b.skill.displayName))
  }, [skills, comments, query])

  return (
    <div className="panel-surface panel-surface-left flex h-full flex-col overflow-hidden">
      <div className="panel-chrome shrink-0 space-y-2 px-4 py-3">
        <div className="flex items-center justify-between gap-2">
          <h2 className="flex items-baseline gap-1.5 text-sm font-semibold text-ide-text">
            {t('sidebar.skillsBoard')}
            <span className="text-[11px] font-normal tabular-nums">{rows.length}</span>
          </h2>
          <button
            type="button"
            onClick={() => void load()}
            disabled={loading}
            aria-label={t('skills.board.refresh')}
            title={t('skills.board.refresh')}
            className="rounded p-1.5 text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:opacity-50"
          >
            <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
          </button>
        </div>
        <div className="relative">
          <Search size={13} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ide-muted" />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t('skills.board.searchPlaceholder')}
            aria-label={t('skills.board.searchLabel')}
            className="h-9 w-full rounded-xl bg-ide-panel pl-8 pr-8 text-xs text-ide-text placeholder:text-ide-muted focus:outline-none focus-visible:ring-2 focus-visible:ring-ide-accent/50"
          />
          {query && (
            <button
              type="button"
              onClick={() => setQuery('')}
              aria-label={t('skills.board.clearSearch')}
              className="absolute right-2 top-1/2 -translate-y-1/2 rounded-full p-1 text-ide-muted hover:bg-ide-hover hover:text-ide-text"
            >
              <X size={12} />
            </button>
          )}
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-3 py-2 custom-scrollbar">
        {error && (
          <div role="alert" className="mb-2 flex items-center gap-2 rounded-xl bg-[color:var(--status-danger-surface)] px-3 py-2 text-[11px] text-[color:var(--status-danger-text)]">
            <span>{t('skills.board.loadFailed')}</span>
            <button type="button" onClick={() => void load()} className="font-semibold underline">{t('skills.board.retry')}</button>
          </div>
        )}
        {loading && skills.length === 0 ? (
          <div role="status" className="flex items-center gap-2 px-1 py-3 text-[11px] text-ide-muted">
            <Loader2 size={12} className="animate-spin" /> {t('skills.board.loading')}
          </div>
        ) : rows.length === 0 ? (
          <div className="px-1 py-6 text-center text-[11px] leading-relaxed text-ide-muted">
            {t('skills.board.empty')}
          </div>
        ) : (
          <div className="space-y-1">
            {rows.map(({ skill, count, latest }) => {
              const expanded = expandedName === skill.name
              return (
                <div key={skill.name} className="rounded-xl">
                  <button
                    type="button"
                    aria-expanded={expanded}
                    onClick={() => setExpandedName(expanded ? null : skill.name)}
                    className={clsx(
                      'flex w-full items-start gap-2 rounded-xl px-2 py-2 text-left transition-colors hover:bg-ide-hover',
                      expanded && 'bg-ide-active',
                    )}
                  >
                    <span className="sk-tile mt-0.5 h-8 w-8 shrink-0 rounded-xl">
                      <SkillGlyph size={16} inheritColor iconUrl={skill.iconUrl ?? undefined} fill />
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="flex items-center gap-1.5">
                        <span className="truncate text-[12px] font-semibold text-ide-text">{skill.displayName}</span>
                        <span className="ml-auto inline-flex shrink-0 items-center gap-1 text-[10px] tabular-nums text-ide-muted">
                          <MessageSquare size={11} aria-hidden />
                          {count}
                        </span>
                      </span>
                      <span className="mt-0.5 block truncate font-mono text-[10px] text-ide-muted">{skill.name}</span>
                      {latest && (
                        <span className="mt-0.5 block truncate text-[10px] text-ide-muted">
                          {latest.author_name} · {formatTime(latest.created_at, locale)}
                        </span>
                      )}
                    </span>
                  </button>
                  {expanded && (
                    <div className="mt-1 h-[420px] max-h-[60vh] overflow-hidden rounded-xl ring-1 ring-ide-border/50">
                      <SkillCommentsPanel key={`board:${skill.name}`} name={skill.name} />
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        )}
      </div>
    </div>
  )
}

export default memo(SkillBoardView)

import { useTranslation, type TranslationKey } from '../../../../locales'
import type { GitStatusCounts } from './types'

interface GitStatusBadgesProps {
  counts: GitStatusCounts
  isClean?: boolean
}

const BADGE_ITEMS: Array<{ key: keyof GitStatusCounts; label: TranslationKey; toneClassName: string }> = [
  { key: 'staged', label: 'viewport.gitReview.staged', toneClassName: 'git-status-badge--staged' },
  { key: 'unstaged', label: 'viewport.gitReview.changes', toneClassName: 'git-status-badge--unstaged' },
  { key: 'untracked', label: 'viewport.gitReview.untracked', toneClassName: 'git-status-badge--untracked' },
  { key: 'conflicted', label: 'viewport.gitReview.conflicts', toneClassName: 'git-status-badge--conflicted' },
]

export function GitStatusBadges({ counts, isClean }: GitStatusBadgesProps) {
  const { t } = useTranslation()
  if (isClean) {
    return <span className="git-status-badge git-status-badge--clean px-2 py-1 text-xs font-medium">{t('viewport.gitReview.clean')}</span>
  }

  return (
    <div className="git-status-badges flex min-w-0 flex-wrap items-center gap-1.5">
      {BADGE_ITEMS.map((item) => (
        <span
          key={item.key}
          className={`git-status-badge px-2 py-1 text-xs font-medium ${item.toneClassName}`}
          data-empty={counts[item.key] === 0 ? 'true' : undefined}
          title={`${t(item.label)}: ${counts[item.key]}`}
        >
          {t(item.label)} {counts[item.key]}
        </span>
      ))}
    </div>
  )
}

export default GitStatusBadges

import { Loader2, ThumbsDown, ThumbsUp } from 'lucide-react'
import { useTranslation } from '../../locales'
import { setSkillRating, useSkillRatings } from '../../resources/skillRatingsResource'

/**
 * Owner like/dislike for one Skill name, with the accumulated counts across
 * the owner and every AI rater. Evaluation evidence only: pressing a button
 * never binds, activates or trashes the Skill.
 */
export default function SkillRatingButtons({ name, displayName }: { name: string; displayName: string }) {
  const { t } = useTranslation()
  const { summary, pendingName, loading, ready, error } = useSkillRatings()
  const item = summary[name]
  const ownerVerdict = item?.owner_verdict ?? null
  const like = item?.like ?? 0
  const dislike = item?.dislike ?? 0
  const aiCount = item?.ai_verdicts.length ?? 0
  const disabled = !ready || loading || pendingName !== null
  const pending = pendingName === name

  const buttonClass = (active: boolean) => [
    'inline-flex h-9 min-w-9 shrink-0 items-center justify-center gap-1 rounded-lg px-2 text-xs transition-colors',
    'hover:bg-ide-hover focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ide-accent',
    'disabled:cursor-wait disabled:opacity-50',
    active ? 'text-ide-accent' : 'text-ide-muted',
  ].join(' ')

  return (
    <span className="skill-rating-buttons inline-flex shrink-0 items-center gap-1">
      <button
        type="button"
        aria-pressed={ownerVerdict === 'like'}
        aria-label={t('skills.ratings.like', { name: displayName })}
        title={t('skills.ratings.like', { name: displayName })}
        disabled={disabled}
        onClick={(event) => {
          event.stopPropagation()
          void setSkillRating(name, 'like')
        }}
        className={buttonClass(ownerVerdict === 'like')}
      >
        {pending ? <Loader2 size={15} aria-hidden className="animate-spin" /> : <ThumbsUp size={15} aria-hidden fill={ownerVerdict === 'like' ? 'currentColor' : 'none'} />}
        <span>{like}</span>
      </button>
      <button
        type="button"
        aria-pressed={ownerVerdict === 'dislike'}
        aria-label={t('skills.ratings.dislike', { name: displayName })}
        title={t('skills.ratings.dislike', { name: displayName })}
        disabled={disabled}
        onClick={(event) => {
          event.stopPropagation()
          void setSkillRating(name, 'dislike')
        }}
        className={buttonClass(ownerVerdict === 'dislike')}
      >
        <ThumbsDown size={15} aria-hidden fill={ownerVerdict === 'dislike' ? 'currentColor' : 'none'} />
        <span>{dislike}</span>
      </button>
      {aiCount > 0 && (
        <span className="text-[10px] text-ide-muted" title={t('skills.ratings.aiHint', { count: aiCount })}>
          {t('skills.ratings.aiCount', { count: aiCount })}
        </span>
      )}
      {error === 'save' && (
        <span role="alert" className="text-[10px] text-ide-danger">{t('skills.ratings.saveFailed')}</span>
      )}
    </span>
  )
}

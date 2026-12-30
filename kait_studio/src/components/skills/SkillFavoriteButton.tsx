import { Loader2, Star } from 'lucide-react'
import { useTranslation } from '../../locales'
import { setSkillFavorite, useSkillFavorites } from '../../resources/skillFavoritesResource'

export default function SkillFavoriteButton({ name, displayName, projectRoot, processorId }: {
  name: string; displayName: string; projectRoot?: string | null; processorId?: string
}) {
  const { t } = useTranslation()
  const { names, pendingName, loading, ready } = useSkillFavorites()
  const favorite = names.has(name)
  const label = t(favorite ? 'skills.browser.favorites.remove' : 'skills.browser.favorites.add', { name: displayName })
  return <button
    type="button"
    aria-pressed={favorite}
    aria-label={label}
    title={label}
    disabled={!ready || loading || pendingName !== null}
    onClick={(event) => {
      event.stopPropagation()
      void setSkillFavorite(name, !favorite, projectRoot, processorId)
    }}
    className="skill-favorite-button inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-accent focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ide-accent disabled:cursor-wait disabled:opacity-50 aria-pressed:text-ide-accent"
  >
    {pendingName === name ? <Loader2 size={17} aria-hidden className="animate-spin" /> : <Star size={17} aria-hidden fill={favorite ? 'currentColor' : 'none'} />}
  </button>
}

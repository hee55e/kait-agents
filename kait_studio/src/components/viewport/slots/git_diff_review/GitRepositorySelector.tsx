import { useTranslation } from '../../../../locales'
import { ChevronDown } from 'lucide-react'

import type { GitRepositorySummary } from './types'

interface GitRepositorySelectorProps {
  repositories: GitRepositorySummary[]
  selectedRepoId: string | null
  disabled?: boolean
  onSelect: (repoId: string) => void
}

export function GitRepositorySelector({
  repositories,
  selectedRepoId,
  disabled = false,
  onSelect,
}: GitRepositorySelectorProps) {
  const { t } = useTranslation()
  return (
    <label className="git-repository-selector flex min-w-0 items-center gap-2 text-xs text-ide-muted">
      <span className="git-repository-selector__label shrink-0 font-semibold uppercase">{t('viewport.gitReview.repositoryShort')}</span>
      <span className="git-repository-selector__field">
        <select
          className="git-repository-selector__select text-xs"
          value={selectedRepoId || ''}
          disabled={disabled || repositories.length === 0}
          aria-label={t('viewport.gitReview.repository')}
          onChange={(event) => onSelect(event.target.value)}
        >
          {repositories.length === 0 ? (
            <option value="">{t('viewport.gitReview.noRepositories')}</option>
          ) : null}
          {repositories.map((repository) => (
            <option key={repository.repo_id} value={repository.repo_id}>
              {repository.name} · {repository.display_path}
            </option>
          ))}
        </select>
        <ChevronDown className="git-repository-selector__chevron" size={13} aria-hidden="true" />
      </span>
    </label>
  )
}

export default GitRepositorySelector

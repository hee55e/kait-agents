import { useTranslation } from '../../../locales'
import type { ProfileTopAIMetric } from './profileMetricsTypes'

interface ProfileAIPatternsProps {
  topAis: ProfileTopAIMetric[]
}

export default function ProfileAIPatterns({ topAis }: ProfileAIPatternsProps) {
  const { t } = useTranslation()

  // Same unboxed label/value list as the insights column, and the same rule: space
  // separates rows, not lines. Two bordered panels side by side, each holding
  // bordered rows, was the densest box nesting on the page; stripes are the same
  // mistake in a quieter form.
  return (
    <section className="min-w-0">
      <h3 className="text-[15px] font-semibold text-ide-text">
        {t('userSettings.profile.aiPatterns.title')}
      </h3>
      <dl className="mt-3 space-y-3.5">
        {topAis.length > 0 ? topAis.map((ai) => (
          <div
            key={ai.ai_instance_id || ai.name}
            className="flex items-baseline justify-between gap-4"
          >
            <dt className="min-w-0">
              <span className="block truncate text-[13px] font-medium text-ide-text">{ai.name}</span>
              <span className="mt-0.5 block truncate text-[11px] text-ide-muted">
                {t('userSettings.profile.aiPatterns.meta', { messages: ai.message_count, sessions: ai.session_count })}
              </span>
            </dt>
            <dd className="shrink-0 text-[13px] font-medium tabular-nums text-ide-muted">
              {Math.round(ai.share_ratio * 100)}%
            </dd>
          </div>
        )) : (
          <p className="py-2.5 text-[13px] text-ide-muted">
            {t('userSettings.profile.aiPatterns.empty')}
          </p>
        )}
      </dl>
    </section>
  )
}

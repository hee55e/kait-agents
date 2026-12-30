import { memo, useState, type Dispatch, type SetStateAction } from 'react'
import { ChevronDown, ChevronRight, CircleDot, Database, FileText, Globe2, Search } from 'lucide-react'
import { useTranslation, type TranslationKey } from '../../../../locales'
import { InlineProcessRow, InlineProcessSegment } from '../common/InlineProcessSegment'
import { formatNativeToolProviderLabel, formatUsageVisibilityLabel } from './metadataBadges'
import {
  normalizeWebResearchDossier,
  type WebResearchBlockLike,
  type WebResearchSource,
} from './webResearchDossier'

export interface WebResearchStyleProps {
  block: WebResearchBlockLike
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

type WebResearchTranslator = (key: TranslationKey, params?: Record<string, string | number>) => string
const webResearchKey = (suffix: string): TranslationKey => `toolSegments.webResearch.${suffix}` as TranslationKey
const nativeMetadataKey = (suffix: string): TranslationKey => `toolSegments.nativeMetadata.${suffix}` as TranslationKey

function countText(t: WebResearchTranslator, count: number, singularSuffix: string, pluralSuffix = `${singularSuffix}Plural`): string {
  return t(webResearchKey(`counts.${count === 1 ? singularSuffix : pluralSuffix}`), { count: count.toLocaleString() })
}

function sourceTitle(source: WebResearchSource): string {
  return source.title || source.domain || source.url
}

function sourceMeta(source: WebResearchSource): string {
  const parts = [source.domain, source.path && source.path !== '/' ? source.path : null, source.age]
    .filter((part): part is string => Boolean(part))
  return parts.join(' ')
}

function actionTitle(action: { label: string; query?: string; url?: string }): string {
  return action.query || action.url || action.label
}

function actionMeta(action: { label: string; status?: string }): string {
  return [action.label, action.status].filter(Boolean).join(' · ')
}

function buildCollapsedSummary(t: WebResearchTranslator, sourceCount: number, queryCount: number, actionCount: number): string | null {
  if (queryCount > 0) return countText(t, queryCount, 'search')
  if (sourceCount > 0) return countText(t, sourceCount, 'source')
  if (actionCount > 0) return countText(t, actionCount, 'step')
  return null
}

function shouldDisplayAttribution(value: unknown): boolean {
  if (typeof value !== 'string') return false
  const normalized = value.trim()
  return Boolean(normalized && normalized.toLowerCase() !== 'unknown')
}

function WebResearchStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: WebResearchStyleProps) {
  const { t } = useTranslation()
  const [localExpanded, setLocalExpanded] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded
  const dossier = normalizeWebResearchDossier(block)
  const running = !block.completed && !dossier.failed
  const summary = buildCollapsedSummary(t, dossier.sources.length, dossier.queries.length, dossier.actions.length)
  const statusLabel = dossier.providerLabel || dossier.phaseLabel
  const tone = dossier.failed ? 'failed' : running ? 'running' : dossier.complete ? 'complete' : 'neutral'
  const [showAllSources, setShowAllSources] = useState(false)
  const [showAllQueries, setShowAllQueries] = useState(false)
  const visibleSources = showAllSources ? dossier.sources : dossier.sources.slice(0, 8)
  const hiddenSourceCount = Math.max(0, dossier.sources.length - visibleSources.length)
  const visibleQueries = showAllQueries ? dossier.queries : dossier.queries.slice(0, 5)
  const hiddenQueryCount = Math.max(0, dossier.queries.length - visibleQueries.length)
  const runtimeProviderLabel = formatNativeToolProviderLabel(block.provider)
  const nativeOwnerLabel = formatNativeToolProviderLabel(block.nativeToolProvider)
  const attributionLabel = shouldDisplayAttribution(block.attributionProvider)
    ? formatNativeToolProviderLabel(block.attributionProvider)
    : null
  const usageLabel = formatUsageVisibilityLabel(block.usageObservability, t)

  return (
    <InlineProcessSegment
      icon={Globe2}
      label={t(webResearchKey('labels.webResearch')) || dossier.toolLabel}
      summary={summary}
      statusLabel={statusLabel}
      expanded={expanded}
      onToggle={() => setExpanded(!expanded)}
      tone={tone}
      ariaLabel={expanded ? t(webResearchKey('aria.collapseDetails')) : t(webResearchKey('aria.expandDetails'))}
    >
      {visibleQueries.map((query, index) => (
        <InlineProcessRow
          key={`query:${query}:${index}`}
          icon={Search}
          title={query}
          meta={t(webResearchKey('labels.query'))}
          titleText={query}
        />
      ))}
      {dossier.queries.length > 5 ? (
        <InlineProcessRow
          icon={showAllQueries ? ChevronDown : ChevronRight}
          title={showAllQueries ? t(webResearchKey('actions.showFewerQueries')) : t(webResearchKey('actions.showMoreQueries'), { count: hiddenQueryCount.toLocaleString() })}
          button={{
            onClick: () => setShowAllQueries((value) => !value),
            ariaExpanded: showAllQueries,
            ariaLabel: showAllQueries ? t(webResearchKey('aria.showFewerQueries')) : t(webResearchKey('aria.showMoreQueries'), { count: hiddenQueryCount.toLocaleString() }),
          }}
        />
      ) : null}
      {visibleSources.map((source, index) => (
        <InlineProcessRow
          key={`source:${source.url}:${index}`}
          icon={Globe2}
          title={sourceTitle(source)}
          meta={sourceMeta(source)}
          detail={source.excerpt}
          href={source.url}
          titleText={source.url}
        />
      ))}
      {dossier.sources.length > 8 ? (
        <InlineProcessRow
          icon={showAllSources ? ChevronDown : ChevronRight}
          title={showAllSources ? t(webResearchKey('actions.showFewerSources')) : t(webResearchKey('actions.showMoreSources'), { count: hiddenSourceCount.toLocaleString() })}
          button={{
            onClick: () => setShowAllSources((value) => !value),
            ariaExpanded: showAllSources,
            ariaLabel: showAllSources ? t(webResearchKey('aria.showFewerSources')) : t(webResearchKey('aria.showMoreSources'), { count: hiddenSourceCount.toLocaleString() }),
          }}
        />
      ) : null}
      {dossier.actions.map((action, index) => (
        <InlineProcessRow
          key={`action:${action.label}:${action.query || action.url || index}`}
          icon={CircleDot}
          title={actionTitle(action)}
          meta={actionMeta(action)}
          href={action.url}
          titleText={action.url || action.query || action.label}
        />
      ))}
      {dossier.sources.length === 0 && dossier.queries.length === 0 && dossier.actions.length === 0 && !running ? (
        <InlineProcessRow icon={Database} title={t(webResearchKey('empty.noSourceUrls'))} />
      ) : null}
      {dossier.evidenceSnippets.map((snippet, index) => (
        <InlineProcessRow
          key={`evidence:${index}`}
          icon={FileText}
          title={snippet}
          meta={t(webResearchKey('labels.evidence'))}
          titleText={snippet}
        />
      ))}
      {runtimeProviderLabel ? <InlineProcessRow icon={CircleDot} title={`${t(nativeMetadataKey('labels.runtime'))}: ${runtimeProviderLabel}`} /> : null}
      {nativeOwnerLabel ? <InlineProcessRow icon={CircleDot} title={`${t(nativeMetadataKey('labels.nativeOwner'))}: ${nativeOwnerLabel}`} /> : null}
      {attributionLabel ? <InlineProcessRow icon={CircleDot} title={`${t(nativeMetadataKey('labels.attribution'))}: ${attributionLabel}`} /> : null}
      {usageLabel ? <InlineProcessRow icon={CircleDot} title={`${t(nativeMetadataKey('labels.usageVisibility'))}: ${usageLabel}`} /> : null}
      {dossier.relatedData.map((item) => (
        <InlineProcessRow
          key={`related:${item.label}:${item.value}`}
          icon={CircleDot}
          title={`${item.label}: ${item.value}`}
        />
      ))}
    </InlineProcessSegment>
  )
}

export default memo(WebResearchStyle)

import { useId, useMemo, useState } from 'react'
import { Building2, Database, Sparkles } from 'lucide-react'
import { useTranslation } from '../../../../locales'
import type {
  DashboardUsageModelCost30d,
  DashboardUsageModelCostItem,
} from '../../services/dashboardApi'
import { formatCompactNumber, formatPercent, formatWholeNumber } from '../../services/dashboardFormat'
import { UsageCostValue } from './UsageCurrencyDisplay'
import type { UsageCurrencyState } from './usageCurrency'

type RankingMetric = 'cost' | 'ledger' | 'input' | 'output'

type Translate = ReturnType<typeof useTranslation>['t']

interface ProviderModelProfileProps {
  modelCost: DashboardUsageModelCost30d
  currency: UsageCurrencyState
}

interface ProviderSummary {
  key: string
  label: string
  items: DashboardUsageModelCostItem[]
  modelCount: number
  ledgerRows: number
  inputTokens: number
  outputTokens: number
  pricedCostUsd: number
  hasPricedCost: boolean
  primaryModel: DashboardUsageModelCostItem
}

const RANKING_METRICS: readonly RankingMetric[] = ['cost', 'ledger', 'input', 'output']
const MAX_RANKED_MODELS = 7

const PROVIDER_LABELS: Record<string, string> = {
  anthropic: 'Anthropic',
  google: 'Google',
  kimi: 'Kimi',
  moonshot: 'Moonshot',
  openai: 'OpenAI',
  xai: 'xAI',
}

function providerKey(value: string | null | undefined): string {
  return value?.trim().toLowerCase() || 'unknown'
}

function providerLabel(value: string | null | undefined, t: Translate): string {
  const key = providerKey(value)
  if (key === 'unknown') return t('dashboard.usage.providerProfile.unknownProvider')
  return PROVIDER_LABELS[key] ?? value?.trim() ?? key
}

function tokenTotal(item: DashboardUsageModelCostItem): number {
  // Cached tokens are deliberately excluded: providers do not expose a stable
  // inclusion contract, so adding them to input can double-count usage.
  return item.input_tokens + item.output_tokens
}

function rankingValue(item: DashboardUsageModelCostItem, metric: RankingMetric): number | null {
  if (metric === 'cost') return item.cost_usd
  if (metric === 'ledger') return item.ledger_rows
  if (metric === 'input') return item.input_tokens
  return item.output_tokens
}

function formatRankingValue(
  item: DashboardUsageModelCostItem,
  metric: RankingMetric,
  t: Translate
): string {
  const value = rankingValue(item, metric)
  if (value === null) return t('dashboard.usage.modelCost.noRate')
  if (metric === 'cost') return ''
  if (metric === 'ledger') {
    return t('dashboard.usage.providerProfile.ranking.ledgerValue', {
      value: formatWholeNumber(value),
    })
  }
  return t('dashboard.usage.providerProfile.ranking.tokenValue', {
    value: formatCompactNumber(value),
  })
}

function buildProviderSummaries(
  items: DashboardUsageModelCostItem[],
  t: Translate
): ProviderSummary[] {
  const groups = new Map<string, DashboardUsageModelCostItem[]>()
  for (const item of items) {
    const key = providerKey(item.provider)
    const current = groups.get(key)
    if (current) current.push(item)
    else groups.set(key, [item])
  }

  return [...groups.entries()]
    .map(([key, providerItems]) => {
      const pricedCostUsd = providerItems.reduce((sum, item) => sum + (item.cost_usd ?? 0), 0)
      const hasPricedCost = providerItems.some((item) => item.cost_usd !== null)
      const primaryModel = [...providerItems].sort(
        (a, b) => tokenTotal(b) - tokenTotal(a)
      )[0]!
      return {
        key,
        label: providerLabel(providerItems[0]?.provider, t),
        items: providerItems,
        modelCount: providerItems.length,
        ledgerRows: providerItems.reduce((sum, item) => sum + item.ledger_rows, 0),
        inputTokens: providerItems.reduce((sum, item) => sum + item.input_tokens, 0),
        outputTokens: providerItems.reduce((sum, item) => sum + item.output_tokens, 0),
        pricedCostUsd,
        hasPricedCost,
        primaryModel,
      }
    })
    .sort((a, b) => {
      const costDelta = b.pricedCostUsd - a.pricedCostUsd
      if (costDelta !== 0) return costDelta
      return (b.inputTokens + b.outputTokens) - (a.inputTokens + a.outputTokens)
    })
}

export default function ProviderModelProfile({ modelCost, currency }: ProviderModelProfileProps) {
  const { t } = useTranslation()
  const [metric, setMetric] = useState<RankingMetric>('cost')
  const rankingListId = useId()

  const providers = useMemo(
    () => buildProviderSummaries(modelCost.items, t),
    [modelCost.items, t]
  )

  const rankedModels = useMemo(() => {
    return [...modelCost.items]
      .sort((a, b) => {
        const aValue = rankingValue(a, metric)
        const bValue = rankingValue(b, metric)
        const delta = (bValue ?? -1) - (aValue ?? -1)
        if (delta !== 0) return delta
        return tokenTotal(b) - tokenTotal(a)
      })
      .slice(0, MAX_RANKED_MODELS)
  }, [metric, modelCost.items])

  const metricTotal = useMemo(
    () => modelCost.items.reduce((sum, item) => sum + (rankingValue(item, metric) ?? 0), 0),
    [metric, modelCost.items]
  )
  const metricMax = Math.max(...rankedModels.map((item) => rankingValue(item, metric) ?? 0), 1)
  const providerCostTotal = providers.reduce((sum, provider) => sum + provider.pricedCostUsd, 0)
  const hasAnyPricedCost = providers.some((provider) => provider.hasPricedCost)
  const topProvider = providers[0]
  const topCostModel = useMemo(
    () => [...modelCost.items]
      .filter((item) => item.cost_usd !== null)
      .sort((a, b) => (b.cost_usd ?? 0) - (a.cost_usd ?? 0))[0],
    [modelCost.items]
  )
  const topLedgerModel = useMemo(
    () => [...modelCost.items].sort((a, b) => b.ledger_rows - a.ledger_rows)[0],
    [modelCost.items]
  )

  if (providers.length === 0) return null

  return (
    <section className="dashboard-feature-card dashboard-col-12 dashboard-provider-profile">
      <div className="dashboard-provider-profile__header">
        <div>
          <p className="dashboard-eyebrow">{t('dashboard.usage.providerProfile.eyebrow')}</p>
          <h3 className="text-sm font-semibold text-ide-text">
            {t('dashboard.usage.providerProfile.headline')}
          </h3>
          <p className="dashboard-support-copy">
            {t('dashboard.usage.providerProfile.description')}
          </p>
        </div>
        {topProvider && topLedgerModel ? (
          <div className="dashboard-provider-profile__insight" aria-label={t('dashboard.usage.providerProfile.insightLabel')}>
            <Sparkles size={14} aria-hidden />
            <span>
              {providerCostTotal > 0 && topCostModel
                ? t('dashboard.usage.providerProfile.insight', {
                    provider: topProvider.label,
                    providerShare: formatPercent(topProvider.pricedCostUsd / providerCostTotal),
                    model: topCostModel.model,
                  })
                : hasAnyPricedCost
                  ? t('dashboard.usage.providerProfile.insightZeroPriced', {
                      model: topLedgerModel.model,
                    })
                  : t('dashboard.usage.providerProfile.insightUnpriced', {
                      model: topLedgerModel.model,
                    })}
            </span>
          </div>
        ) : null}
      </div>

      <div className="dashboard-provider-profile__grid mt-3">
        {providers.map((provider, index) => {
          const costShare = providerCostTotal > 0 ? provider.pricedCostUsd / providerCostTotal : 0
          const providerMixTotal = provider.items.reduce(
            (sum, item) => sum + tokenTotal(item),
            0
          )
          const modelMix = [...provider.items]
            .sort((a, b) => tokenTotal(b) - tokenTotal(a))
            .slice(0, 3)

          return (
            <article
              key={provider.key}
              className="dashboard-provider-card"
              data-provider-tone={(index % 4) + 1}
            >
              <div className="dashboard-provider-card__identity">
                <span className="dashboard-provider-card__avatar" aria-hidden>
                  {provider.label.slice(0, 1).toUpperCase()}
                </span>
                <span>
                  <strong>{provider.label}</strong>
                  <small>
                    {t('dashboard.usage.providerProfile.providerMeta', {
                      models: formatWholeNumber(provider.modelCount),
                      entries: formatWholeNumber(provider.ledgerRows),
                    })}
                  </small>
                </span>
                <span className="dashboard-provider-card__share">
                  {providerCostTotal > 0 && provider.hasPricedCost ? formatPercent(costShare) : '—'}
                  <small>{t('dashboard.usage.providerProfile.costShare')}</small>
                </span>
              </div>

              <div className="dashboard-provider-card__facts">
                <span>
                  <small>{t('dashboard.usage.providerProfile.cost')}</small>
                  <strong>
                    {provider.hasPricedCost ? (
                      <UsageCostValue valueUsd={provider.pricedCostUsd} currency={currency} fallback="—" />
                    ) : '—'}
                  </strong>
                </span>
                <span>
                  <small>{t('dashboard.usage.providerProfile.primaryModel')}</small>
                  <strong title={provider.primaryModel.model}>{provider.primaryModel.model}</strong>
                </span>
                <span>
                  <small>{t('dashboard.usage.providerProfile.tokenMix')}</small>
                  <strong>
                    {t('dashboard.usage.providerProfile.tokenMixValue', {
                      input: formatCompactNumber(provider.inputTokens),
                      output: formatCompactNumber(provider.outputTokens),
                    })}
                  </strong>
                </span>
              </div>

              <div
                className="dashboard-provider-card__mix"
                role="group"
                aria-label={t('dashboard.usage.providerProfile.modelMix')}
              >
                {modelMix.map((item) => {
                  const mixValue = tokenTotal(item)
                  const share = providerMixTotal > 0 ? mixValue / providerMixTotal : 0
                  return (
                    <span key={`${provider.key}:${item.model}`}>
                      <i style={{ width: `${Math.max(4, share * 100)}%` }} />
                      <small title={item.model}>{item.model}</small>
                      <b>{formatPercent(share)}</b>
                    </span>
                  )
                })}
              </div>
            </article>
          )
        })}
      </div>

      <div className="dashboard-model-ranking mt-4">
        <div className="dashboard-model-ranking__header">
          <div>
            <div className="dashboard-model-ranking__title">
              <Database size={14} aria-hidden />
              <strong>{t('dashboard.usage.providerProfile.ranking.title')}</strong>
            </div>
            <p className="dashboard-support-copy">
              {t(`dashboard.usage.providerProfile.ranking.description.${metric}` as never)}
            </p>
          </div>
          <div className="dashboard-model-ranking__metrics" aria-label={t('dashboard.usage.providerProfile.ranking.metricLabel')}>
            {RANKING_METRICS.map((item) => (
              <button
                key={item}
                type="button"
                className={item === metric ? 'dashboard-model-ranking__metric dashboard-model-ranking__metric--active' : 'dashboard-model-ranking__metric'}
                aria-pressed={item === metric}
                aria-controls={rankingListId}
                onClick={() => setMetric(item)}
              >
                {t(`dashboard.usage.providerProfile.ranking.metric.${item}` as never)}
              </button>
            ))}
          </div>
        </div>

        <div
          id={rankingListId}
          className="dashboard-model-ranking__list mt-3"
          aria-live="polite"
        >
          {rankedModels.map((item, index) => {
            const value = rankingValue(item, metric)
            const share = metricTotal > 0 && value !== null ? value / metricTotal : 0
            const width = value === null ? 0 : Math.max(2, (value / metricMax) * 100)
            return (
              <article key={`${providerKey(item.provider)}:${item.model}`} className="dashboard-model-ranking__row">
                <span className={index === 0 ? 'dashboard-model-ranking__rank dashboard-model-ranking__rank--top' : 'dashboard-model-ranking__rank'}>
                  {index + 1}
                </span>
                <span className="dashboard-model-ranking__model">
                  <span className="dashboard-model-ranking__provider-mark" aria-hidden>
                    <Building2 size={12} />
                  </span>
                  <span>
                    <strong>{item.model}</strong>
                    <small>{providerLabel(item.provider, t)}</small>
                  </span>
                </span>
                <span className="dashboard-model-ranking__bar" aria-hidden>
                  <i style={{ width: `${width}%` }} />
                </span>
                <span className="dashboard-model-ranking__share">
                  {value === null ? '—' : formatPercent(share)}
                </span>
                <strong className="dashboard-model-ranking__value">
                  {metric === 'cost' ? (
                    <UsageCostValue
                      valueUsd={item.cost_usd}
                      serverUsdDisplay={item.display_cost_usd}
                      currency={currency}
                      fallback={t('dashboard.usage.modelCost.noRate')}
                    />
                  ) : formatRankingValue(item, metric, t)}
                </strong>
              </article>
            )
          })}
        </div>
        <p className="dashboard-support-copy mt-2">
          {t('dashboard.usage.providerProfile.ranking.scope', {
            shown: formatWholeNumber(rankedModels.length),
            total: formatWholeNumber(modelCost.items.length),
          })}
        </p>
      </div>
    </section>
  )
}

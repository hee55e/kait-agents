import type { TranslationKey } from '../../../locales'
import type { WorldCapabilityStatus, WorldRoute } from './worldTypes'

export const ROUTE_ORDER: WorldRoute[] = [
  'QUERY->WEB_RESULTS',
  'URL->DOCUMENT',
  'DOCUMENT->MATCH_SPANS',
  'QUERY->IMAGE_RESULTS',
  'TIME_QUERY->TIME_SNAPSHOT',
  'EXPRESSION->CALCULATION_RESULT',
  'URL->SITE_CRAWL',
  'URL->SITE_MAP',
  'QUERY->RESEARCH_REPORT',
]

export const ROUTE_LABEL_KEYS: Record<WorldRoute, TranslationKey> = {
  'QUERY->WEB_RESULTS': 'worldConnector.routes.QUERY_WEB_RESULTS',
  'URL->DOCUMENT': 'worldConnector.routes.URL_DOCUMENT',
  'DOCUMENT->MATCH_SPANS': 'worldConnector.routes.DOCUMENT_MATCH_SPANS',
  'QUERY->IMAGE_RESULTS': 'worldConnector.routes.QUERY_IMAGE_RESULTS',
  'TIME_QUERY->TIME_SNAPSHOT': 'worldConnector.routes.TIME_QUERY_TIME_SNAPSHOT',
  'EXPRESSION->CALCULATION_RESULT': 'worldConnector.routes.EXPRESSION_CALCULATION_RESULT',
  'URL->SITE_CRAWL': 'worldConnector.routes.URL_SITE_CRAWL',
  'URL->SITE_MAP': 'worldConnector.routes.URL_SITE_MAP',
  'QUERY->RESEARCH_REPORT': 'worldConnector.routes.QUERY_RESEARCH_REPORT',
}

export const EMPTY_ROUTE_SELECTIONS: Partial<Record<WorldRoute, string | null>> = Object.fromEntries(
  ROUTE_ORDER.map((route) => [route, null]),
) as Partial<Record<WorldRoute, string | null>>

export const CAPABILITY_STATUS_ORDER: Record<WorldCapabilityStatus, number> = {
  available: 0,
  configured_but_blocked: 1,
  supported_but_unconfigured: 2,
  unsupported: 3,
}

export const CAPABILITY_STATUS_LABEL_KEYS: Record<WorldCapabilityStatus, TranslationKey> = {
  available: 'worldConnector.statuses.available',
  configured_but_blocked: 'worldConnector.statuses.configured_but_blocked',
  supported_but_unconfigured: 'worldConnector.statuses.supported_but_unconfigured',
  unsupported: 'worldConnector.statuses.unsupported',
}

export const WORLD_CAPABILITY_STATUSES: WorldCapabilityStatus[] = [
  'available',
  'configured_but_blocked',
  'supported_but_unconfigured',
  'unsupported',
]

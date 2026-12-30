import {
  AlertTriangle,
  CheckCircle2,
  CircleDashed,
  Compass,
  Cpu,
  FileText,
  Image as ImageIcon,
  Route,
  Search,
  Network,
  Map,
  XCircle,
  type LucideIcon,
} from 'lucide-react'

import type { WorldCapabilityStatus, WorldRoute } from './worldTypes'

export const CAPABILITY_STATUS_ICONS: Record<WorldCapabilityStatus, LucideIcon> = {
  available: CheckCircle2,
  configured_but_blocked: AlertTriangle,
  supported_but_unconfigured: CircleDashed,
  unsupported: XCircle,
}

export const ROUTE_ICONS: Record<WorldRoute, LucideIcon> = {
  'QUERY->WEB_RESULTS': Search,
  'URL->DOCUMENT': FileText,
  'DOCUMENT->MATCH_SPANS': Route,
  'QUERY->IMAGE_RESULTS': ImageIcon,
  'TIME_QUERY->TIME_SNAPSHOT': Compass,
  'EXPRESSION->CALCULATION_RESULT': Cpu,
  'URL->SITE_CRAWL': Network,
  'URL->SITE_MAP': Map,
  'QUERY->RESEARCH_REPORT': FileText,
}

export const getCapabilityStatusClassName = (status: WorldCapabilityStatus): string =>
  `world-connector-status-pill world-connector-status-pill--${status.replace(/_/g, '-')}`

export const getRouteStatusClassName = (status: WorldCapabilityStatus | undefined): string =>
  `world-connector-route-node world-connector-route-node--${(status || 'unsupported').replace(/_/g, '-')}`

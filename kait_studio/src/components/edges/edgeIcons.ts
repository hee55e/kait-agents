import {
  ArrowRight,
  GitBranch,
  GitMerge,
  Filter,
  Shuffle,
  RefreshCw,
  AlertTriangle,
  PauseCircle,
  Clock,
  type LucideIcon,
} from 'lucide-react'

export const EDGE_ICON_MAP: Record<string, LucideIcon> = {
  'arrow-right': ArrowRight,
  'git-branch': GitBranch,
  'git-merge': GitMerge,
  'filter': Filter,
  'shuffle': Shuffle,
  'refresh-cw': RefreshCw,
  'alert-triangle': AlertTriangle,
  'pause-circle': PauseCircle,
  'clock': Clock,
}

export const resolveEdgeIcon = (iconName?: string | null): LucideIcon => {
  if (!iconName) return ArrowRight
  return EDGE_ICON_MAP[iconName] || ArrowRight
}

import { PROJECT_TYPE_ICONS, PROJECT_TYPE_LABELS } from './constants'
import type { ProjectType } from './types'

export function getProjectTypeLabel(type: ProjectType): string {
  return PROJECT_TYPE_LABELS[type] || 'Unknown'
}

export function getProjectTypeIcon(type: ProjectType): string {
  return PROJECT_TYPE_ICONS[type] || 'File'
}

/**
 * Project Detector facade
 *
 * Public contract is kept at this path to avoid import churn.
 * Internal responsibilities are split into dedicated modules.
 */

export type {
  ProjectType,
  ProjectFile,
  DetectedProject,
  ProjectConfig,
  DropAnalysis,
} from './projectDetector/types'

export { analyzeDataTransfer, collectDataTransferFiles } from './projectDetector/fileSystem'
export { detectProjectType } from './projectDetector/detection'
export { getProjectTypeLabel, getProjectTypeIcon } from './projectDetector/meta'
export { getFileContent, buildFileContentsMap } from './projectDetector/content'

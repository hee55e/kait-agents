/**
 * ProjectDropModal - Modal for confirming project preview
 *
 * Displayed when user drops a directory/file on the viewport.
 * Shows detected project type and preview options.
 */
import { memo, useState, useCallback } from 'react'
import {
  FolderOpen,
  FileCode,
  Globe,
  Image,
  Film,
  FileText,
  Atom,
  Eye,
  Code,
  Settings,
  X,
  ChevronDown,
  ChevronRight,
} from 'lucide-react'
import { Modal, ModalHeader, ModalBody, ModalFooter } from '../ui/Modal'
import type { DetectedProject, ProjectType } from '../../utils/projectDetector'
import { getProjectTypeLabel } from '../../utils/projectDetector'
import { useTranslation } from '../../locales'

// =============================================================================
// Types
// =============================================================================

export interface ProjectDropModalProps {
  open: boolean
  onClose: () => void
  onConfirm: (options: ProjectOpenOptions) => void
  project: DetectedProject | null
}

export interface ProjectOpenOptions {
  mode: 'preview' | 'code' | 'split'
  project: DetectedProject
  settings: ProjectSettings
}

export interface ProjectSettings {
  autoReload: boolean
  showConsole: boolean
  sandbox: boolean
}

// =============================================================================
// Constants
// =============================================================================

const PROJECT_ICONS: Record<ProjectType, React.ReactNode> = {
  'react-vite': <Atom size={24} />,
  'react-cra': <Atom size={24} />,
  'html': <Globe size={24} />,
  'single-html': <FileCode size={24} />,
  'single-markdown': <FileText size={24} />,
  'single-svg': <Image size={24} />,
  'single-code': <Code size={24} />,
  'single-image': <Image size={24} />,
  'single-media': <Film size={24} />,
  'unsupported': <X size={24} />,
}

const DEFAULT_SETTINGS: ProjectSettings = {
  autoReload: true,
  showConsole: true,
  sandbox: true,
}

// =============================================================================
// Sub-components
// =============================================================================

interface FileTreeProps {
  files: { name: string; relativePath: string; isDirectory: boolean }[]
  maxItems?: number
}

const FileTree = memo(function FileTree({ files, maxItems = 10 }: FileTreeProps) {
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState(false)
  const displayFiles = expanded ? files : files.slice(0, maxItems)
  const hasMore = files.length > maxItems

  // Group by directory
  const grouped = displayFiles.reduce((acc, file) => {
    const parts = file.relativePath.split(/[/\\]/)
    const topLevel = parts[0]

    if (!acc[topLevel]) {
      acc[topLevel] = []
    }
    if (parts.length > 1) {
      acc[topLevel].push(file)
    }
    return acc
  }, {} as Record<string, typeof files>)

  return (
    <div className="text-xs font-mono rounded-lg p-3 max-h-48 overflow-y-auto scrollbar-thin">
      {Object.entries(grouped).map(([dir, children]) => (
        <div key={dir} className="mb-1">
          <div className="flex items-center gap-1.5 text-ide-muted">
            <FolderOpen size={12} className="text-ide-accent" />
            <span>{dir}/</span>
          </div>
          {children.slice(0, 5).map((file) => (
            <div
              key={file.relativePath}
              className="flex items-center gap-1.5 pl-4"
            >
              <FileCode size={10} />
              <span className="truncate">{file.name}</span>
            </div>
          ))}
          {children.length > 5 && (
            <div className="pl-4">
              {t('viewport.projectDrop.fileTree.moreFiles', { count: children.length - 5 })}
            </div>
          )}
        </div>
      ))}

      {hasMore && !expanded && (
        <button
          onClick={() => setExpanded(true)}
          className="flex items-center gap-1 text-ide-accent mt-2"
        >
          <ChevronDown size={12} />
          {t('viewport.projectDrop.fileTree.showMore', { count: files.length - maxItems })}
        </button>
      )}
    </div>
  )
})

interface SettingToggleProps {
  label: string
  description: string
  checked: boolean
  onChange: (checked: boolean) => void
}

const SettingToggle = memo(function SettingToggle({
  label,
  description,
  checked,
  onChange,
}: SettingToggleProps) {
  return (
    <label className="flex items-start gap-3 cursor-pointer group">
      <input
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
        className="mt-1 w-4 h-4 rounded border-ide-border checked:bg-ide-accent checked:border-ide-accent focus:ring-2 focus:ring-ide-accent/30"
      />
      <div className="flex-1">
        <div className="text-sm text-ide-text group-hover:text-ide-accent transition-colors">
          {label}
        </div>
        <div className="text-xs text-ide-muted">{description}</div>
      </div>
    </label>
  )
})

// =============================================================================
// ProjectDropModal Component
// =============================================================================

function ProjectDropModal({
  open,
  onClose,
  onConfirm,
  project,
}: ProjectDropModalProps) {
  const { t } = useTranslation()
  const [settings, setSettings] = useState<ProjectSettings>(DEFAULT_SETTINGS)
  const [showAdvanced, setShowAdvanced] = useState(false)

  const handleConfirm = useCallback(
    (mode: 'preview' | 'code' | 'split') => {
      if (!project) return

      onConfirm({
        mode,
        project,
        settings,
      })
      onClose()
    },
    [project, settings, onConfirm, onClose]
  )

  const updateSetting = useCallback(
    <K extends keyof ProjectSettings>(key: K, value: ProjectSettings[K]) => {
      setSettings((prev) => ({ ...prev, [key]: value }))
    },
    []
  )

  if (!project) return null

  const icon = PROJECT_ICONS[project.type] || <FolderOpen size={24} />
  const typeLabel = getProjectTypeLabel(project.type)
  const fileCount = project.files.filter((f) => !f.isDirectory).length
  const dirCount = project.files.filter((f) => f.isDirectory).length

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="md"
      blur
    >
      <ModalHeader
        title={t('viewport.projectDrop.title')}
        subtitle={t('viewport.projectDrop.subtitle')}
        icon={icon}
        onClose={onClose}
      />

      <ModalBody className="space-y-4">
        {/* Project Info */}
        <div className="rounded-xl p-4">
          <div className="flex items-start gap-3">
            <div className="w-12 h-12 rounded-xl flex items-center justify-center text-ide-accent">
              {icon}
            </div>
            <div className="flex-1 min-w-0">
              <h3 className="text-base font-semibold text-ide-text truncate">
                {project.name}
              </h3>
              <div className="flex items-center gap-2 mt-1">
                <span className="px-2 py-0.5 text-xs rounded-full text-ide-accent">
                  {typeLabel}
                </span>
                <span className="text-xs text-ide-muted">
                  {t('viewport.projectDrop.fileCount', { count: fileCount })}
                  {dirCount > 0 && t('viewport.projectDrop.folderCountSuffix', { count: dirCount })}
                </span>
              </div>
              <p className="text-xs text-ide-muted mt-2">{project.description}</p>
            </div>
          </div>
        </div>

        {/* File Tree Preview */}
        <div>
          <div className="text-xs font-medium text-ide-muted mb-2 uppercase tracking-wide">
            {t('viewport.projectDrop.files')}
          </div>
          <FileTree files={project.files} />
        </div>

        {/* Advanced Settings */}
        <div className="border-t border-ide-border pt-4">
          <button
            onClick={() => setShowAdvanced(!showAdvanced)}
            className="flex items-center gap-2 text-sm text-ide-muted hover:text-ide-text transition-colors w-full"
          >
            {showAdvanced ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
            <Settings size={14} />
            <span>{t('viewport.projectDrop.advancedSettings')}</span>
          </button>

          {showAdvanced && (
            <div className="mt-3 space-y-3 pl-6">
              <SettingToggle
                label={t('viewport.projectDrop.settings.autoReload.label')}
                description={t('viewport.projectDrop.settings.autoReload.description')}
                checked={settings.autoReload}
                onChange={(v) => updateSetting('autoReload', v)}
              />
              <SettingToggle
                label={t('viewport.projectDrop.settings.showConsole.label')}
                description={t('viewport.projectDrop.settings.showConsole.description')}
                checked={settings.showConsole}
                onChange={(v) => updateSetting('showConsole', v)}
              />
              <SettingToggle
                label={t('viewport.projectDrop.settings.sandbox.label')}
                description={t('viewport.projectDrop.settings.sandbox.description')}
                checked={settings.sandbox}
                onChange={(v) => updateSetting('sandbox', v)}
              />
            </div>
          )}
        </div>
      </ModalBody>

      <ModalFooter align="between">
        <button onClick={onClose} className="btn-ghost">
          {t('common.cancel')}
        </button>

        <div className="flex items-center gap-2">
          {/* Code only button for non-previewable */}
          {!project.isPreviewable ? (
            <button
              onClick={() => handleConfirm('code')}
              className="btn-primary flex items-center gap-2"
            >
              <Code size={16} />
              {t('viewport.projectDrop.actions.openInEditor')}
            </button>
          ) : (
            <>
              <button
                onClick={() => handleConfirm('code')}
                className="btn-secondary flex items-center gap-2"
              >
                <Code size={16} />
                {t('viewport.projectDrop.actions.code')}
              </button>
              <button
                onClick={() => handleConfirm('preview')}
                className="btn-primary flex items-center gap-2"
              >
                <Eye size={16} />
                {t('viewport.projectDrop.actions.preview')}
              </button>
            </>
          )}
        </div>
      </ModalFooter>
    </Modal>
  )
}

export default memo(ProjectDropModal)

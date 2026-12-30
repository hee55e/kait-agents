import { memo } from 'react'
import {
  FileCode2,
  Eye,
  FileImage,
  FileVideo,
  FileAudio2,
  FileText,
  File,
} from 'lucide-react'
import { Modal, ModalHeader, ModalBody, ModalFooter } from '../ui/Modal'
import type { FileDropTarget } from './dropOpenResolver'
import { useTranslation } from '../../locales'

interface FileDropModalProps {
  open: boolean
  onClose: () => void
  onConfirm: (target: FileDropTarget) => void
  target: FileDropTarget | null
}

function formatSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '-'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`
}

function getExtension(fileName: string): string {
  const dotIndex = fileName.lastIndexOf('.')
  if (dotIndex < 0) return '-'
  return fileName.slice(dotIndex + 1).toLowerCase() || '-'
}

function getPreviewIcon(target: FileDropTarget) {
  if (target.kind === 'file') return <FileCode2 size={24} />

  if (target.previewMediaType === 'image') return <FileImage size={24} />
  if (target.previewMediaType === 'video') return <FileVideo size={24} />
  if (target.previewMediaType === 'audio') return <FileAudio2 size={24} />
  if (target.previewMediaType === 'pdf') return <FileText size={24} />
  return <File size={24} />
}

function getOpenTitle(target: FileDropTarget, t: ReturnType<typeof useTranslation>['t']): string {
  return target.kind === 'preview' ? t('viewport.fileDrop.openPreview') : t('viewport.fileDrop.openFile')
}

function getOpenSubtitle(target: FileDropTarget, t: ReturnType<typeof useTranslation>['t']): string {
  return target.kind === 'preview'
    ? t('viewport.fileDrop.previewSubtitle')
    : t('viewport.fileDrop.fileSubtitle')
}

function getTargetBadge(target: FileDropTarget, t: ReturnType<typeof useTranslation>['t']): string {
  if (target.kind === 'preview') {
    if (target.previewMediaType === 'image') return t('viewport.fileDrop.badges.imagePreview')
    if (target.previewMediaType === 'video') return t('viewport.fileDrop.badges.videoPreview')
    if (target.previewMediaType === 'audio') return t('viewport.fileDrop.badges.audioPreview')
    if (target.previewMediaType === 'pdf') return t('viewport.fileDrop.badges.pdfPreview')
    return t('viewport.fileDrop.badges.preview')
  }
  return t('viewport.fileDrop.badges.fileViewer')
}

function getConfirmLabel(target: FileDropTarget, t: ReturnType<typeof useTranslation>['t']): string {
  return target.kind === 'preview' ? t('viewport.fileDrop.openInPreview') : t('viewport.fileDrop.openInFileViewer')
}

function FileDropModal({ open, onClose, onConfirm, target }: FileDropModalProps) {
  const { t } = useTranslation()
  if (!target) return null

  const icon = getPreviewIcon(target)
  const fileName = target.file.name || 'Dropped File'
  const extension = getExtension(fileName)

  return (
    <Modal open={open} onClose={onClose} size="md" blur>
      <ModalHeader
        title={getOpenTitle(target, t)}
        subtitle={getOpenSubtitle(target, t)}
        icon={icon}
        onClose={onClose}
      />

      <ModalBody className="space-y-4">
        <div className="rounded-xl p-4">
          <div className="flex items-start gap-3">
            <div className="w-12 h-12 rounded-xl flex items-center justify-center text-ide-accent">
              {icon}
            </div>
            <div className="flex-1 min-w-0">
              <h3 className="text-base font-semibold text-ide-text truncate">{fileName}</h3>
              <div className="mt-1 flex flex-wrap items-center gap-2">
                <span className="px-2 py-0.5 text-xs rounded-full text-ide-accent">
                  {getTargetBadge(target, t)}
                </span>
                <span className="text-xs text-ide-muted">.{extension}</span>
                <span className="text-xs text-ide-muted">{formatSize(target.file.size)}</span>
              </div>
              {target.file.path && (
                <p className="mt-2 text-xs text-ide-muted break-all">{target.file.path}</p>
              )}
              {!target.file.path && (
                <p className="mt-2 text-xs text-amber-400">
                  {t('viewport.fileDrop.memoryOnlyWarning')}
                </p>
              )}
            </div>
          </div>
        </div>
      </ModalBody>

      <ModalFooter align="between">
        <button onClick={onClose} className="btn-ghost">
          {t('common.cancel')}
        </button>
        <button
          onClick={() => onConfirm(target)}
          className="btn-primary inline-flex items-center gap-2"
        >
          {target.kind === 'preview' ? <Eye size={16} /> : <FileCode2 size={16} />}
          {getConfirmLabel(target, t)}
        </button>
      </ModalFooter>
    </Modal>
  )
}

export default memo(FileDropModal)

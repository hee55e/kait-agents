import { Upload } from 'lucide-react'
import { useTranslation } from '../../locales'

interface DropZoneOverlayProps {
    isDragging: boolean
}

export function DropZoneOverlay({ isDragging }: DropZoneOverlayProps) {
    const { t } = useTranslation()
    if (!isDragging) return null

    return (
        <div className="absolute inset-0 z-50 flex items-center justify-center pointer-events-none">
            <div className="absolute inset-0 backdrop-blur-sm" />
            <div className="relative flex flex-col items-center gap-4 p-8 rounded-2xl border-2 border-dashed border-ide-accent">
                <div className="w-16 h-16 rounded-2xl flex items-center justify-center">
                    <Upload size={32} className="text-ide-accent animate-bounce" />
                </div>
                <div className="text-center">
                    <div className="text-lg font-semibold text-ide-text">{t('viewport.dropZone.title')}</div>
                    <div className="text-sm text-ide-muted mt-1">
                        {t('viewport.dropZone.subtitle')}
                    </div>
                </div>
            </div>
        </div>
    )
}

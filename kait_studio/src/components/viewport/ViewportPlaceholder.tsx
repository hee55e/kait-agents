import type { ViewportInstance } from '../../types/viewport'
import { VIEW_REGISTRY } from '../../stores/viewportStore'

interface SlotErrorProps {
    type: string
}

interface BackendSlotPlaceholderProps {
    instance: ViewportInstance
}

export function SlotError({ type }: SlotErrorProps) {
    return (
        <div className="flex-1 flex items-center justify-center bg-ide-bg text-ide-muted">
            <div className="text-center">
                <div className="text-lg mb-2">Unknown viewport type</div>
                <div className="text-sm text-red-400">{type}</div>
            </div>
        </div>
    )
}

export function BackendSlotPlaceholder({ instance }: BackendSlotPlaceholderProps) {
    const registry = VIEW_REGISTRY[instance.type as keyof typeof VIEW_REGISTRY]

    return (
        <div className="flex-1 flex flex-col items-center justify-center bg-ide-bg text-ide-muted p-8">
            <div className="text-4xl mb-4 opacity-50">
                {registry?.icon === 'Globe' && '🌐'}
                {registry?.icon === 'FileCode' && '📝'}
                {registry?.icon === 'Terminal' && '💻'}
                {registry?.icon === 'Image' && '🖼️'}
                {registry?.icon === 'Sparkles' && '✨'}
            </div>
            <div className="text-lg font-medium mb-2">{registry?.label || instance.type}</div>
            <div className="text-sm text-center max-w-md">
                Backend viewport session API is not yet configured.
                <br />
                This slot will connect to a backend service for real-time {instance.type} functionality.
            </div>
            <div className="mt-4 px-3 py-1.5 rounded text-xs text-ide-muted">
                Coming Soon
            </div>
        </div>
    )
}

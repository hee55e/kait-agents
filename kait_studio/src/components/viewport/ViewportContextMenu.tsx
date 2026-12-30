import { useEffect } from 'react'
import { createPortal } from 'react-dom'
import { GitBranch, Globe, Sparkles } from 'lucide-react'

interface ViewportContextMenuProps {
    contextMenu: { x: number; y: number; data?: any } | null
    onClose: () => void
    onCreateInstance: (type: string) => void
    onAskBindingAI?: (data: any) => void
}

export function ViewportContextMenu({ contextMenu, onClose, onCreateInstance, onAskBindingAI }: ViewportContextMenuProps) {
    useEffect(() => {
        if (contextMenu) {
            const closeMenu = () => onClose()

            window.addEventListener('mousedown', closeMenu)
            return () => {
                window.removeEventListener('mousedown', closeMenu)
            }
        }
        return undefined
    }, [contextMenu, onClose])

    if (!contextMenu) return null

    const MenuItem = ({ label, icon: Icon, onClick }: any) => (
        <button
            className="w-full flex items-center gap-2 px-3 py-2 text-sm text-ide-text hover:bg-ide-hover transition-colors text-left"
            onClick={(e) => {
                e.stopPropagation()
                onClick()
                onClose()
            }}
        >
            <Icon size={14} className="text-ide-muted" />
            <span>{label}</span>
        </button>
    )

    return createPortal(
        <div
            className="fixed z-menu min-w-40 bg-ide-bg border border-ide-border rounded-md py-1 animate-in fade-in zoom-in-95 duration-100"
            style={{ top: contextMenu.y, left: contextMenu.x }}
            onMouseDown={(e) => e.stopPropagation()}
            onContextMenu={(e) => { e.preventDefault(); e.stopPropagation(); }}
        >
            <div className="px-3 py-1.5 text-2xs font-bold text-ide-muted uppercase tracking-wider opacity-75 select-none">
                New Viewport
            </div>
            <div className="h-px bg-ide-border my-1" />
            <MenuItem
                label="Graph"
                icon={GitBranch}
                onClick={() => onCreateInstance('graph')}
            />
            <MenuItem
                label="Browser"
                icon={Globe}
                onClick={() => onCreateInstance('browser')}
            />
            {contextMenu.data && onAskBindingAI && (
                <>
                    <div className="h-px bg-ide-border my-1" />
                    <MenuItem
                        label="Ask Binding AI"
                        icon={Sparkles}
                        onClick={() => onAskBindingAI(contextMenu.data)}
                    />
                </>
            )}
        </div>,
        document.body
    )
}

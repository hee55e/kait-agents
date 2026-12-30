import React from 'react'
import { createPortal } from 'react-dom'
import { useReactFlow } from '@xyflow/react'
import {
    Copy,
    ClipboardPaste,
    CopyPlus,
    Trash2,
    Bot,
    Wrench,
    TextCursor,
    MessageSquare,
    Save,
    Maximize2,
    Star,
} from 'lucide-react'
import { useTranslation } from '../../locales'

interface GraphContextMenuProps {
    contextMenu: { type: 'node' | 'canvas'; nodeId?: string; x: number; y: number } | null
    onClose: () => void
    /** Duplicate the node inside the current AI (shares the existing Processor). */
    onDuplicateNode: () => void
    /** Copy the node with its Processor settings so it can be pasted into any AI. */
    onCopyNode: () => void
    /** Paste the clipboard node at this canvas position. */
    onPasteNode: (position: { x: number; y: number }) => void
    clipboardLabel: string
    canPaste: boolean
    isPasting: boolean
    onSetEntryNode: () => void
    onDeleteNode: () => void
    isEntryNode: boolean
    onAddNode: (type: string, nodeType?: string, position?: { x: number; y: number }) => void
    onOpenChat: () => void
    onSave: () => void
    isSaving: boolean
}

const GraphContextMenu: React.FC<GraphContextMenuProps> = ({
    contextMenu,
    onClose,
    onDuplicateNode,
    onCopyNode,
    onPasteNode,
    clipboardLabel,
    canPaste,
    isPasting,
    onSetEntryNode,
    onDeleteNode,
    isEntryNode,
    onAddNode,
    onOpenChat,
    onSave,
    isSaving,
}) => {
    const { screenToFlowPosition, fitView } = useReactFlow()
    const { t } = useTranslation()

    if (!contextMenu) return null

    const menuPosition = screenToFlowPosition({ x: contextMenu.x, y: contextMenu.y })

    return createPortal(
        <div
            className="fixed z-menu min-w-[190px] py-1 bg-ide-panel border border-ide-border rounded-lg animate-fade-in"
            style={{ left: contextMenu.x, top: contextMenu.y }}
            onContextMenu={(e) => e.preventDefault()}
            onClick={(e) => e.stopPropagation()}
        >
            {contextMenu.type === 'node' ? (
                <>
                    <button
                        onClick={() => {
                            onCopyNode()
                            onClose()
                        }}
                        className="w-full flex items-center gap-3 px-3 py-2 text-sm text-ide-text hover:bg-ide-hover transition-colors"
                        title={t('graph.contextMenu.copyHint')}
                    >
                        <Copy size={14} className="text-ide-accent" />
                        <span className="flex-1 text-left">{t('graph.contextMenu.copy')}</span>
                    </button>
                    <button
                        onClick={() => {
                            onDuplicateNode()
                            onClose()
                        }}
                        className="w-full flex items-center gap-3 px-3 py-2 text-sm text-ide-text hover:bg-ide-hover transition-colors"
                    >
                        <CopyPlus size={14} className="text-ide-muted" />
                        <span className="flex-1 text-left">{t('graph.contextMenu.duplicate')}</span>
                    </button>
                    <button
                        onClick={() => {
                            onSetEntryNode()
                            onClose()
                        }}
                        disabled={isEntryNode}
                        className="w-full flex items-center gap-3 px-3 py-2 text-sm text-ide-text hover:bg-ide-hover transition-colors disabled:opacity-60 disabled:cursor-not-allowed"
                    >
                        <Star size={14} className="text-amber-400" />
                        <span>{isEntryNode ? t('graph.contextMenu.entryNode') : t('graph.contextMenu.setEntry')}</span>
                    </button>
                    <div className="h-px bg-ide-border mx-2 my-1" />
                    <button
                        onClick={() => {
                            onDeleteNode()
                            onClose()
                        }}
                        className="w-full flex items-center gap-3 px-3 py-2 text-sm text-red-400 hover:bg-red-500/10 transition-colors"
                    >
                        <Trash2 size={14} />
                        <span>{t('graph.contextMenu.delete')}</span>
                    </button>
                </>
            ) : (
                <>
                    <button
                        onClick={() => {
                            onPasteNode(menuPosition)
                            onClose()
                        }}
                        disabled={!canPaste || isPasting}
                        className="w-full flex items-center gap-3 px-3 py-2 text-sm text-ide-text hover:bg-ide-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                        title={canPaste ? clipboardLabel : t('graph.contextMenu.pasteEmpty')}
                    >
                        <ClipboardPaste size={14} className="text-ide-accent" />
                        <span className="flex-1 text-left">{t('graph.contextMenu.paste')}</span>
                        {canPaste && (
                            <span className="max-w-[110px] truncate text-xs text-ide-muted">{clipboardLabel}</span>
                        )}
                    </button>

                    <div className="h-px bg-ide-border mx-2 my-1" />

                    <div className="px-3 py-1.5 text-xs font-semibold text-ide-muted uppercase tracking-wider">
                        {t('graph.contextMenu.addNode')}
                    </div>
                    <button
                        onClick={() => {
                            onAddNode('llm', undefined, menuPosition)
                            onClose()
                        }}
                        className="w-full flex items-center gap-3 px-3 py-2 text-sm text-ide-text hover:bg-ide-hover transition-colors"
                    >
                        <Bot size={14} className="text-node-llm" />
                        <span>{t('graph.contextMenu.llmNode')}</span>
                    </button>
                    <button
                        onClick={() => {
                            onAddNode('tool', undefined, menuPosition)
                            onClose()
                        }}
                        className="w-full flex items-center gap-3 px-3 py-2 text-sm text-ide-text hover:bg-ide-hover transition-colors"
                    >
                        <Wrench size={14} className="text-node-tool" />
                        <span>{t('graph.contextMenu.toolNode')}</span>
                    </button>
                    <button
                        onClick={() => {
                            onAddNode('note', undefined, menuPosition)
                            onClose()
                        }}
                        className="w-full flex items-center gap-3 px-3 py-2 text-sm text-ide-text hover:bg-ide-hover transition-colors"
                    >
                        <TextCursor size={14} className="text-ide-muted" />
                        <span>{t('graph.contextMenu.memo')}</span>
                    </button>

                    <div className="h-px bg-ide-border mx-2 my-1" />

                    <button
                        onClick={() => { onOpenChat(); onClose() }}
                        className="w-full flex items-center gap-3 px-3 py-2 text-sm text-ide-text hover:bg-ide-hover transition-colors"
                    >
                        <MessageSquare size={14} className="text-ide-success" />
                        <span>{t('graph.contextMenu.openChat')}</span>
                    </button>
                    <button
                        onClick={() => { onSave(); onClose() }}
                        disabled={isSaving}
                        className="w-full flex items-center gap-3 px-3 py-2 text-sm text-ide-text hover:bg-ide-hover transition-colors disabled:opacity-50"
                    >
                        <Save size={14} className="text-ide-muted" />
                        <span>{t('graph.contextMenu.saveGraph')}</span>
                    </button>

                    <div className="h-px bg-ide-border mx-2 my-1" />

                    <button
                        onClick={() => { fitView({ duration: 500 }); onClose() }}
                        className="w-full flex items-center gap-3 px-3 py-2 text-sm text-ide-text hover:bg-ide-hover transition-colors"
                    >
                        <Maximize2 size={14} className="text-ide-muted" />
                        <span>{t('graph.contextMenu.fitView')}</span>
                    </button>
                </>
            )}
        </div>,
        document.body
    )
}

export default React.memo(GraphContextMenu)

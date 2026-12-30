import React, { useState, useCallback, useEffect, useMemo, useRef } from 'react'
import { ChevronRight, ChevronDown, PanelRightOpen, PanelRightClose, Plus, X } from 'lucide-react'
import { NODE_TYPE_MENU } from './constants'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import { shallow } from 'zustand/shallow'
import { getLogicNodeDisabledReason } from '../../features/feature-gates'
import Tooltip from '../ui/Tooltip'
import { resolveSemanticIconComponent, type IconOverrideMap } from '../../icons/semanticIcons'
import type { ProcessorBrowserSelection } from '../../stores/uiStore'
import type { TextureMode } from '../../theme/themeContract'

interface NodePalettePanelProps {
    onAddNode: (type: string, nodeType?: string) => void
    nodeMenuColors: Record<string, string>

    compact?: boolean
}

type PaletteLayoutMode = 'icons' | 'labels'

const NODE_PALETTE_LAYOUT_MODE_STORAGE_KEY = 'kait_graph_node_palette_layout_mode'

function getInitialPaletteLayoutMode(): PaletteLayoutMode {
    if (typeof window === 'undefined') return 'icons'
    try {
        const stored = localStorage.getItem(NODE_PALETTE_LAYOUT_MODE_STORAGE_KEY)
        return stored === 'labels' ? 'labels' : 'icons'
    } catch {
        return 'icons'
    }
}

const NodePalettePanel: React.FC<NodePalettePanelProps> = ({ onAddNode, nodeMenuColors, compact = false }) => {
    const [expanded, setExpanded] = useState(false)
    const [layoutMode, setLayoutMode] = useState<PaletteLayoutMode>(() => getInitialPaletteLayoutMode())
    const panelRef = useRef<HTMLDivElement>(null)

    const { openProcessorBrowser, addNode, texture, iconOverrides } = useGraphStoreContext(state => ({
        openProcessorBrowser: state.openProcessorBrowser,
        addNode: state.addNode,
        texture: state.texture as TextureMode,
        iconOverrides: state.iconOverrides as IconOverrideMap,
    }), shallow)

    const handleAddProcessor = useCallback(() => {
        openProcessorBrowser('select', (processors: ProcessorBrowserSelection[]) => {
            if (!processors || processors.length === 0) return

            // Add nodes with slight offset for visibility
            processors.forEach((p, i) => {
                if (!p.processor_id || !p.name) {
                    return
                }
                const position = {
                    x: 250 + (i * 30),
                    y: 150 + (i * 30)
                }

                addNode({
                    nodeType: 'processor', // Using 'processor' to match GraphEditor's drop logic
                    // processorNode expects processorId in data
                    processorId: p.processor_id,
                    label: p.name,
                    position,
                    data: { // Ensure data is populated correctly if addNode expects full object or partial
                        nodeType: 'processor',
                        label: p.name,
                        processorId: p.processor_id,
                        processorType: p.processor_type
                    }
                })
            })
        })
    }, [openProcessorBrowser, addNode])

    const isIconOnly = layoutMode === 'icons'

    useEffect(() => {
        if (typeof window === 'undefined') return
        try {
            localStorage.setItem(NODE_PALETTE_LAYOUT_MODE_STORAGE_KEY, layoutMode)
        } catch {
            // localStorage 접근 불가 환경은 무시
        }
    }, [layoutMode])

    useEffect(() => {
        if (!expanded) return

        const handleOutsidePointerDown = (event: PointerEvent) => {
            const target = event.target as Node | null
            if (!target) return
            if (panelRef.current && !panelRef.current.contains(target)) {
                setExpanded(false)
            }
        }
        const handleEscape = (event: KeyboardEvent) => {
            if (event.key === 'Escape') {
                setExpanded(false)
            }
        }

        window.addEventListener('pointerdown', handleOutsidePointerDown)
        window.addEventListener('keydown', handleEscape)
        return () => {
            window.removeEventListener('pointerdown', handleOutsidePointerDown)
            window.removeEventListener('keydown', handleEscape)
        }
    }, [expanded])

    const toggleLayoutMode = useCallback(() => {
        setLayoutMode((prev) => (prev === 'icons' ? 'labels' : 'icons'))
    }, [])

    const primaryActions = useMemo(() => ([
        {
            id: 'processor',
            label: 'Processor',
            title: 'Add Processor Node',
            icon: resolveSemanticIconComponent('graph.palette.processor', texture, iconOverrides),
            iconClassName: 'text-ide-accent',
            onClick: handleAddProcessor,
        },
        {
            id: 'llm',
            label: 'LLM',
            title: 'Add inline LLM Node',
            icon: resolveSemanticIconComponent('graph.palette.llm', texture, iconOverrides),
            iconClassName: 'text-node-llm',
            onClick: () => onAddNode('llm'),
        },
        {
            id: 'tool',
            label: 'Tool',
            title: 'Add inline Tool Node',
            icon: resolveSemanticIconComponent('graph.palette.tool', texture, iconOverrides),
            iconClassName: 'text-node-tool',
            onClick: () => onAddNode('tool'),
        },
    ]), [handleAddProcessor, iconOverrides, onAddNode, texture])

    const baseButtonClass = isIconOnly
        ? 'btn-ghost !w-10 !h-10 !p-0 !rounded-lg justify-center'
        : 'btn-ghost w-full !h-10 !px-2 !py-2 gap-2 justify-start'


    if (compact) {
        return (
            <div
                ref={panelRef}
                className={`graph-node-palette graph-node-palette--compact relative${expanded ? ' is-expanded' : ''}`}
            >
                <button
                    type="button"
                    onClick={() => setExpanded((prev) => !prev)}
                    className="graph-node-palette-trigger btn-secondary"
                    title={expanded ? 'Close node menu' : 'Add node'}
                    aria-label={expanded ? 'Close node menu' : 'Add node'}
                    aria-expanded={expanded}
                >
                    {expanded ? <X size={20} /> : <Plus size={20} />}
                </button>

                {expanded && (
                    <div className="graph-node-palette-sheet panel" role="dialog" aria-label="Add node">
                        <div className="graph-node-palette-sheet-header">
                            <div>
                                <div className="graph-node-palette-sheet-title">Add node</div>
                                <div className="graph-node-palette-sheet-copy">Choose a processor or inline step.</div>
                            </div>
                            <button
                                type="button"
                                onClick={() => setExpanded(false)}
                                className="graph-node-palette-sheet-close btn-secondary"
                                aria-label="Close node menu"
                                title="Close node menu"
                            >
                                <X size={18} />
                                <span>Close</span>
                            </button>
                        </div>

                        <div className="graph-node-palette-primary-grid">
                            {primaryActions.map((action) => {
                                const Icon = action.icon
                                return (
                                    <button
                                        key={action.id}
                                        type="button"
                                        onClick={() => {
                                            setExpanded(false)
                                            action.onClick()
                                        }}
                                        className="graph-node-palette-primary-action"
                                        title={action.title}
                                    >
                                        <span className="graph-node-palette-primary-icon">
                                            <Icon size={18} className={action.iconClassName} />
                                        </span>
                                        <span>{action.label}</span>
                                    </button>
                                )
                            })}
                        </div>

                        <div className="graph-node-palette-more-label">More nodes</div>
                        <div className="graph-node-palette-more-grid">
                            {NODE_TYPE_MENU.flatMap((category) => category.items).map((item) => {
                                const Icon = item.icon
                                const swatchColor = nodeMenuColors[item.type] || item.colorVar || 'var(--accent-primary)'
                                const disabledReason = getLogicNodeDisabledReason(item.nodeType)
                                const isEnabled = !disabledReason
                                return (
                                    <button
                                        key={item.type}
                                        type="button"
                                        onClick={() => {
                                            if (!isEnabled) return
                                            onAddNode(item.type, item.nodeType)
                                            setExpanded(false)
                                        }}
                                        aria-disabled={!isEnabled}
                                        title={isEnabled ? item.description : disabledReason}
                                        className="graph-node-palette-more-action"
                                    >
                                        <span
                                            className="graph-node-palette-more-icon"
                                            style={{
                                                color: swatchColor,
                                                background: `color-mix(in srgb, ${swatchColor} 16%, transparent)`,
                                            }}
                                        >
                                            <Icon size={15} />
                                        </span>
                                        <span className="truncate">{item.label}</span>
                                    </button>
                                )
                            })}
                        </div>
                    </div>
                )}
            </div>
        )
    }

    return (
        <div
            ref={panelRef}
            className={`panel !rounded-xl p-1.5 relative ${isIconOnly ? 'w-[54px]' : 'w-[164px]'}`}
        >
            <div className="flex flex-col gap-1">
                {primaryActions.map((action) => {
                    const Icon = action.icon
                    const buttonElement = (
                        <button
                            key={action.id}
                            onClick={action.onClick}
                            className={baseButtonClass}
                            title={action.title}
                            aria-label={action.title}
                        >
                            <Icon size={16} className={action.iconClassName} />
                            {!isIconOnly && <span className="text-xs truncate">{action.label}</span>}
                        </button>
                    )

                    if (!isIconOnly) {
                        return buttonElement
                    }

                    return (
                        <Tooltip key={action.id} content={action.label} placement="right" offset={10}>
                            {buttonElement}
                        </Tooltip>
                    )
                })}

                <div className="mx-1 my-0.5 h-px" />

                <Tooltip
                    content={expanded ? 'Close node menu' : 'More nodes'}
                    placement="right"
                    offset={10}
                >
                    <button
                        onClick={() => setExpanded((prev) => !prev)}
                        className={baseButtonClass}
                        title={expanded ? 'Close node menu' : 'More nodes'}
                        aria-label={expanded ? 'Close node menu' : 'More nodes'}
                    >
                        {expanded ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
                        {!isIconOnly && <span className="text-xs truncate">More</span>}
                    </button>
                </Tooltip>

                <Tooltip
                    content={isIconOnly ? 'Show labels' : 'Icon only'}
                    placement="right"
                    offset={10}
                >
                    <button
                        onClick={toggleLayoutMode}
                        className={baseButtonClass}
                        title={isIconOnly ? 'Switch to label mode' : 'Switch to icon-only mode'}
                        aria-label={isIconOnly ? 'Switch to label mode' : 'Switch to icon-only mode'}
                    >
                        {isIconOnly ? <PanelRightOpen size={16} /> : <PanelRightClose size={16} />}
                        {!isIconOnly && <span className="text-xs truncate">Layout</span>}
                    </button>
                </Tooltip>
            </div>

            {expanded && (
                <div className="absolute top-0 left-full ml-2 panel !rounded-xl p-2 min-w-[240px] z-50 animate-fade-in shadow-none">
                    {NODE_TYPE_MENU.map((category) => (
                        <div key={category.category} className="mb-2 last:mb-0">
                            <div className="text-xs text-ide-muted px-2 py-1 font-medium">{category.category}</div>
                            <div className="space-y-0.5">
                                {category.items.map((item) => {
                                    const Icon = item.icon
                                    const swatchColor = nodeMenuColors[item.type] || item.colorVar || 'var(--accent-primary)'
                                    const disabledReason = getLogicNodeDisabledReason(item.nodeType)
                                    const isEnabled = !disabledReason
                                    return (
                                        <button
                                            key={item.type}
                                            onClick={() => {
                                                if (!isEnabled) return
                                                onAddNode(item.type, item.nodeType)
                                                setExpanded(false)
                                            }}
                                            aria-disabled={!isEnabled}
                                            title={isEnabled ? item.description : disabledReason}
                                            className={`w-full flex items-center gap-3 px-2 py-2 rounded-lg transition-colors text-left ${isEnabled ? 'hover:bg-ide-hover' : 'opacity-55 cursor-not-allowed'}`}
                                        >
                                            <div
                                                className="w-6 h-6 rounded-md flex items-center justify-center"
                                                style={{ background: `color-mix(in srgb, ${swatchColor} 20%, transparent)` }}
                                            >
                                                <Icon size={14} style={{ color: swatchColor }} />
                                            </div>
                                            <div className="flex-1 min-w-0">
                                                <div className="text-sm text-ide-text font-medium">{item.label}</div>
                                                <div className="text-xs text-ide-muted truncate">{item.description}</div>
                                            </div>
                                        </button>
                                    )
                                })}
                            </div>
                        </div>
                    ))}
                </div>
            )}
        </div>
    )
}

export default React.memo(NodePalettePanel)

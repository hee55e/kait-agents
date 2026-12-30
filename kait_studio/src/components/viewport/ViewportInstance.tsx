import React, { useMemo, memo, type CSSProperties, lazy, Suspense } from 'react'
import { Loader2 } from 'lucide-react'
import type { ViewportInstance } from '../../types/viewport'
import { SlotError } from './ViewportPlaceholder'
import GraphStoreProvider from '../graph/state/GraphStoreProvider'
import type { ViewportType } from '../../stores/viewportStore'
import type { RENDERER_ONLY_COMPATIBILITY_VIEWPORT_TYPES } from '../../types/viewportSlotConvergence'

import {
    DEFAULT_VIEWPORT_PRESENTATION,
    type ViewportPresentation,
} from './viewportPresentation'


// Lazy load Slot Renderers
const GraphWorkbench = lazy(() => import('../graph/GraphWorkbench'))
const AppRenderer = lazy(() => import('./slots/AppRenderer'))
const BrowserRenderer = lazy(() => import('./slots/browser'))
const FileRenderer = lazy(() => import('./slots/FileRenderer'))
const TerminalRenderer = lazy(() => import('./slots/TerminalRenderer'))
const TerminalManagerRenderer = lazy(() => import('./slots/TerminalManagerRenderer'))
const PreviewRenderer = lazy(() => import('./slots/PreviewRenderer'))
const ArtifactRenderer = lazy(() => import('./slots/ArtifactRenderer'))
const ProjectRenderer = lazy(() => import('./slots/ProjectRenderer'))
const CorpusRenderer = lazy(() => import('./slots/CorpusRenderer'))

const NativeBoardRenderer = lazy(() => import('./slots/board'))
const GitDiffReviewRenderer = lazy(() => import('./slots/git_diff_review'))
const ChatSessionRenderer = lazy(() => import('./slots/ChatSessionRenderer'))
const ChatSessionDebugRenderer = lazy(() => import('./slots/ChatSessionDebugRenderer'))

interface ViewportInstanceProps {

    instance: ViewportInstance
    isActive: boolean
    canvasNodeId?: string
    canvasBindMode?: 'global' | 'pinned'
    canvasTargetAiId?: string
    canvasTargetAiName?: string

    presentation?: ViewportPresentation
}

type RendererOnlyCompatibilityViewportType = (typeof RENDERER_ONLY_COMPATIBILITY_VIEWPORT_TYPES)[number]
type ViewportRendererType = ViewportType | RendererOnlyCompatibilityViewportType

/** Component mapping */
const SLOT_COMPONENTS = {
    graph: GraphWorkbench,
    browser: BrowserRenderer,
    file: FileRenderer,
    terminal: TerminalRenderer,
    terminal_manager: TerminalManagerRenderer,
    preview: PreviewRenderer,
    artifact: ArtifactRenderer,

    project: ProjectRenderer,
    app: AppRenderer,
    corpus: CorpusRenderer,

    board: NativeBoardRenderer,
    git_diff_review: GitDiffReviewRenderer,
    chat_session: ChatSessionRenderer,
    chat_session_debug: ChatSessionDebugRenderer,
} satisfies Record<ViewportRendererType, React.LazyExoticComponent<any>>


function isViewportRendererType(value: string): value is ViewportRendererType {
    return Object.prototype.hasOwnProperty.call(SLOT_COMPONENTS, value)
}

function resolveViewportInstanceVisibilityStyle(type: string, isActive: boolean): CSSProperties {
    if (isActive) {
        return {
            display: 'flex',
            visibility: 'visible',
            zIndex: 1,
        }
    }

    if (type === 'browser') {
        return {
            display: 'flex',
            visibility: 'visible',
            pointerEvents: 'none',
            zIndex: 0,
        }
    }

    return { display: 'none' }
}


function ViewportInstanceComponent({
    instance,
    isActive,
    canvasNodeId,
    canvasBindMode = 'global',
    canvasTargetAiId,
    canvasTargetAiName,

    presentation = DEFAULT_VIEWPORT_PRESENTATION,
}: ViewportInstanceProps) {
    const SlotComponent = isViewportRendererType(instance.type)
        ? SLOT_COMPONENTS[instance.type]
        : null

    // Keep browser webviews presentation-attached below the active viewport while
    // inactive. Electron can stop producing guest frames for visibility:hidden or
    // display:none surfaces, which would make AI perception depend on which tab the
    // human is watching. Other viewport types remain fully hidden.
    const hideStyle = useMemo(
        () => resolveViewportInstanceVisibilityStyle(instance.type, isActive),
        [instance.type, isActive],
    )

    if (!SlotComponent) {
        return <SlotError type={instance.type} />
    }


    // Cast to any to avoid TS errors with dynamic props
    const Component = SlotComponent as any

    const isCanvasScopedGraph = instance.type === 'graph' && Boolean(canvasNodeId)
    const storeKey = `graph:${instance.id || 'default'}`

    const content = (
        <Component
            instance={instance}
            isActive={isActive}
            canvasNodeId={canvasNodeId}
            canvasBindMode={canvasBindMode}
            canvasTargetAiId={canvasTargetAiId}
            canvasTargetAiName={canvasTargetAiName}

            presentation={presentation}
        />
    )

    const dropOwner = instance.type === 'browser' ? 'browser' : undefined

    return (
        <div
            className="viewport-slot-surface absolute flex flex-col"
            style={hideStyle}
            aria-hidden={!isActive}
            data-viewport-id={instance.id}
            data-viewport-type={instance.type}
            data-viewport-drop-owner={dropOwner}

            data-viewport-presentation={presentation.immersive ? 'immersive' : 'standard'}
        >
            <Suspense fallback={
                <div className="flex w-full h-full items-center justify-center text-ide-muted">
                    <Loader2 className="animate-spin" size={24} />
                </div>
            }>
                {isCanvasScopedGraph ? (
                    <GraphStoreProvider storeKey={storeKey}>
                        {content}
                    </GraphStoreProvider>
                ) : (
                    content
                )}
            </Suspense>
        </div>
    )
}

export default memo(ViewportInstanceComponent)

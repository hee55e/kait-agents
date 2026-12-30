import { memo, useMemo } from 'react'
import { shallow } from 'zustand/shallow'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import Tooltip from '../ui/Tooltip'
import { resolveSemanticIconComponent, type IconOverrideMap } from '../../icons/semanticIcons'
import type { TextureMode } from '../../theme/themeContract'

function VisualizationSwitcher() {
    const {
        graphVisualizationMode,
        setGraphVisualizationMode,
        texture,
        iconOverrides,
    } = useGraphStoreContext((state) => ({
        graphVisualizationMode: state.graphVisualizationMode,
        setGraphVisualizationMode: state.setGraphVisualizationMode,
        texture: (state as any).texture as TextureMode,
        iconOverrides: (state as any).iconOverrides as IconOverrideMap,
    }), shallow)

    const currentMode = graphVisualizationMode === 'signalflow' || graphVisualizationMode === 'cascade'
        ? graphVisualizationMode
        : 'workflow'
    // 순환: workflow → signalflow → cascade → workflow
    const nextMode = currentMode === 'workflow'
        ? 'signalflow'
        : currentMode === 'signalflow'
            ? 'cascade'
            : 'workflow'

    const { iconSemanticId, label, nextLabel } = useMemo(() => {
        if (currentMode === 'workflow') {
            return {
                iconSemanticId: 'graph.toolbar.view_mode.workflow' as const,
                label: 'Workflow View',
                nextLabel: 'Signal Flow View',
            }
        }

        if (currentMode === 'signalflow') {
            return {
                iconSemanticId: 'graph.toolbar.view_mode.signalflow' as const,
                label: 'Signal Flow View',
                nextLabel: 'Cascade View',
            }
        }

        return {
            iconSemanticId: 'graph.toolbar.view_mode.cascade' as const,
            label: 'Cascade View',
            nextLabel: 'Workflow View',
        }
    }, [currentMode])

    const Icon = useMemo(
        () => resolveSemanticIconComponent(iconSemanticId, texture, iconOverrides),
        [iconSemanticId, iconOverrides, texture]
    )

    return (
        <Tooltip content={`Switch View · ${label} -> ${nextLabel}`} placement="bottom" offset={10}>
            <button
                type="button"
                onClick={() => setGraphVisualizationMode(nextMode)}
                className={`${currentMode !== 'workflow' ? 'btn-icon-active' : 'btn-icon'} graph-toolbar-icon-action`}
                title={`Switch View · ${label}`}
                aria-label={`Switch View · ${label}`}
            >
                <Icon size={18} />
            </button>
        </Tooltip>
    )
}

export default memo(VisualizationSwitcher)

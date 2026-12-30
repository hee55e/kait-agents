/**
 * Timeline Visualization Module
 */

import type { VisualizationModule } from '../types'

import TimelineCanvas from './TimelineCanvas'
import { nodeTypes, edgeTypes, transformNode, transformEdge } from './config'

// =============================================================================
// Module Definition
// =============================================================================

export const timelineModule: VisualizationModule = {
    meta: {
        id: 'timeline',
        displayName: 'Timeline View',
        description: 'Execution sequence and timing analysis',
        icon: 'activity',
        supportsEditing: false,
        minNodes: 1,
        supportedNodeTypes: [],
        supportedEdgeTypes: [],
    },
    Canvas: TimelineCanvas,
    nodeTypes,
    edgeTypes,
    transformNode,
    transformEdge,
}

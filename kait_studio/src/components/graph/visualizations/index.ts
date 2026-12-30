/**
 * Graph Visualizations Index
 *
 * 실제 소비자가 사용하는 public registry surface만 유지한다.
 */

import type { VisualizationMode, VisualizationModule } from './types'

// =============================================================================
// Visualization Modules
// =============================================================================

// Workflow (기본 - 별도 모듈 없이 GraphEditor가 직접 렌더링)
// 향후 분리 시 여기에 등록

import { signalFlowModule } from './signalflow/module'
import { timelineModule } from './timeline/module'
// cascade: 모듈 정의만 정적(경량), Canvas 본체는 module 내부에서 React.lazy 로드
import { cascadeModule } from './cascade/module'

const visualizationRegistry = new Map<VisualizationMode, VisualizationModule>()

function registerVisualization(module: VisualizationModule): void {
  visualizationRegistry.set(module.meta.id, module)
}

export function getVisualization(mode: VisualizationMode): VisualizationModule | undefined {
  return visualizationRegistry.get(mode)
}

// 시각화 모듈 등록
registerVisualization(signalFlowModule)
registerVisualization(timelineModule)
registerVisualization(cascadeModule)

// 향후 Add 시각화 등록:
// import { mindmapModule } from './mindmap/module'
// registerVisualization(mindmapModule)

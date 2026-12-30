import React, { useCallback, useEffect, useMemo, useRef, useState, memo } from 'react';
import GraphCanvas from './GraphCanvas';
import { SourceCodeView } from '../../features/vfs/components/SourceCodeView';
import useGraphStoreContext, { useGraphStoreApi } from '@/components/graph/state/useGraphStoreContext';
import { Square3Stack3DIcon, CodeBracketIcon } from '@heroicons/react/24/outline';
import { shallow } from 'zustand/shallow';
import { primeGraphPipelineSignature, useGraphPipelineSync } from './hooks/useGraphPipelineSync';
import type { ViewportInstance } from '../../types/viewport';
import { useViewportLocalBinding } from '../viewport/ViewportLocalProvider';
import { buildCanvasViewportScopeKey } from '../viewport/canvasBinding';

interface GraphWorkbenchProps {
  instance?: ViewportInstance;
  isActive?: boolean;
  canvasNodeId?: string;
  canvasBindMode?: 'global' | 'pinned';
  canvasTargetAiId?: string;
  canvasTargetAiName?: string;
}

function asOptionalString(value: unknown): string | null {
  return typeof value === 'string' && value.trim().length > 0 ? value : null;
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

function serializePipelineForComparison(pipeline: unknown): string {
  try {
    return JSON.stringify(pipeline ?? null);
  } catch {
    return '';
  }
}

type GraphAI = {
  ai_instance_id?: string;
  name?: string;
  cognitive_pipeline?: unknown;
  [key: string]: unknown;
}

const CANVAS_GRAPH_PERSIST_DEBOUNCE_MS = 900;
const CANVAS_GRAPH_PERSIST_IDLE_TIMEOUT_MS = 500;

const GraphWorkbench: React.FC<GraphWorkbenchProps> = ({
  instance,
  isActive,
  canvasNodeId,
  canvasBindMode,
  canvasTargetAiId,
  canvasTargetAiName,
}) => {
  const [viewMode, setViewMode] = useState<'design' | 'code'>('design');
  const [isSwitchingToCode, setIsSwitchingToCode] = useState(false);
  const nonCanvasGraphLoadSignatureRef = useRef<string | null>(null);
  const scopedHydratedSignatureRef = useRef<string | null>(null);
  const scopedPersistSignatureRef = useRef<string | null>(null);
  const localBinding = useViewportLocalBinding();
  const effectiveCanvasBindMode = canvasBindMode ?? localBinding.bindMode;
  const effectiveCanvasTargetAiId = canvasTargetAiId || localBinding.aiId;
  const effectiveCanvasTargetAiName = canvasTargetAiName || localBinding.aiName;
  const effectiveCanvasNodeId = canvasNodeId || localBinding.canvasNodeId;
  const isCanvasScoped = Boolean(effectiveCanvasNodeId || localBinding.isCanvasScoped);
  const canvasScopeKey = useMemo(() => {
    if (!isCanvasScoped) return '';
    const fromState = normalizeText((instance?.state as any)?.canvas_scope_key);
    if (fromState) return fromState;
    return buildCanvasViewportScopeKey({
      canvasNodeId: effectiveCanvasNodeId,
      canvasBindMode: effectiveCanvasBindMode,
      canvasTargetAiId: effectiveCanvasTargetAiId,
    });
  }, [
    effectiveCanvasBindMode,
    effectiveCanvasNodeId,
    effectiveCanvasTargetAiId,
    instance?.state,
    isCanvasScoped,
  ]);

  const aiInstances = useGraphStoreContext((state) => (state as any).aiInstances as GraphAI[], shallow);
  const graphStoreApi = useGraphStoreApi();
  const currentAI = useGraphStoreContext(
    useCallback((state: any) => {
      if (effectiveCanvasBindMode === 'pinned') return null;
      return state.currentAI as GraphAI | null;
    }, [effectiveCanvasBindMode]),
    shallow
  );
  const loadGraph = useGraphStoreContext((state) => (state as any).loadGraph as ((pipeline: unknown) => void));
  const updateViewportState = useGraphStoreContext((state) => state.updateViewportState);
  const pinnedAI = useMemo<GraphAI | null>(() => {
    if (effectiveCanvasBindMode !== 'pinned') return null;
    const targetId = normalizeText(effectiveCanvasTargetAiId);
    if (targetId) {
      const byId = aiInstances.find((ai) => normalizeText(ai.ai_instance_id) === targetId);
      if (byId) return byId;
    }
    const targetName = normalizeText(effectiveCanvasTargetAiName).toLowerCase();
    if (targetName) {
      const byName = aiInstances.find((ai) => normalizeText(ai.name).toLowerCase() === targetName);
      if (byName) return byName;
    }
    return null;
  }, [aiInstances, effectiveCanvasBindMode, effectiveCanvasTargetAiId, effectiveCanvasTargetAiName]);

  const pinnedFallbackAI = useMemo<GraphAI | null>(() => {
    if (effectiveCanvasBindMode !== 'pinned') return null;
    const targetId = normalizeText(effectiveCanvasTargetAiId);
    const targetName = normalizeText(effectiveCanvasTargetAiName);
    if (!targetId && !targetName) return null;
    return {
      ai_instance_id: targetId || undefined,
      name: targetName || undefined,
      cognitive_pipeline: null,
    };
  }, [effectiveCanvasBindMode, effectiveCanvasTargetAiId, effectiveCanvasTargetAiName]);

  const activeAI = effectiveCanvasBindMode === 'pinned'
    ? (pinnedAI || pinnedFallbackAI)
    : currentAI;
  const { saveGraphPipeline } = useGraphPipelineSync({
    currentAIOverride: activeAI || null,
    syncCurrentAIStore: !isCanvasScoped,
  });

  const aiId = activeAI?.ai_instance_id;
  const aiName = asOptionalString(activeAI?.name);
  const hasActiveAI = Boolean(aiId);
  const graphTitle = useMemo(() => {
    if (aiName) return aiName;
    if (instance?.id === 'main_graph') return 'Main Graph';
    const stateGraphTitle = asOptionalString((instance?.state as Record<string, unknown> | undefined)?.graph_title);
    if (stateGraphTitle) return stateGraphTitle;
    return instance?.title || 'Graph';
  }, [aiName, instance?.id, instance?.state, instance?.title]);

  useEffect(() => {
    primeGraphPipelineSignature(aiId, activeAI?.cognitive_pipeline);
  }, [aiId, activeAI?.cognitive_pipeline]);

  useEffect(() => {
    if (isCanvasScoped) return;
    const resolvedAiId = normalizeText(activeAI?.ai_instance_id);
    if (!resolvedAiId) {
      if (nonCanvasGraphLoadSignatureRef.current !== '__empty__') {
        loadGraph(null);
        nonCanvasGraphLoadSignatureRef.current = '__empty__';
      }
      return;
    }
    const pipelineSignature = serializePipelineForComparison(activeAI?.cognitive_pipeline ?? null);
    const nextSignature = `${effectiveCanvasBindMode}:${resolvedAiId}:${pipelineSignature}`;
    if (nonCanvasGraphLoadSignatureRef.current === nextSignature) return;
    loadGraph(activeAI?.cognitive_pipeline ?? null);
    nonCanvasGraphLoadSignatureRef.current = nextSignature;
  }, [activeAI?.ai_instance_id, activeAI?.cognitive_pipeline, effectiveCanvasBindMode, isCanvasScoped, loadGraph]);

  const scopedSnapshot = useMemo(
    () => ((instance?.state as Record<string, unknown> | undefined)?.canvas_graph_pipeline ?? null),
    [instance?.state]
  );
  const scopedSnapshotSignature = useMemo(
    () => serializePipelineForComparison(scopedSnapshot),
    [scopedSnapshot]
  );

  useEffect(() => {
    scopedHydratedSignatureRef.current = null;
    scopedPersistSignatureRef.current = null;
  }, [canvasScopeKey, instance?.id, isCanvasScoped]);

  useEffect(() => {
    if (!isCanvasScoped || !instance?.id || !isActive) return;
    const hydrationSignature = `${instance.id}:${canvasScopeKey}:${scopedSnapshotSignature}:${normalizeText(aiId)}`;
    if (scopedHydratedSignatureRef.current === hydrationSignature) return;

    const shouldHydrateFromSnapshot = (
      Boolean(scopedSnapshot && typeof scopedSnapshot === 'object')
      && scopedSnapshotSignature !== ''
      && scopedSnapshotSignature !== scopedPersistSignatureRef.current
    );

    if (shouldHydrateFromSnapshot) {
      loadGraph(scopedSnapshot);
      scopedPersistSignatureRef.current = scopedSnapshotSignature;
    } else if (effectiveCanvasBindMode === 'pinned') {
      loadGraph(activeAI?.cognitive_pipeline ?? null);
      scopedPersistSignatureRef.current = serializePipelineForComparison(activeAI?.cognitive_pipeline ?? null);
    }
    scopedHydratedSignatureRef.current = hydrationSignature;
  }, [
    activeAI?.cognitive_pipeline,
    aiId,
    canvasScopeKey,
    effectiveCanvasBindMode,
    instance?.id,
    isActive,
    isCanvasScoped,
    loadGraph,
    scopedSnapshot,
    scopedSnapshotSignature,
  ]);

  useEffect(() => {
    if (!isCanvasScoped || !instance?.id || !isActive || viewMode !== 'design') return;
    let timer: number | null = null;
    let idle: number | null = null;
    let dirty = false;
    const instanceId = instance.id;
    const requestIdle = (typeof window !== 'undefined'
      ? (window as unknown as {
          requestIdleCallback?: (callback: () => void, options?: { timeout?: number }) => number
        }).requestIdleCallback
      : undefined);
    const cancelIdle = (typeof window !== 'undefined'
      ? (window as unknown as {
          cancelIdleCallback?: (handle: number) => void
        }).cancelIdleCallback
      : undefined);

    const persistSnapshot = () => {
      if (!dirty) return;
      dirty = false;
      const state = graphStoreApi.getState() as any;
      const nextPipeline = (state.exportGraph as (() => unknown))();
      const nextSignature = serializePipelineForComparison(nextPipeline);
      if (!nextSignature || scopedPersistSignatureRef.current === nextSignature) return;
      scopedPersistSignatureRef.current = nextSignature;
      updateViewportState(instanceId, {
        canvas_scope_key: canvasScopeKey || null,
        canvas_graph_pipeline: nextPipeline,
      });
    };

    const schedulePersist = () => {
      dirty = true;
      if (timer !== null) return;
      timer = window.setTimeout(() => {
        timer = null;
        if (idle !== null && cancelIdle) {
          cancelIdle(idle);
          idle = null;
        }
        if (requestIdle) {
          idle = requestIdle(() => {
            idle = null;
            persistSnapshot();
          }, { timeout: CANVAS_GRAPH_PERSIST_IDLE_TIMEOUT_MS });
          return;
        }
        persistSnapshot();
        if (dirty) {
          schedulePersist();
        }
      }, CANVAS_GRAPH_PERSIST_DEBOUNCE_MS);
    };

    const unsubscribe = graphStoreApi.subscribe((state, previousState) => {
      const next = state as any;
      const prev = previousState as any;
      if (next.nodes === prev.nodes && next.edges === prev.edges && next.triggers === prev.triggers) {
        return;
      }
      schedulePersist();
    });

    return () => {
      unsubscribe();
      if (timer !== null) {
        window.clearTimeout(timer);
      }
      if (idle !== null && cancelIdle) {
        cancelIdle(idle);
      }
      persistSnapshot();
    };
  }, [
    canvasScopeKey,
    graphStoreApi,
    instance?.id,
    isActive,
    isCanvasScoped,
    updateViewportState,
    viewMode,
  ]);

  useEffect(() => {
    if (isCanvasScoped) return;
    if (!instance?.id) return;

    const nextAiId = aiId || null;
    const currentState = instance.state || {};
    const currentGraphTitle = asOptionalString(currentState.graph_title) || 'Graph';
    const currentAiName = asOptionalString(currentState.ai_name);
    const currentAiId = asOptionalString(currentState.ai_id);
    const currentGraphMode = asOptionalString(currentState.graph_mode) || 'design';

    if (
      currentGraphTitle === graphTitle &&
      currentAiName === aiName &&
      currentAiId === nextAiId &&
      currentGraphMode === viewMode
    ) {
      return;
    }

    updateViewportState(instance.id, {
      graph_title: graphTitle,
      graph_mode: viewMode,
      ai_name: aiName,
      ai_id: nextAiId,
    });
  }, [aiId, aiName, graphTitle, instance?.id, instance?.state, isCanvasScoped, updateViewportState, viewMode]);

  const handleSwitchToDesign = useCallback(() => {
    setViewMode('design');
  }, []);

  const handleSwitchToCode = useCallback(async () => {
    if (viewMode === 'code') return;

    if (!aiId) {
      setViewMode('code');
      return;
    }

    setIsSwitchingToCode(true);
    try {
      await saveGraphPipeline({ reason: 'design_to_code' });
      setViewMode('code');
    } catch (error) {
      console.error('Failed to synchronize graph before switching to code view:', error);
      const err = error as { response?: { data?: { detail?: string } }; message?: string }
      const detail = err?.response?.data?.detail
      const fallback = err?.message || 'Code view sync failed. Please retry after saving the graph.'
      const message = typeof detail === 'string' && detail.trim().length > 0 ? detail : fallback
      if (message.includes('pipeline has no nodes')) {
        console.warn('[GraphWorkbench] skipping graph sync because local graph is empty')
        setViewMode('code')
      } else {
        alert(message)
      }
    } finally {
      setIsSwitchingToCode(false);
    }
  }, [aiId, saveGraphPipeline, viewMode]);

  // If not active, keep mounted but hidden (preserves ReactFlow state)
  const containerStyle = isActive ? { display: 'flex' } : { display: 'none' };
  const rootClassName = [
    'graph-workbench flex flex-col w-full h-full bg-ide-bg relative',
    isCanvasScoped ? 'graph-workbench--canvas-scoped' : '',
  ].filter(Boolean).join(' ');

  return (
    <div className={rootClassName} style={containerStyle}>
      {/* 1. Workbench Toolbar (Floating) */}
      {hasActiveAI && (
        <div className="graph-workbench-view-switcher absolute bottom-8 left-1/2 transform -translate-x-1/2 z-50 flex backdrop-blur border border-ide-border rounded-lg p-1 shadow-none" aria-label="Graph view mode switcher">
          <button
            onClick={handleSwitchToDesign}
            disabled={isSwitchingToCode}
            className={`graph-workbench-mode-button flex items-center px-3 py-1.5 rounded-md text-sm font-medium transition-colors ${
              viewMode === 'design'
                ? 'is-active bg-ide-accent text-white shadow-none'
                : 'text-ide-muted hover:text-ide-text hover:bg-ide-hover'
            }`}
          >
            <Square3Stack3DIcon className="graph-workbench-mode-icon w-4 h-4 mr-2" />
            <span className="graph-workbench-mode-label">Design</span>
          </button>
          <button
            onClick={() => {
              void handleSwitchToCode();
            }}
            disabled={isSwitchingToCode}
            className={`graph-workbench-mode-button flex items-center px-3 py-1.5 rounded-md text-sm font-medium transition-colors ml-1 ${
              viewMode === 'code'
                ? 'is-active bg-ide-accent text-white shadow-none'
                : 'text-ide-muted hover:text-ide-text hover:bg-ide-hover'
            }`}
          >
            <CodeBracketIcon className="graph-workbench-mode-icon w-4 h-4 mr-2" />
            <span className="graph-workbench-mode-label">{isSwitchingToCode ? 'Syncing...' : 'Code'}</span>
          </button>
        </div>
      )}

      {/* 2. Content Area */}
      <div className="flex-1 relative w-full h-full overflow-hidden">
        {/* Graph View (Always mounted) */}
        <div
          className="absolute inset-0 w-full h-full bg-ide-bg"
          style={{
            visibility: viewMode === 'design' ? 'visible' : 'hidden',
            zIndex: viewMode === 'design' ? 10 : 0,
          }}
        >
          <GraphCanvas isActive={viewMode === 'design'} aiOverride={activeAI || null} />
        </div>

        {/* Code View (Rendered only when AI ID is present) */}
        {aiId ? (
          <div
            className="absolute inset-0 w-full h-full bg-ide-bg z-20"
            style={{
              display: viewMode === 'code' ? 'block' : 'none',
            }}
          >
            <SourceCodeView aiId={aiId} active={isActive !== false && viewMode === 'code'} />
          </div>
        ) : (
          viewMode === 'code' && (
            <div className="absolute inset-0 flex items-center justify-center text-ide-muted z-20 bg-ide-bg">
              No active AI instance selected
            </div>
          )
        )}
      </div>
    </div>
  );
};

export default memo(GraphWorkbench);

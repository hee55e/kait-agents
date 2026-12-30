import React, { useCallback, useEffect, useRef, useState } from 'react';
import Resizer from '@/components/shell/Resizer';
import { useShallow } from 'zustand/react/shallow';
import { SyncTarget, useSyncFocus, useSyncSubscription } from '@/hooks/useSyncFocus';
import { FileExplorer } from './FileExplorer';
import { FileEditor } from './FileEditor';
import { useVFSStore } from '../store/useVFSStore';

interface SourceCodeViewProps {
    aiId: string;
    active?: boolean;
}

export const SourceCodeView: React.FC<SourceCodeViewProps> = ({ aiId, active = true }) => {
    const [explorerWidth, setExplorerWidth] = useState(240);
    const syncTickRef = useRef<number | null>(null);

    const {
        setActiveAi,
        fetchDirectory,
        refreshActiveView,
        invalidateSync,
        syncTick,
    } = useVFSStore(
        useShallow((state) => ({
            setActiveAi: state.setActiveAi,
            fetchDirectory: state.fetchDirectory,
            refreshActiveView: state.refreshActiveView,
            invalidateSync: state.invalidateSync,
            syncTick: state.syncTick,
        }))
    );

    useSyncFocus(SyncTarget.FILE_TREE, { auto: active, trackState: false });

    useEffect(() => {
        setActiveAi(aiId);
        syncTickRef.current = null;
        void fetchDirectory(aiId, '/');
    }, [aiId, setActiveAi, fetchDirectory]);

    const scheduleRefresh = useCallback(
        (reason: string) => {
            invalidateSync(aiId, reason);
        },
        [aiId, invalidateSync]
    );

    useSyncSubscription(
        SyncTarget.FILE_TREE,
        (event) => {
            const payload = (event.data || {}) as Record<string, unknown>;
            const eventAiId = typeof payload.ai_instance_id === 'string' ? payload.ai_instance_id : null;
            if (eventAiId && eventAiId !== aiId) return;

            const eventType = typeof event.eventType === 'string' ? event.eventType : '';
            const isFileEvent = eventType.startsWith('file_') || eventType.startsWith('directory_');
            if (isFileEvent || event.action === 'refresh' || event.action === 'invalidate') {
                scheduleRefresh('file_tree_event');
            }
        },
        [aiId, scheduleRefresh]
    );

    useSyncSubscription(
        SyncTarget.GRAPH,
        (event) => {
            const payload = (event.data || {}) as Record<string, unknown>;
            const eventAiId = typeof payload.ai_instance_id === 'string' ? payload.ai_instance_id : null;
            if (eventAiId && eventAiId !== aiId) return;

            if (
                event.eventType === 'graph_updated' ||
                event.action === 'refresh' ||
                event.action === 'invalidate'
            ) {
                scheduleRefresh('graph_event');
            }
        },
        [aiId, scheduleRefresh]
    );

    useEffect(() => {
        if (syncTickRef.current === null) {
            syncTickRef.current = syncTick;
            return;
        }

        if (syncTickRef.current === syncTick) return;
        syncTickRef.current = syncTick;
        void refreshActiveView(aiId);
    }, [aiId, refreshActiveView, syncTick]);

    return (
        <div className="flex h-full w-full bg-ide-bg text-ide-text font-sans overflow-hidden">
            {/* 1. File Explorer (Left Pane) */}
            <div style={{ width: explorerWidth }} className="flex-shrink-0 h-full flex flex-col min-w-[150px] max-w-[500px] border-r border-ide-border">
                <div className="px-4 py-2 text-xs font-bold text-ide-muted uppercase tracking-wider bg-ide-surface border-b border-ide-border">
                    Explorer
                </div>
                <FileExplorer aiId={aiId} className="flex-1 bg-ide-surface" />
            </div>

            {/* 2. Resizer */}
            <Resizer
                direction="horizontal"
                onResize={(d) => setExplorerWidth(prev => Math.max(150, Math.min(500, prev + d)))}
                resizeTarget="prev"
                className="w-1 bg-ide-border hover:bg-ide-accent cursor-col-resize transition-colors z-10"
            />

            {/* 3. Editor (Right Pane) */}
            <div className="flex-1 h-full min-w-0 bg-ide-bg relative">
                <FileEditor aiId={aiId} className="h-full w-full" />
            </div>
        </div>
    );
};

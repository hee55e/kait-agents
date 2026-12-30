import React, { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { useVFSStore } from '../store/useVFSStore';
import useStore from '../../../stores/useStore';
const MonacoCodeEditor = lazy(() => import('./MonacoCodeEditor'));
import type { editor as MonacoEditorNS } from 'monaco-editor';
import { STUDIO_SHORTCUTS } from '../../../features/shortcuts/registry';
import { formatShortcutLabel, useKeyboardShortcut } from '../../../hooks/useKeyboardShortcut';
import { FileBindingBar } from '../../../components/viewport/slots/FileBindingBar';
import {
    buildFileEditorRuntimeSnapshot,
    EMPTY_FILE_EDITOR_RUNTIME_SNAPSHOT,
    type FileEditorRuntimeSnapshot,
} from '../../../components/viewport/slots/fileContextAuthoring';
import { getLanguageFromPath } from '../../../utils/languageMapping';

interface FileEditorProps {
    aiId: string;
    className?: string;
}

export const FileEditor: React.FC<FileEditorProps> = ({ aiId, className }) => {
    const theme = useStore((state) => state.theme);
    const { selectedFile, fileContent, saveFile, invalidateSync } = useVFSStore(
        useShallow((state) => ({
            selectedFile: state.selectedFile,
            fileContent: state.fileContent,
            saveFile: state.saveFile,
            invalidateSync: state.invalidateSync,
        }))
    );
    const [content, setContent] = useState<string>('');
    const [isDirty, setIsDirty] = useState(false);
    const [isSaving, setIsSaving] = useState(false);
    const [runtimeSnapshot, setRuntimeSnapshot] = useState<FileEditorRuntimeSnapshot>(EMPTY_FILE_EDITOR_RUNTIME_SNAPSHOT);
    const editorRootRef = useRef<HTMLDivElement | null>(null);
    const editorInstanceRef = useRef<MonacoEditorNS.IStandaloneCodeEditor | null>(null);
    const saveShortcutLabel = useMemo(() => formatShortcutLabel(STUDIO_SHORTCUTS.SAVE_ACTIVE_EDITOR), []);

    useEffect(() => {
        if (fileContent !== null) {
            setContent(fileContent);
            setIsDirty(false);
        }
    }, [fileContent, selectedFile]);

    const syncRuntimeSnapshot = useCallback((editorInstance?: MonacoEditorNS.IStandaloneCodeEditor | null) => {
        setRuntimeSnapshot((prev) => buildFileEditorRuntimeSnapshot({
            content,
            editor: editorInstance || editorInstanceRef.current,
            previous: prev,
        }));
    }, [content]);

    const handleSave = useCallback(async () => {
        if (!selectedFile) return;
        setIsSaving(true);
        try {
            await saveFile(aiId, selectedFile.path, content);
            invalidateSync(aiId, 'file_saved');
            setIsDirty(false);
        } catch (error) {
            console.error('Failed to save:', error);
            alert('Failed to save file');
        } finally {
            setIsSaving(false);
        }
    }, [aiId, content, invalidateSync, saveFile, selectedFile]);

    useEffect(() => {
        syncRuntimeSnapshot();
    }, [content, syncRuntimeSnapshot]);

    const handleApplyGeneratedText = useCallback((nextContent: string) => {
        setContent(nextContent);
        setIsDirty(true);
    }, []);

    useKeyboardShortcut({
        shortcut: STUDIO_SHORTCUTS.SAVE_ACTIVE_EDITOR,
        onTrigger: () => handleSave(),
        enabled: Boolean(selectedFile && isDirty && !isSaving),
        scopeRef: editorRootRef,
        target: typeof document !== 'undefined' ? document : null,
        preventDefault: true,
        stopPropagation: false,
        capture: true,
    });

    if (!selectedFile) {
        return (
            <div className={`flex items-center justify-center h-full bg-ide-bg text-ide-muted ${className}`}>
                Select a file to edit
            </div>
        );
    }

    const language = getLanguageFromPath(selectedFile.path);

    return (
        <div ref={editorRootRef} className={`flex flex-col h-full bg-ide-bg ${className}`}>
            {/* Editor Header */}
            <div className="flex items-center justify-between px-4 py-2 bg-ide-surface border-b border-ide-border">
                <div className="flex items-center">
                    <span className="text-sm text-ide-text font-mono">
                        {selectedFile.path}
                    </span>
                    {isDirty && <span className="ml-2 text-xs text-yellow-500" title={`Save with ${saveShortcutLabel}`}>● Modified</span>}
                </div>
                <button
                    onClick={handleSave}
                    disabled={!isDirty || isSaving}
                    className={`px-3 py-1 text-xs rounded transition-colors ${isDirty
                            ? 'bg-ide-accent text-white hover:bg-opacity-90'
                            : 'bg-ide-surface-hover text-ide-muted cursor-not-allowed'
                        }`}
                    title={`Save (${saveShortcutLabel})`}
                >
                    {isSaving ? 'Saving...' : 'Save'}
                </button>
            </div>

            <FileBindingBar
                ownerKey={aiId}
                selectedFile={selectedFile}
                content={content}
                savedContent={fileContent}
                isDirty={isDirty}
                runtime={runtimeSnapshot}
                onApplyGeneratedText={handleApplyGeneratedText}
            />

            {/* Monaco Editor */}
            <div className="flex-1 overflow-hidden">
                <Suspense fallback={<div className="flex h-full w-full items-center justify-center text-ide-muted">Loading editor...</div>}>
                    <MonacoCodeEditor
                        height="100%"
                        theme={theme === 'light' ? 'vs' : 'vs-dark'}
                        path={selectedFile.path}
                        defaultLanguage={language}
                        value={content}
                        onMount={(editor) => {
                            editorInstanceRef.current = editor as MonacoEditorNS.IStandaloneCodeEditor;
                            syncRuntimeSnapshot(editor as MonacoEditorNS.IStandaloneCodeEditor);
                            editor.onDidChangeCursorPosition(() => syncRuntimeSnapshot(editor as MonacoEditorNS.IStandaloneCodeEditor));
                            editor.onDidChangeCursorSelection(() => syncRuntimeSnapshot(editor as MonacoEditorNS.IStandaloneCodeEditor));
                        }}
                        onChange={(value) => {
                            setContent(value || '');
                            setIsDirty(true);
                        }}
                        options={{
                            minimap: { enabled: false },
                            fontSize: 13,
                            scrollBeyondLastLine: false,
                            automaticLayout: true,
                            tabSize: 2,
                            fontFamily: 'Inter, Consolas, "Courier New", monospace',
                        }}
                    />
                </Suspense>
            </div>
        </div>
    );
};

import React, { memo } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { useVFSStore } from '../store/useVFSStore';
import {
    Folder,
    FileText,
    ChevronLeft
} from 'lucide-react';
import { resolveFileBrowserParentPath } from '../../../utils/fileBrowserPath';

interface FileExplorerProps {
    aiId: string;
    className?: string;
    onFileSelect?: (path: string) => void;
}

export const FileExplorer = memo(function FileExplorer({ aiId, className, onFileSelect }: FileExplorerProps) {
    const {
        files,
        currentPath,
        isLoading,
        error,
        fetchDirectory,
        selectFile
    } = useVFSStore(useShallow((state) => ({
        files: state.files,
        currentPath: state.currentPath,
        isLoading: state.isLoading,
        error: state.error,
        fetchDirectory: state.fetchDirectory,
        selectFile: state.selectFile,
    })));

    const handleNavigateUp = () => {
        const parentPath = resolveFileBrowserParentPath(currentPath);
        if (!parentPath) return;
        fetchDirectory(aiId, parentPath);
    };

    if (isLoading && files.length === 0) {
        return <div className="p-4 text-ide-muted">Loading file system...</div>;
    }

    if (error) {
        return <div className="p-4 text-red-500">Error: {error}</div>;
    }

    return (
        <div className={`flex flex-col h-full bg-ide-surface border-ide-border ${className}`}>
            {/* Header / Breadcrumbs */}
            <div className="flex items-center p-3 border-b border-ide-border bg-ide-surface">
                {Boolean(resolveFileBrowserParentPath(currentPath)) && (
                    <button
                        onClick={handleNavigateUp}
                        className="p-1 mr-2 text-ide-muted hover:text-ide-text rounded hover:bg-ide-hover transition-colors"
                    >
                        <ChevronLeft className="w-4 h-4" />
                    </button>
                )}
                <span className="text-sm font-mono text-ide-text truncate">
                    {currentPath}
                </span>
            </div>

            {/* File List */}
            <div className="flex-1 overflow-y-auto p-2">
                {files.map((node) => (
                    <div
                        key={node.path}
                        onClick={() => {
                            selectFile(aiId, node);
                            if (node.type === 'file' && onFileSelect) {
                                onFileSelect(node.path);
                            }
                        }}
                        className="flex items-center p-2 mb-1 rounded cursor-pointer hover:bg-ide-hover group transition-colors"
                    >
                        {node.type === 'directory' ? (
                            <Folder className="w-5 h-5 text-blue-400 mr-2 group-hover:text-blue-300" />
                        ) : (
                            <FileText className="w-5 h-5 text-ide-muted mr-2 group-hover:text-ide-text" />
                        )}
                        <span className={`text-sm ${node.type === 'directory' ? 'font-medium text-ide-text' : 'text-ide-muted group-hover:text-ide-text'}`}>
                            {node.name}
                        </span>
                        {node.modified_at && (
                            <span className="ml-auto text-xs hidden group-hover:block">
                                {new Date(node.modified_at).toLocaleDateString()}
                            </span>
                        )}
                    </div>
                ))}
                {files.length === 0 && (
                    <div className="text-center text-ide-muted mt-10 text-sm">
                        Empty directory
                    </div>
                )}
            </div>
        </div>
    );
});

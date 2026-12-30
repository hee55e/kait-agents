import { create } from 'zustand';
import { vfsApi } from '../api/client';
import { FileNode } from '../types';

interface VFSState {
    activeAiId: string | null;
    currentPath: string;
    files: FileNode[];
    isLoading: boolean;
    error: string | null;
    selectedFile: FileNode | null;
    fileContent: string | null;
    syncTick: number;

    // Actions
    setActiveAi: (aiId: string) => void;
    fetchDirectory: (aiId: string, path: string) => Promise<void>;
    refreshActiveView: (aiId: string) => Promise<void>;
    invalidateSync: (aiId: string, reason?: string) => void;
    selectFile: (aiId: string, file: FileNode) => Promise<void>;
    saveFile: (aiId: string, path: string, content: string) => Promise<void>;
    clearSelection: () => void;
}

export const useVFSStore = create<VFSState>((set, get) => ({
    activeAiId: null,
    currentPath: '/',
    files: [],
    isLoading: false,
    error: null,
    selectedFile: null,
    fileContent: null,
    syncTick: 0,

    setActiveAi: (aiId: string) => {
        set((state) => {
            if (state.activeAiId === aiId) return {};
            return {
                activeAiId: aiId,
                currentPath: '/',
                files: [],
                selectedFile: null,
                fileContent: null,
                error: null,
                isLoading: false,
            };
        });
    },

    fetchDirectory: async (aiId: string, path: string) => {
        set({ isLoading: true, error: null });
        try {
            const files = await vfsApi.listDirectory(aiId, path);
            // Sort: Directories first, then files
            files.sort((a, b) => {
                if (a.type === b.type) return a.name.localeCompare(b.name);
                return a.type === 'directory' ? -1 : 1;
            });
            set((state) => {
                if (state.activeAiId !== aiId) return {};
                return { files, currentPath: path, isLoading: false };
            });
        } catch (err: any) {
            set((state) => {
                if (state.activeAiId !== aiId) return {};
                return { error: err.message || 'Failed to fetch directory', isLoading: false };
            });
        }
    },

    refreshActiveView: async (aiId: string) => {
        if (get().activeAiId !== aiId) return;

        const nextPath = get().currentPath || '/';
        await get().fetchDirectory(aiId, nextPath);

        const selectedFile = get().selectedFile;
        if (!selectedFile || selectedFile.type !== 'file') return;

        try {
            const response = await vfsApi.readFile(aiId, selectedFile.path);
            set((state) => {
                if (state.activeAiId !== aiId) return {};
                return { fileContent: response.content };
            });
        } catch (err: any) {
            set((state) => {
                if (state.activeAiId !== aiId) return {};
                return { error: err.message || 'Failed to refresh selected file' };
            });
        }
    },

    invalidateSync: (aiId: string, _reason?: string) => {
        set((state) => {
            if (state.activeAiId !== aiId) return {};
            return { syncTick: state.syncTick + 1 };
        });
    },

    selectFile: async (aiId: string, file: FileNode) => {
        if (get().activeAiId !== aiId) return;

        if (file.type === 'directory') {
            // Navigate into directory
            await get().fetchDirectory(aiId, file.path);
        } else {
            // Read file content
            set({ isLoading: true, error: null });
            try {
                const response = await vfsApi.readFile(aiId, file.path);
                set((state) => {
                    if (state.activeAiId !== aiId) return {};
                    return { selectedFile: file, fileContent: response.content, isLoading: false };
                });
            } catch (err: any) {
                set((state) => {
                    if (state.activeAiId !== aiId) return {};
                    return { error: err.message || 'Failed to read file', isLoading: false };
                });
            }
        }
    },

    saveFile: async (aiId: string, path: string, content: string) => {
        if (get().activeAiId !== aiId) return;

        set({ isLoading: true });
        try {
            await vfsApi.writeFile(aiId, { path, content });
            set((state) => {
                if (state.activeAiId !== aiId) return {};
                return { fileContent: content, isLoading: false };
            });
        } catch (err: any) {
            set((state) => {
                if (state.activeAiId !== aiId) return {};
                return { error: err.message || 'Failed to save file', isLoading: false };
            });
            throw err;
        }
    },

    clearSelection: () => set({ selectedFile: null, fileContent: null }),
}));

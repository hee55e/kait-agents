import { apiClient } from '../../../api/client';
import { FileNode, VFSReadResponse, VFSWriteRequest } from '../types';

export const vfsApi = {
    listDirectory: async (aiId: string, path: string = '/'): Promise<FileNode[]> => {
        const { data } = await apiClient.get<FileNode[]>(`/vfs/${aiId}/ls`, {
            params: { path },
        });
        return data;
    },

    readFile: async (aiId: string, path: string): Promise<VFSReadResponse> => {
        const { data } = await apiClient.get<VFSReadResponse>(`/vfs/${aiId}/read`, {
            params: { path },
        });
        return data;
    },

    writeFile: async (aiId: string, req: VFSWriteRequest): Promise<{ success: boolean; path: string }> => {
        const { data } = await apiClient.post<{ success: boolean; path: string }>(
            `/vfs/${aiId}/write`,
            req
        );
        return data;
    },
};

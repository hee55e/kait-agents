export interface FileNode {
    name: string;
    path: string;
    type: 'file' | 'directory';
    size?: number;
    modified_at?: string;
    metadata?: Record<string, any>;
    children?: FileNode[]; // For tree view structures
}

export interface VFSWriteRequest {
    path: string;
    content: string;
}

export interface VFSReadResponse {
    content: string;
    path: string;
}

import { memo, useMemo } from 'react'
import type { BlockTemplateProps } from '../../BlockRenderer'
import ArtifactStyle, { type ArtifactBlock, type ArtifactType } from '../tool_call/ArtifactStyle'

// Data structure received from backend 'manage_app' tool via 'app' segment
interface AppBlockData {
    type: string
    app_id: string
    status: string
    version: number
    message?: string
    validation?: {
        valid: boolean
        error_message?: string
    }
    fix_guidance?: string
    code?: string
    title?: string
}

function AppBlock({ block }: BlockTemplateProps) {
    const data = block as unknown as AppBlockData

    // Transform AppBlockData to ArtifactStyle's expected prop structure
    // This allows us to reuse the polished ArtifactStyle component for consistent UI
    const artifactBlock = useMemo<ArtifactBlock>(() => {
        // Map 'app' type to 'react' for rendering if strictly 'app'
        // manage_app usually returns the actual underlying type (e.g. react) in the 'type' field
        const rawType = data.type || 'react'
        const artifactType = (rawType === 'app' ? 'react' : rawType) as ArtifactType

        return {
            status: data.status === 'error' ? 'error' : 'completed',
            error: data.validation?.error_message, // Block-level error

            // Map to ArtifactData structure used by ArtifactStyle
            artifactData: {
                viewport_id: data.app_id,
                artifact_type: artifactType,
                title: data.title || data.app_id || 'App',
                content: data.code,
                styles: '',
                language: 'typescript', // Default to typescript for apps
                error: data.validation?.error_message
            },

            // Map to arguments for fallback behavior
            arguments: {
                content: data.code,
                title: data.title || data.app_id,
                artifact_type: artifactType,
                language: 'typescript'
            }
        }
    }, [data])

    // Reuse the existing ArtifactStyle component to render the preview card
    return <ArtifactStyle block={artifactBlock} />
}

export default memo(AppBlock)

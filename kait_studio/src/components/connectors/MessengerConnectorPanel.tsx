import { useState, useEffect, useCallback, useRef, useMemo } from 'react'
import {
    MessageSquare,
    Plus,
    Trash2,
    Loader2,
    Bot,
    Link as LinkIcon,
    RefreshCw,
    Copy,
    ExternalLink,
    ShieldAlert,
    ShieldOff,
} from 'lucide-react'
import clsx from 'clsx'
import apiClient from '../../api/client'
import { useTranslation, type TranslationKey } from '../../locales'
import { ConnectorStatusToast } from './shared/ConnectorStatusToast'
import { useConnectorFeedback } from './shared/useConnectorFeedback'
import { getConnectorApiErrorMessage } from './shared/apiError'
import { loadAIInstancesCached } from '../../resources/aiCatalogResource'

import ToolAuthorizationEditor from './shared/ToolAuthorizationEditor'

/**
 * MessengerConnectorPanel Types
 */
const MESSENGER_SESSION_OPTIONS_LIMIT = 100

const MANUAL_CLEANUP_REQUIRED_CODE = 'messenger_channel_manual_cleanup_required'

function isManualCleanupRequiredError(error: unknown): boolean {
    if (!error || typeof error !== 'object') return false

    const response = (error as {
        response?: {
            status?: number
            data?: { detail?: unknown }
        }
    }).response
    const detail = response?.data?.detail

    return response?.status === 409
        && typeof detail === 'object'
        && detail !== null
        && (detail as { code?: unknown }).code === MANUAL_CLEANUP_REQUIRED_CODE
}

interface MessengerChannel {
    channel_id: string
    platform: string | null
    ai_instance_id: string | null
    session_type: string | null
    session_binding_mode?: 'auto' | 'latest' | 'session' | null
    bound_session_id?: string | null
    webhook_url: string | null
    webhook_registered: boolean
    manual_setup_required?: boolean
    manual_setup_confirmed?: boolean
    required_header_name?: string | null
    credential_mode?: 'manual' | 'smart' | null
    display_name: string | null
    status: string | null
    status_message: string | null
    created_at: string | null
    updated_at: string | null
    bot_info?: {
        id?: string
        username?: string
        name?: string
    }
}

interface AIInstance {
    ai_instance_id: string
    name: string
    description?: string
}

interface SessionOption {
    session_id: string
    name?: string | null
    message_count?: number
    display_message_count?: number
    last_message_time?: string | null
}

type SessionBindingMode = 'auto' | 'latest' | 'session'

interface Platform {
    id: string
    name: string
    icon?: string | null
    auth_fields?: Array<{
        key: string
        label: string
        type?: string  // 'password' | 'text' | 'select'
        placeholder?: string
        required?: boolean
        required_in_connection_modes?: string[]
        secret?: boolean  // optional fallback
        default?: string
        options?: Array<{ label: string; value: string }>
        env_candidates?: string[]
        min_length?: number
    }>
    webhook_supported?: boolean
    notes?: string
}

interface MessengerRuntimeIngressState {
    paused?: boolean
    reason?: string | null
    paused_at?: string | null
    source?: string | null
}

const PLATFORM_NAME_KEYS: Record<string, TranslationKey> = {
    telegram: 'messengerConnector.platforms.telegram',
    slack: 'messengerConnector.platforms.slack',
    discord: 'messengerConnector.platforms.discord',
    kakao_channel: 'messengerConnector.platforms.kakaoChannel',
    custom: 'messengerConnector.platforms.custom',
}

const FIELD_LABEL_KEYS: Record<string, TranslationKey> = {
    credential_mode: 'messengerConnector.fields.credentialMode',
    connection_mode: 'messengerConnector.fields.connectionMode',
    bot_token: 'messengerConnector.fields.botToken',
    signing_secret: 'messengerConnector.fields.signingSecret',
    public_key: 'messengerConnector.fields.publicKey',
    application_id: 'messengerConnector.fields.applicationId',

    allowed_user_ids: 'messengerConnector.fields.allowedUserIds',
    allow_broad_message_content: 'messengerConnector.fields.allowBroadMessageContent',
    webhook_secret: 'messengerConnector.fields.webhookSecret',
    polling_timeout_seconds: 'messengerConnector.fields.pollingTimeoutSeconds',
    polling_error_backoff_seconds: 'messengerConnector.fields.pollingErrorBackoffSeconds',
    polling_conflict_backoff_seconds: 'messengerConnector.fields.pollingConflictBackoffSeconds',
}

const OPTION_LABEL_KEYS: Record<string, TranslationKey> = {
    manual: 'messengerConnector.options.manual',
    smart: 'messengerConnector.options.smart',
    polling: 'messengerConnector.options.polling',
    webhook: 'messengerConnector.options.webhook',

    gateway: 'messengerConnector.options.gateway',
    false: 'messengerConnector.options.disabled',
    true: 'messengerConnector.options.enabled',
}

const FIELD_PLACEHOLDER_KEYS: Record<string, TranslationKey> = {
    bot_token: 'messengerConnector.placeholders.botToken',
    signing_secret: 'messengerConnector.placeholders.signingSecret',
    public_key: 'messengerConnector.placeholders.publicKey',
    application_id: 'messengerConnector.placeholders.applicationId',

    allowed_user_ids: 'messengerConnector.placeholders.allowedUserIds',
    webhook_secret: 'messengerConnector.placeholders.webhookSecret',
    polling_timeout_seconds: 'messengerConnector.placeholders.pollingTimeoutSeconds',
    polling_error_backoff_seconds: 'messengerConnector.placeholders.pollingErrorBackoffSeconds',
    polling_conflict_backoff_seconds: 'messengerConnector.placeholders.pollingConflictBackoffSeconds',
}

/**
 * MessengerConnectorPanel
 * Messenger bridge channel management panel.
 */
interface MessengerConnectorPanelProps {
    initialEditingChannelId?: string | null
    focusedAIInstanceId?: string | null
}

function MessengerConnectorPanel({
    initialEditingChannelId = null,
    focusedAIInstanceId = null,
}: MessengerConnectorPanelProps) {
    const { t } = useTranslation()
    const [loading, setLoading] = useState(true)
    const [saving, setSaving] = useState(false)
    const [platformsLoading, setPlatformsLoading] = useState(true)
    const { error, success, clearError, showError, showSuccess } = useConnectorFeedback()

    // Channel list
    const [channels, setChannels] = useState<MessengerChannel[]>([])

    // AI instance list
    const [aiInstances, setAiInstances] = useState<AIInstance[]>([])

    // Platform list (loaded from backend)
    const [platforms, setPlatforms] = useState<Platform[]>([])
    const [sessionOptionsByAI, setSessionOptionsByAI] = useState<Record<string, SessionOption[]>>({})
    const [routingUpdatingChannelId, setRoutingUpdatingChannelId] = useState<string | null>(null)
    const [manualSetupConfirmingChannelId, setManualSetupConfirmingChannelId] = useState<string | null>(null)
    const [editingChannelId, setEditingChannelId] = useState<string | null>(null)
    const initialEditingAppliedRef = useRef<string | null>(null)
    const [runtimeActionLoading, setRuntimeActionLoading] = useState(false)
    const [runtimeIngressState, setRuntimeIngressState] = useState<MessengerRuntimeIngressState>({
        paused: false,
        reason: null,
    })

    // New channel form
    const [showAddForm, setShowAddForm] = useState(false)
    const [newChannel, setNewChannel] = useState({
        platform: '',
        ai_instance_id: '',
        channel_name: '',
        session_binding_mode: 'auto' as SessionBindingMode,
        bound_session_id: '',
        credentials: {} as Record<string, string>,
    })
    const [isChannelNameCustomized, setIsChannelNameCustomized] = useState(false)

    // Load channel list
    const loadChannels = useCallback(async () => {
        try {
            setLoading(true)
            clearError()

            const response = await apiClient.get('/connectors/messenger/channels') as { data?: { channels?: MessengerChannel[] } }
            setChannels(response.data?.channels || [])
        } catch (err) {
            console.error('Failed to load messenger channels:', err)
            showError(t('messengerConnector.messages.loadFailed'))
        } finally {
            setLoading(false)
        }
    }, [clearError, showError, t])

    // Load AI instances
    const loadAIInstances = useCallback(async () => {
        try {
            const instances = await loadAIInstancesCached() as unknown as AIInstance[]
            setAiInstances(instances || [])
        } catch (err) {
            console.error('Failed to load AI instances:', err)
        }
    }, [])

    const normalizeSessionOptions = useCallback((raw: unknown): SessionOption[] => {
        if (!Array.isArray(raw)) return []
        const normalized: SessionOption[] = []
        raw.forEach((item) => {
            if (!item || typeof item !== 'object') return
            const sessionId = (item as Record<string, unknown>).session_id
            if (typeof sessionId !== 'string' || !sessionId) return
            const name = (item as Record<string, unknown>).name
            const messageCount = (item as Record<string, unknown>).message_count
            const displayMessageCount = (item as Record<string, unknown>).display_message_count
            const lastMessageTime = (item as Record<string, unknown>).last_message_time
            normalized.push({
                session_id: sessionId,
                name: typeof name === 'string' ? name : null,
                message_count: typeof messageCount === 'number' ? messageCount : undefined,
                display_message_count: typeof displayMessageCount === 'number' ? displayMessageCount : undefined,
                last_message_time: typeof lastMessageTime === 'string' ? lastMessageTime : null,
            })
        })
        return normalized
    }, [])

    const loadSessionsForAI = useCallback(async (aiInstanceId: string) => {
        if (!aiInstanceId) return
        try {
            const sessions = await apiClient.listSessions(aiInstanceId, {
                limit: MESSENGER_SESSION_OPTIONS_LIMIT,
                includeDisplayMessageCounts: false,
                includeRuntimeSummary: false,
            })
            setSessionOptionsByAI((prev) => ({
                ...prev,
                [aiInstanceId]: normalizeSessionOptions(sessions),
            }))
        } catch (err) {
            console.error(`Failed to load sessions for AI ${aiInstanceId}:`, err)
        }
    }, [normalizeSessionOptions])

    // Load platform list (backend is the single source of truth).
    const loadPlatforms = useCallback(async () => {
        try {
            setPlatformsLoading(true)
            const response = await apiClient.get('/connectors/messenger/platforms') as { data?: { platforms?: Platform[] } }
            const nextPlatforms = response.data?.platforms
            setPlatforms(Array.isArray(nextPlatforms) ? nextPlatforms : [])
        } catch (err) {
            console.error('Failed to load messenger platforms:', err)
            setPlatforms([])
            showError(getConnectorApiErrorMessage(err, t('messengerConnector.messages.platformMetadataLoadFailed')))
        } finally {
            setPlatformsLoading(false)
        }
    }, [showError, t])

    const loadRuntimeState = useCallback(async () => {
        try {
            const response = await apiClient.get('/connectors/messenger/runtime/state') as {
                data?: { ingress?: MessengerRuntimeIngressState }
            }
            setRuntimeIngressState({
                paused: Boolean(response.data?.ingress?.paused),
                reason: response.data?.ingress?.reason || null,
                paused_at: response.data?.ingress?.paused_at || null,
                source: response.data?.ingress?.source || null,
            })
        } catch (err) {
            console.error('Failed to load messenger runtime state:', err)
            setRuntimeIngressState({
                paused: false,
                reason: null,
            })
        }
    }, [])

    useEffect(() => {
        loadChannels()
        loadAIInstances()
        loadPlatforms()
        loadRuntimeState()
    }, [loadChannels, loadAIInstances, loadPlatforms, loadRuntimeState])

    useEffect(() => {
        if (platforms.length === 0) return
        setNewChannel((prev) => {
            if (platforms.some((platform) => platform.id === prev.platform)) {
                return prev
            }
            return {
                ...prev,
                platform: platforms[0].id,
                credentials: {},
            }
        })
    }, [platforms])

    useEffect(() => {
        const aiIds = Array.from(
            new Set(
                channels
                    .map((channel) => channel.ai_instance_id)
                    .filter((value): value is string => typeof value === 'string' && value.length > 0)
            )
        )
        aiIds.forEach((aiId) => {
            if (!sessionOptionsByAI[aiId]) {
                void loadSessionsForAI(aiId)
            }
        })
    }, [channels, loadSessionsForAI, sessionOptionsByAI])

    useEffect(() => {
        const aiId = newChannel.ai_instance_id
        if (!aiId) return
        if (sessionOptionsByAI[aiId]) return
        void loadSessionsForAI(aiId)
    }, [loadSessionsForAI, newChannel.ai_instance_id, sessionOptionsByAI])

    useEffect(() => {
        if (!editingChannelId) return
        const hasEditingChannel = channels.some((channel) => channel.channel_id === editingChannelId)
        if (!hasEditingChannel) {
            setEditingChannelId(null)
        }
    }, [channels, editingChannelId])

    useEffect(() => {
        initialEditingAppliedRef.current = null
    }, [initialEditingChannelId])

    useEffect(() => {
        if (!initialEditingChannelId) return
        if (initialEditingAppliedRef.current === initialEditingChannelId) return
        const hasTargetChannel = channels.some((channel) => channel.channel_id === initialEditingChannelId)
        if (!hasTargetChannel) return

        setEditingChannelId(initialEditingChannelId)
        initialEditingAppliedRef.current = initialEditingChannelId
    }, [channels, initialEditingChannelId])

    useEffect(() => {
        if (!focusedAIInstanceId) return
        const focusedAiName = aiInstances.find((ai) => ai.ai_instance_id === focusedAIInstanceId)?.name || ''
        setNewChannel((prev) => {
            if (prev.ai_instance_id === focusedAIInstanceId) return prev
            const shouldAutoFillChannelName = !isChannelNameCustomized || !String(prev.channel_name || '').trim()
            return {
                ...prev,
                ai_instance_id: focusedAIInstanceId,
                bound_session_id: '',
                channel_name: shouldAutoFillChannelName ? focusedAiName : prev.channel_name,
            }
        })
    }, [aiInstances, focusedAIInstanceId, isChannelNameCustomized])

    const resolvePlatformName = useCallback((platformId: string, fallbackName?: string | null): string => {
        const key = PLATFORM_NAME_KEYS[platformId]
        if (key) return t(key)
        return fallbackName || platformId
    }, [t])

    const resolveFieldLabel = useCallback((fieldKey: string, fallbackLabel: string): string => {
        const key = FIELD_LABEL_KEYS[fieldKey]
        if (key) return t(key)
        return fallbackLabel
    }, [t])

    const resolveOptionLabel = useCallback((value: string, fallbackLabel: string): string => {
        const key = OPTION_LABEL_KEYS[value]
        if (key) return t(key)
        return fallbackLabel
    }, [t])

    const resolveFieldPlaceholder = useCallback((fieldKey: string, fallbackPlaceholder?: string): string => {
        const key = FIELD_PLACEHOLDER_KEYS[fieldKey]
        if (key) return t(key)
        return fallbackPlaceholder || ''
    }, [t])

    const resolveSessionBindingMode = useCallback((rawMode?: string | null): SessionBindingMode => {
        if (rawMode === 'latest' || rawMode === 'session') return rawMode
        return 'auto'
    }, [])

    const resolveSessionBindingModeLabel = useCallback((mode: SessionBindingMode): string => {
        if (mode === 'latest') return t('messengerConnector.routing.modes.latest')
        if (mode === 'session') return t('messengerConnector.routing.modes.session')
        return t('messengerConnector.routing.modes.auto')
    }, [t])

    const formatSessionOptionLabel = useCallback((session: SessionOption): string => {
        const title = (session.name || '').trim() || session.session_id.slice(0, 8)
        const count = typeof session.display_message_count === 'number'
            ? session.display_message_count
            : typeof session.message_count === 'number'
                ? session.message_count
                : 0
        return `${title} (${count})`
    }, [])

        // Create channel
    const handleCreateChannel = async () => {
        if (platformsLoading || platforms.length === 0) {
            showError(t('messengerConnector.messages.platformMetadataLoadFailed'))
            return
        }

        if (!newChannel.ai_instance_id) {
            showError(t('messengerConnector.messages.selectAiRequired'))
            return
        }

        const createMode = resolveSessionBindingMode(newChannel.session_binding_mode)
        const newChannelSessionOptions = sessionOptionsByAI[newChannel.ai_instance_id] || []
        const createBoundSessionId = createMode === 'session'
            ? (newChannel.bound_session_id || newChannelSessionOptions[0]?.session_id || '')
            : ''
        if (createMode === 'session' && !createBoundSessionId) {
            showError(t('messengerConnector.routing.noSessions'))
            return
        }

        const platform = platforms.find(p => p.id === newChannel.platform)

        // Merge with defaults
        const finalCredentials = { ...newChannel.credentials }
        platform?.auth_fields?.forEach(field => {
            if (!finalCredentials[field.key] && field.default) {
                finalCredentials[field.key] = field.default
            }
        })
        const credentialMode = (finalCredentials.credential_mode || 'manual').toLowerCase()
        const connectionMode = (finalCredentials.connection_mode || '').toLowerCase()

        const isRequiredByConnectionMode = (field: NonNullable<Platform['auth_fields']>[number]): boolean => {
            const modeRequirements = Array.isArray(field.required_in_connection_modes)
                ? field.required_in_connection_modes
                    .map((mode) => String(mode || '').trim().toLowerCase())
                    .filter(Boolean)
                : []
            if (modeRequirements.length > 0) {
                return modeRequirements.includes('*') || modeRequirements.includes(connectionMode)
            }
            return field.required !== false
        }

        const requiredFields = (platform?.auth_fields?.filter((field) => {
            if (!isRequiredByConnectionMode(field)) return false
            if (
                credentialMode === 'smart'
                && field.key !== 'credential_mode'
                && field.key !== 'connection_mode'
                && Array.isArray(field.env_candidates)
                && field.env_candidates.length > 0
            ) {
                return false
            }
            return true
        }) || [])
        for (const field of requiredFields) {
            if (!finalCredentials[field.key]) {
                showError(t('messengerConnector.messages.requiredField', { field: resolveFieldLabel(field.key, field.label) }))
                return
            }
        }
        for (const field of platform?.auth_fields || []) {
            const value = String(finalCredentials[field.key] || '')
            if (typeof field.min_length === 'number' && value.length < field.min_length) {
                showError(t('messengerConnector.messages.minimumLength', {
                    field: resolveFieldLabel(field.key, field.label),
                    count: field.min_length,
                }))
                return
            }
        }

        try {
            setSaving(true)
            clearError()

            await apiClient.post('/connectors/messenger/channels', {
                platform: newChannel.platform,
                ai_instance_id: newChannel.ai_instance_id,
                credentials: finalCredentials,
                channel_name: newChannel.channel_name || undefined,
                session_binding_mode: createMode,
                bound_session_id: createMode === 'session' ? createBoundSessionId : null,
            })

            showSuccess(t('messengerConnector.messages.created'), 3000)
            setShowAddForm(false)
            setIsChannelNameCustomized(false)
            setNewChannel({
                platform: platforms[0]?.id || '',
                ai_instance_id: '',
                channel_name: '',
                session_binding_mode: 'auto',
                bound_session_id: '',
                credentials: {},
            })
            loadChannels()
        } catch (err) {
            console.error('Failed to create channel:', err)
            showError(getConnectorApiErrorMessage(err, t('messengerConnector.messages.createFailed')))
        } finally {
            setSaving(false)
        }
    }

    // Delete channel
    const handleDeleteChannel = async (channelId: string) => {
        if (!confirm(t('messengerConnector.actions.deleteConfirm'))) {
            return
        }

        const channelUrl = `/connectors/messenger/channels/${channelId}`

        try {
            await apiClient.delete(channelUrl)
            showSuccess(t('messengerConnector.messages.deleted'), 3000)
            loadChannels()
        } catch (err) {
            if (!isManualCleanupRequiredError(err)) {
                console.error('Failed to delete channel:', err)
                showError(getConnectorApiErrorMessage(err, t('messengerConnector.messages.deleteFailed')))
                return
            }

            if (!confirm(t('messengerConnector.actions.confirmManualCleanupPrompt'))) {
                return
            }

            try {
                await apiClient.delete(channelUrl, {
                    params: { manual_cleanup_confirmed: true },
                })
                showSuccess(t('messengerConnector.messages.deleted'), 3000)
                loadChannels()
            } catch (retryErr) {
                console.error('Failed to delete channel after manual cleanup confirmation:', retryErr)
                showError(getConnectorApiErrorMessage(retryErr, t('messengerConnector.messages.deleteFailed')))
            }
        }
    }

    const updateChannelRouting = useCallback(async (
        channel: MessengerChannel,
        mode: SessionBindingMode,
        boundSessionId?: string | null,
    ) => {
        try {
            setRoutingUpdatingChannelId(channel.channel_id)
            clearError()

            await apiClient.put(`/connectors/messenger/channels/${channel.channel_id}/routing`, {
                session_binding_mode: mode,
                bound_session_id: mode === 'session' ? (boundSessionId || null) : null,
            })

            if (channel.ai_instance_id) {
                void loadSessionsForAI(channel.ai_instance_id)
            }
            await loadChannels()
            showSuccess(t('messengerConnector.messages.routingSaved'), 2000)
        } catch (err) {
            console.error('Failed to update messenger channel routing:', err)
            showError(getConnectorApiErrorMessage(err, t('messengerConnector.messages.routingSaveFailed')))
        } finally {
            setRoutingUpdatingChannelId(null)
        }
    }, [clearError, loadChannels, loadSessionsForAI, showError, showSuccess, t])

    // Copy webhook URL
    const handleCopyWebhook = (url: string) => {
        navigator.clipboard.writeText(url)
        showSuccess(t('messengerConnector.messages.copied'), 2000)
    }

    const handleCopyHeaderName = (headerName: string) => {
        navigator.clipboard.writeText(headerName)
        showSuccess(t('messengerConnector.messages.headerCopied'), 2000)
    }

    const handleGenerateKakaoSecret = async () => {
        const bytes = new Uint8Array(32)
        crypto.getRandomValues(bytes)
        const secret = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')

        setNewChannel((prev) => ({
            ...prev,
            credentials: { ...prev.credentials, webhook_secret: secret },
        }))

        try {
            await navigator.clipboard.writeText(secret)
            showSuccess(t('messengerConnector.messages.secretGenerated'), 2500)
        } catch (err) {
            console.error('Failed to copy generated Kakao webhook secret:', err)
            showError(t('messengerConnector.messages.secretGeneratedCopyFailed'))
        }
    }

    const handleConfirmManualSetup = async (channelId: string) => {
        if (!confirm(t('messengerConnector.actions.confirmManualSetupPrompt'))) {
            return
        }
        try {
            setManualSetupConfirmingChannelId(channelId)
            clearError()
            await apiClient.post(`/connectors/messenger/channels/${channelId}/manual-setup-confirm`)
            await loadChannels()
            showSuccess(t('messengerConnector.messages.manualSetupConfirmed'), 2500)
        } catch (err) {
            console.error('Failed to confirm messenger manual setup:', err)
            showError(getConnectorApiErrorMessage(err, t('messengerConnector.messages.manualSetupConfirmFailed')))
        } finally {
            setManualSetupConfirmingChannelId(null)
        }
    }

    const handleRefresh = () => {
        void loadChannels()
        void loadPlatforms()
        void loadRuntimeState()
    }

    const handleEmergencyStop = async () => {
        if (!confirm(t('messengerConnector.emergency.stopConfirm'))) {
            return
        }
        try {
            setRuntimeActionLoading(true)
            clearError()
            const response = await apiClient.post('/connectors/messenger/runtime/emergency-stop', {
                pause_messenger_ingress: true,
                cancel_active_executions: true,
                reason: 'studio_emergency_stop',
            })
            const payload = response.data as {
                success?: boolean
                error_message?: string | null
            }
            if (!payload?.success) {
                showError(payload?.error_message || t('messengerConnector.emergency.stopFailed'))
                return
            }
            showSuccess(t('messengerConnector.emergency.stopSucceeded'), 2500)
            await loadRuntimeState()
        } catch (err) {
            console.error('Failed to emergency stop messenger runtime:', err)
            showError(getConnectorApiErrorMessage(err, t('messengerConnector.emergency.stopFailed')))
        } finally {
            setRuntimeActionLoading(false)
        }
    }

    const handleResumeIngress = async () => {
        try {
            setRuntimeActionLoading(true)
            clearError()
            const response = await apiClient.post('/connectors/messenger/runtime/resume')
            const payload = response.data as {
                success?: boolean
                error_message?: string | null
            }
            if (!payload?.success) {
                showError(payload?.error_message || t('messengerConnector.emergency.resumeFailed'))
                return
            }
            showSuccess(t('messengerConnector.emergency.resumeSucceeded'), 2500)
            await loadRuntimeState()
        } catch (err) {
            console.error('Failed to resume messenger ingress:', err)
            showError(getConnectorApiErrorMessage(err, t('messengerConnector.emergency.resumeFailed')))
        } finally {
            setRuntimeActionLoading(false)
        }
    }

    const visibleChannels = useMemo(
        () => focusedAIInstanceId
            ? channels.filter((channel) => channel.ai_instance_id === focusedAIInstanceId)
            : channels,
        [channels, focusedAIInstanceId]
    )

    const newChannelSessionOptions = newChannel.ai_instance_id ? (sessionOptionsByAI[newChannel.ai_instance_id] || []) : []
    const newChannelSessionMode = resolveSessionBindingMode(newChannel.session_binding_mode)

    // Get platform icon
    const getPlatformIcon = (platformId: string) => {
        switch (platformId) {
            case 'telegram':
                return '📱'
            case 'slack':
                return '💼'
            case 'discord':
                return '🎮'
            case 'kakao_channel':
                return '💛'
            case 'custom':
                return '🔗'
            default:
                return '💬'
        }
    }

    if (loading) {
        return (
            <div className="flex items-center justify-center py-8">
                <Loader2 size={24} className="animate-spin text-ide-accent" />
            </div>
        )
    }

    return (
        <div className="settings-section">
            {/* Section Header */}
            <div className="settings-section-header">
                <div className="settings-section-icon settings-section-icon--purple">
                    <MessageSquare size={18} />
                </div>
                <div className="flex-1">
                    <div className="settings-section-title flex items-center gap-2">
                        <span>{t('messengerConnector.title')}</span>
                        {runtimeIngressState.paused && (
                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-red-500/15 text-red-500 font-medium">
                                {t('messengerConnector.emergency.pausedBadge')}
                            </span>
                        )}
                    </div>
                    <div className="settings-section-subtitle">{t('messengerConnector.subtitle')}</div>
                </div>
                <div className="flex items-center gap-2">
                    {runtimeIngressState.paused && (
                        <button
                            onClick={() => void handleResumeIngress()}
                            className="btn-secondary px-2.5 py-1.5 text-[11px] flex items-center gap-1.5"
                            title={t('messengerConnector.emergency.resume')}
                            disabled={runtimeActionLoading}
                        >
                            <ShieldOff size={13} />
                            <span>{t('messengerConnector.emergency.resume')}</span>
                        </button>
                    )}
                    <button
                        onClick={() => void handleEmergencyStop()}
                        className="px-2.5 py-1.5 text-[11px] rounded border border-red-500/50 text-red-500 hover:bg-red-500/10 transition-colors flex items-center gap-1.5 disabled:opacity-50 disabled:cursor-not-allowed"
                        title={t('messengerConnector.emergency.stop')}
                        disabled={runtimeActionLoading}
                    >
                        <ShieldAlert size={13} />
                        <span>{t('messengerConnector.emergency.stop')}</span>
                    </button>
                    <button onClick={handleRefresh} className="btn-icon" title={t('messengerConnector.actions.refresh')}>
                        <RefreshCw size={14} />
                    </button>
                </div>
            </div>

            <ConnectorStatusToast error={error} success={success} />

            {runtimeIngressState.paused && (
                <div className="mb-4 text-[11px] text-red-500 bg-red-500/10 border border-red-500/30 rounded px-3 py-2">
                    {runtimeIngressState.reason
                        ? t('messengerConnector.emergency.bannerWithReason', { reason: runtimeIngressState.reason })
                        : t('messengerConnector.emergency.banner')}
                </div>
            )}

            {/* Connected Channels */}
            <div className="settings-group mb-4">
                <div className="settings-group-label">
                    <Bot size={12} className="inline mr-1.5" />
                    {t('messengerConnector.channels.title', { count: visibleChannels.length })}
                </div>

                {visibleChannels.length === 0 ? (
                    <div className="settings-empty">
                        {t('messengerConnector.channels.empty')}
                    </div>
                ) : (
                    visibleChannels.map((channel) => {
                        const ai = aiInstances.find(a => a.ai_instance_id === channel.ai_instance_id)
                        const sessionBindingMode = resolveSessionBindingMode(channel.session_binding_mode)
                        const sessionOptions = channel.ai_instance_id ? (sessionOptionsByAI[channel.ai_instance_id] || []) : []
                        const routingUpdating = routingUpdatingChannelId === channel.channel_id
                        const isEditing = editingChannelId === channel.channel_id
                        const routingLabel = resolveSessionBindingModeLabel(sessionBindingMode)
                        const boundSessionLabel = sessionBindingMode === 'session' && channel.bound_session_id
                            ? ` · ${channel.bound_session_id.slice(0, 8)}`
                            : ''
                        return (
                            <div key={channel.channel_id} className="settings-row">
                                <div className="settings-row-icon text-lg">
                                    {getPlatformIcon(channel.platform || 'custom')}
                                </div>
                                <div className="settings-row-content flex-1 min-w-0">
                                    <div className="settings-row-title flex items-center gap-2">
                                        <span>{channel.display_name || resolvePlatformName(channel.platform || 'custom', channel.platform)}</span>
                                        {channel.webhook_registered && !channel.manual_setup_confirmed && (
                                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-green-500/10 text-green-500 font-medium">
                                                {t('messengerConnector.channels.live')}
                                            </span>
                                        )}
                                        {channel.manual_setup_confirmed && (
                                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-blue-500/10 text-blue-500 font-medium">
                                                {t('messengerConnector.channels.ownerConfirmed')}
                                            </span>
                                        )}
                                        {channel.manual_setup_required && (
                                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/10 text-amber-500 font-medium">
                                                {t('messengerConnector.channels.setupRequired')}
                                            </span>
                                        )}
                                        {channel.status === 'error' && (
                                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-red-500/10 text-red-500 font-medium">
                                                {t('messengerConnector.channels.error')}
                                            </span>
                                        )}
                                    </div>
                                    <div className="settings-row-subtitle">
                                        {t('messengerConnector.channels.aiPrefix')}: {ai?.name || t('messengerConnector.channels.unknownAi')} · {channel.session_type || t('messengerConnector.channels.defaultSessionType')}
                                    </div>
                                    <div className="text-[10px] text-ide-muted mt-1">
                                        {t('messengerConnector.routing.modeLabel')}: {routingLabel}{boundSessionLabel}
                                    </div>
                                    {isEditing && (
                                        <div className="mt-2 grid grid-cols-1 gap-2">
                                            <div>
                                                <label className="block text-[10px] font-bold uppercase text-ide-muted mb-1">
                                                    {t('messengerConnector.routing.modeLabel')}
                                                </label>
                                                <select
                                                    value={sessionBindingMode}
                                                    disabled={routingUpdating}
                                                    onChange={(e) => {
                                                        const nextMode = resolveSessionBindingMode(e.target.value)
                                                        const fallbackSessionId = nextMode === 'session'
                                                            ? (channel.bound_session_id || sessionOptions[0]?.session_id || null)
                                                            : null
                                                        if (nextMode === 'session' && !fallbackSessionId) {
                                                            showError(t('messengerConnector.routing.noSessions'))
                                                            return
                                                        }
                                                        void updateChannelRouting(
                                                            channel,
                                                            nextMode,
                                                            fallbackSessionId,
                                                        )
                                                    }}
                                                    className="settings-select w-full text-xs"
                                                >
                                                    <option value="auto">{t('messengerConnector.routing.modes.auto')}</option>
                                                    <option value="latest">{t('messengerConnector.routing.modes.latest')}</option>
                                                    <option value="session">{t('messengerConnector.routing.modes.session')}</option>
                                                </select>
                                            </div>
                                            {sessionBindingMode === 'session' && (
                                                <div>
                                                    <label className="block text-[10px] font-bold uppercase text-ide-muted mb-1">
                                                        {t('messengerConnector.routing.sessionLabel')}
                                                    </label>
                                                    <select
                                                        value={channel.bound_session_id || ''}
                                                        disabled={routingUpdating || sessionOptions.length === 0}
                                                        onChange={(e) => {
                                                            const value = e.target.value || null
                                                            void updateChannelRouting(
                                                                channel,
                                                                'session',
                                                                value,
                                                            )
                                                        }}
                                                        className="settings-select w-full text-xs"
                                                    >
                                                        {sessionOptions.length === 0 ? (
                                                            <option value="">{t('messengerConnector.routing.noSessions')}</option>
                                                        ) : (
                                                            <>
                                                                <option value="">{t('messengerConnector.routing.selectSession')}</option>
                                                                {sessionOptions.map((session) => (
                                                                    <option key={session.session_id} value={session.session_id}>
                                                                        {formatSessionOptionLabel(session)}
                                                                    </option>
                                                                ))}
                                                            </>
                                                        )}
                                                    </select>
                                                </div>
                                            )}
                                        </div>
                                    )}

                                    {isEditing && (
                                        <ToolAuthorizationEditor
                                            compact
                                            connector={{
                                                id: 'native-messenger',
                                                definition_id: 'native-messenger',
                                                connector_instance_id: channel.channel_id,
                                            }}
                                            connectorInstanceId={channel.channel_id}
                                        />
                                    )}
                                    {channel.webhook_url && (
                                        <div className="flex items-center gap-2 mt-1">
                                            <code className="text-[10px] text-ide-muted px-1.5 py-0.5 rounded font-mono truncate max-w-[200px]">
                                                {channel.webhook_url}
                                            </code>
                                            <button
                                                onClick={() => handleCopyWebhook(channel.webhook_url!)}
                                                className="text-ide-muted hover:text-ide-accent transition-colors"
                                                title={t('messengerConnector.actions.copyUrl')}
                                            >
                                                <Copy size={12} />
                                            </button>
                                        </div>
                                    )}
                                    {channel.manual_setup_required && (
                                        <div className="mt-2 rounded border border-amber-500/30 bg-amber-500/5 p-2 space-y-2">
                                            <p className="text-[10px] text-amber-500 font-medium">
                                                {t('messengerConnector.kakaoGuide.pendingTitle')}
                                            </p>
                                            <ol className="list-decimal list-inside text-[10px] text-ide-muted space-y-1">
                                                <li>{t('messengerConnector.kakaoGuide.pendingStep1')}</li>
                                                <li>{t('messengerConnector.kakaoGuide.pendingStep2')}</li>
                                                <li>{t('messengerConnector.kakaoGuide.pendingStep3')}</li>
                                            </ol>
                                            {channel.required_header_name && (
                                                <div className="flex items-center gap-2">
                                                    <code className="text-[10px] text-ide-muted font-mono">
                                                        {channel.required_header_name}
                                                    </code>
                                                    <button
                                                        onClick={() => handleCopyHeaderName(channel.required_header_name!)}
                                                        className="text-ide-muted hover:text-ide-accent transition-colors"
                                                        title={t('messengerConnector.actions.copyHeaderName')}
                                                    >
                                                        <Copy size={12} />
                                                    </button>
                                                </div>
                                            )}
                                            <button
                                                onClick={() => void handleConfirmManualSetup(channel.channel_id)}
                                                disabled={manualSetupConfirmingChannelId === channel.channel_id}
                                                className="btn-secondary px-2.5 py-1.5 text-[10px] disabled:opacity-50"
                                            >
                                                {manualSetupConfirmingChannelId === channel.channel_id
                                                    ? t('messengerConnector.actions.confirmingManualSetup')
                                                    : t('messengerConnector.actions.confirmManualSetup')}
                                            </button>
                                            <p className="text-[9px] text-ide-muted">
                                                {t('messengerConnector.kakaoGuide.attestationWarning')}
                                            </p>
                                        </div>
                                    )}
                                    {channel.manual_setup_confirmed && (
                                        <p className="mt-2 text-[9px] text-blue-500">
                                            {t('messengerConnector.kakaoGuide.confirmedWarning')}
                                        </p>
                                    )}
                                </div>
                                <div className="settings-row-actions flex items-center gap-1.5 ml-2">
                                    <button
                                        onClick={() => setEditingChannelId((prev) => (prev === channel.channel_id ? null : channel.channel_id))}
                                        className="text-[10px] px-2 py-1 rounded border border-ide-border text-ide-muted hover:text-ide-text hover:border-ide-muted transition-colors"
                                        title={t('common.edit')}
                                    >
                                        {isEditing ? t('common.close') : t('common.edit')}
                                    </button>
                                    <button
                                        onClick={() => handleDeleteChannel(channel.channel_id)}
                                        className="btn-icon-danger p-1.5 rounded hover:bg-red-500/10 text-ide-muted hover:text-red-500 transition-colors"
                                        title={t('messengerConnector.actions.deleteChannel')}
                                    >
                                        <Trash2 size={14} />
                                    </button>
                                </div>
                            </div>
                        )
                    })
                )}
            </div>

            {/* Add New Channel */}
            <div className="settings-group">
                <div className="settings-group-label flex items-center justify-between">
                    <span>
                        <Plus size={12} className="inline mr-1.5" />
                        {t('messengerConnector.add.title')}
                    </span>
                    {!showAddForm && (
                        <button
                            onClick={() => {
                                setIsChannelNameCustomized(false)
                                setShowAddForm(true)
                            }}
                            className="text-xs text-ide-accent hover:underline"
                        >
                            {t('messengerConnector.add.open')}
                        </button>
                    )}
                </div>

                {showAddForm && (
                    <div className="p-4 space-y-4 animate-in fade-in slide-in-from-top-2 duration-200">
                        {/* Platform Selection */}
                        <div>
                            <label className="block text-[10px] font-bold uppercase text-ide-muted mb-2">
                                {t('messengerConnector.add.platformLabel')}
                            </label>
                            {platformsLoading ? (
                                <div className="settings-empty">{t('messengerConnector.messages.platformMetadataLoading')}</div>
                            ) : platforms.length === 0 ? (
                                <div className="settings-empty">{t('messengerConnector.messages.platformMetadataLoadFailed')}</div>
                            ) : (
                                <div className="grid grid-cols-2 gap-2">
                                    {platforms.map((platform) => (
                                        <button
                                            key={platform.id}
                                            onClick={() => setNewChannel(prev => ({ ...prev, platform: platform.id, credentials: {} }))}
                                            className={clsx(
                                                'flex items-center gap-2 p-3 rounded-lg border transition-all text-sm',
                                                newChannel.platform === platform.id
                                                    ? 'border-ide-accent text-ide-accent'
                                                    : 'border-ide-border text-ide-text hover:border-ide-muted'
                                            )}
                                        >
                                            <span className="text-lg">{getPlatformIcon(platform.id)}</span>
                                            <span>{resolvePlatformName(platform.id, platform.name)}</span>
                                        </button>
                                    ))}
                                </div>
                            )}
                        </div>

                        {/* AI Instance Selection */}
                        {!focusedAIInstanceId && (
                            <div>
                                <label className="block text-[10px] font-bold uppercase text-ide-muted mb-2">
                                    {t('messengerConnector.add.aiLabel')}
                                </label>
                                <select
                                    value={newChannel.ai_instance_id}
                                    onChange={(e) => {
                                        const nextAiId = e.target.value
                                        const selectedAI = aiInstances.find((ai) => ai.ai_instance_id === nextAiId)
                                        const aiDefaultName = selectedAI?.name || ''
                                        setNewChannel((prev) => {
                                            const shouldAutoFillChannelName =
                                                !isChannelNameCustomized || !String(prev.channel_name || '').trim()
                                            return {
                                                ...prev,
                                                ai_instance_id: nextAiId,
                                                bound_session_id: '',
                                                channel_name: shouldAutoFillChannelName ? aiDefaultName : prev.channel_name,
                                            }
                                        })
                                    }}
                                    className="settings-select w-full"
                                >
                                    <option value="">{t('messengerConnector.add.aiPlaceholder')}</option>
                                    {aiInstances.map((ai) => (
                                        <option key={ai.ai_instance_id} value={ai.ai_instance_id}>
                                            {ai.name}
                                        </option>
                                    ))}
                                </select>
                            </div>
                        )}

                        <div>
                            <label className="block text-[10px] font-bold uppercase text-ide-muted mb-2">
                                {t('messengerConnector.routing.modeLabel')}
                            </label>
                            <select
                                value={newChannelSessionMode}
                                disabled={!newChannel.ai_instance_id}
                                onChange={(e) => {
                                    const nextMode = resolveSessionBindingMode(e.target.value)
                                    setNewChannel((prev) => ({
                                        ...prev,
                                        session_binding_mode: nextMode,
                                        bound_session_id: nextMode === 'session'
                                            ? (prev.bound_session_id || newChannelSessionOptions[0]?.session_id || '')
                                            : '',
                                    }))
                                }}
                                className="settings-select w-full"
                            >
                                <option value="auto">{t('messengerConnector.routing.modes.auto')}</option>
                                <option value="latest">{t('messengerConnector.routing.modes.latest')}</option>
                                <option value="session">{t('messengerConnector.routing.modes.session')}</option>
                            </select>
                        </div>

                        {newChannelSessionMode === 'session' && (
                            <div>
                                <label className="block text-[10px] font-bold uppercase text-ide-muted mb-2">
                                    {t('messengerConnector.routing.sessionLabel')}
                                </label>
                                <select
                                    value={newChannel.bound_session_id}
                                    disabled={!newChannel.ai_instance_id || newChannelSessionOptions.length === 0}
                                    onChange={(e) => {
                                        setNewChannel((prev) => ({
                                            ...prev,
                                            bound_session_id: e.target.value,
                                        }))
                                    }}
                                    className="settings-select w-full"
                                >
                                    {newChannelSessionOptions.length === 0 ? (
                                        <option value="">{t('messengerConnector.routing.noSessions')}</option>
                                    ) : (
                                        <>
                                            <option value="">{t('messengerConnector.routing.selectSession')}</option>
                                            {newChannelSessionOptions.map((session) => (
                                                <option key={session.session_id} value={session.session_id}>
                                                    {formatSessionOptionLabel(session)}
                                                </option>
                                            ))}
                                        </>
                                    )}
                                </select>
                            </div>
                        )}

                        {/* Channel Name (Optional) */}
                        <div>
                            <label className="block text-[10px] font-bold uppercase text-ide-muted mb-2">
                                {t('messengerConnector.add.channelNameLabel')}
                            </label>
                            <input
                                type="text"
                                value={newChannel.channel_name}
                                onChange={(e) => {
                                    setIsChannelNameCustomized(true)
                                    setNewChannel(prev => ({ ...prev, channel_name: e.target.value }))
                                }}
                                placeholder={t('messengerConnector.add.channelNamePlaceholder')}
                                className="settings-input w-full"
                            />
                        </div>

                        {/* Platform-specific Credentials */}
                        {(() => {
                            const selectedPlatform = platforms.find((p) => p.id === newChannel.platform)
                            const authFields = selectedPlatform?.auth_fields || []
                            const selectedCredentialMode = String(
                                newChannel.credentials.credential_mode
                                || authFields.find((f) => f.key === 'credential_mode')?.default
                                || 'manual'
                            ).toLowerCase()

                            const selectedConnectionMode = String(
                                newChannel.credentials.connection_mode
                                || authFields.find((f) => f.key === 'connection_mode')?.default
                                || ''
                            ).toLowerCase()
                            const visibleAuthFields = authFields.filter((field) => {
                                const modeRequirements = Array.isArray(field.required_in_connection_modes)
                                    ? field.required_in_connection_modes
                                        .map((mode) => String(mode || '').trim().toLowerCase())
                                        .filter(Boolean)
                                    : []
                                return modeRequirements.length === 0
                                    || modeRequirements.includes('*')
                                    || modeRequirements.includes(selectedConnectionMode)
                            })

                            return visibleAuthFields.map((field) => {
                                const hasSmartEnvCandidates = Array.isArray(field.env_candidates) && field.env_candidates.length > 0
                                const isSmartCredentialField =
                                    selectedCredentialMode === 'smart'
                                    && field.key !== 'credential_mode'
                                    && field.key !== 'connection_mode'
                                    && hasSmartEnvCandidates
                                const primaryEnvRef = hasSmartEnvCandidates ? `\${env.${field.env_candidates?.[0]}}` : ''

                                return (
                                    <div key={field.key}>
                                        <label className="block text-[10px] font-bold uppercase text-ide-muted mb-2">
                                            {resolveFieldLabel(field.key, field.label)}
                                        </label>
                                        {isSmartCredentialField ? (
                                            <div className="space-y-1">
                                                <input
                                                    type="text"
                                                    value={primaryEnvRef}
                                                    readOnly
                                                    disabled
                                                    className="settings-input w-full font-mono opacity-70 cursor-not-allowed"
                                                />
                                                <p className="text-[10px] text-ide-muted">
                                                    {t('messengerConnector.hints.smartAutoFromEnv')}
                                                </p>
                                            </div>
                                        ) : field.type === 'select' ? (
                                            <select
                                                value={newChannel.credentials[field.key] || field.default || ''}
                                                onChange={(e) => setNewChannel(prev => ({
                                                    ...prev,
                                                    credentials: { ...prev.credentials, [field.key]: e.target.value }
                                                }))}
                                                className="settings-select w-full"
                                            >
                                                {field.options?.map((opt) => (
                                                    <option key={opt.value} value={opt.value}>
                                                        {resolveOptionLabel(opt.value, opt.label)}
                                                    </option>
                                                ))}
                                            </select>
                                        ) : (
                                            <input
                                                type={field.type || (field.secret ? 'password' : 'text')}
                                                value={newChannel.credentials[field.key] || field.default || ''}
                                                onChange={(e) => setNewChannel(prev => ({
                                                    ...prev,
                                                    credentials: { ...prev.credentials, [field.key]: e.target.value }
                                                }))}
                                                placeholder={resolveFieldPlaceholder(field.key, field.placeholder)}
                                                minLength={field.min_length}
                                                className="settings-input w-full font-mono"
                                            />
                                        )}
                                        {newChannel.platform === 'kakao_channel'
                                            && field.key === 'webhook_secret'
                                            && !isSmartCredentialField && (
                                                <button
                                                    type="button"
                                                    onClick={() => void handleGenerateKakaoSecret()}
                                                    className="btn-secondary mt-2 px-2.5 py-1.5 text-[10px]"
                                                >
                                                    {t('messengerConnector.actions.generateSecret')}
                                                </button>
                                            )}
                                        {hasSmartEnvCandidates && (
                                            <p className="mt-1 text-[10px] text-ide-muted">
                                                {t('messengerConnector.hints.smartEnvCandidates')}: {(field.env_candidates || []).join(', ')}
                                            </p>
                                        )}
                                    </div>
                                )
                            })
                        })()}

                        {/* Platform Notes */}
                        {(() => {
                            const selectedPlatform = platforms.find(p => p.id === newChannel.platform)
                            if (!selectedPlatform) return null

                            return (
                                <div className="text-xs text-ide-muted p-3 rounded-lg space-y-2">
                                    {selectedPlatform.notes && (
                                        <p className="text-[11px]">{selectedPlatform.notes}</p>
                                    )}
                                    {newChannel.platform === 'telegram' && (
                                        <>
                                            <p className="font-medium flex items-center gap-1">
                                                <ExternalLink size={12} />
                                                {t('messengerConnector.telegramGuide.title')}:
                                            </p>
                                            <ol className="list-decimal list-inside space-y-0.5 text-[11px]">
                                                <li>{t('messengerConnector.telegramGuide.step1')}</li>
                                                <li>{t('messengerConnector.telegramGuide.step2')}</li>
                                                <li>{t('messengerConnector.telegramGuide.step3')}</li>
                                            </ol>
                                        </>
                                    )}

                                    {newChannel.platform === 'discord' && (
                                        <>
                                            <p className="font-medium flex items-center gap-1">
                                                <ExternalLink size={12} />
                                                {t('messengerConnector.discordGuide.title')}:
                                            </p>
                                            <ol className="list-decimal list-inside space-y-0.5 text-[11px]">
                                                <li>{t('messengerConnector.discordGuide.step1')}</li>
                                                <li>{t('messengerConnector.discordGuide.step2')}</li>
                                                <li>{t('messengerConnector.discordGuide.step3')}</li>
                                                <li>{t('messengerConnector.discordGuide.step4')}</li>
                                            </ol>
                                        </>
                                    )}
                                    {newChannel.platform === 'kakao_channel' && (
                                        <>
                                            <p className="font-medium flex items-center gap-1">
                                                <ExternalLink size={12} />
                                                {t('messengerConnector.kakaoGuide.title')}:
                                            </p>
                                            <ol className="list-decimal list-inside space-y-0.5 text-[11px]">
                                                <li>{t('messengerConnector.kakaoGuide.step1')}</li>
                                                <li>{t('messengerConnector.kakaoGuide.step2')}</li>
                                                <li>{t('messengerConnector.kakaoGuide.step3')}</li>
                                                <li>{t('messengerConnector.kakaoGuide.step4')}</li>
                                            </ol>
                                        </>
                                    )}
                                </div>
                            )
                        })()}

                        {/* Actions */}
                        <div className="flex justify-end gap-2 pt-2 border-t border-ide-border">
                            <button
                                onClick={() => {
                                    setIsChannelNameCustomized(false)
                                    setShowAddForm(false)
                                }}
                                className="btn-secondary px-4 py-2 text-xs"
                            >
                                {t('messengerConnector.add.cancel')}
                            </button>
                            <button
                                onClick={handleCreateChannel}
                                disabled={saving || platformsLoading || platforms.length === 0 || !newChannel.platform || !newChannel.ai_instance_id}
                                className="btn-primary px-4 py-2 text-xs flex items-center gap-2"
                            >
                                {saving ? (
                                    <>
                                        <Loader2 size={14} className="animate-spin" />
                                        {t('messengerConnector.add.creating')}
                                    </>
                                ) : (
                                    <>
                                        <LinkIcon size={14} />
                                        {t('messengerConnector.add.create')}
                                    </>
                                )}
                            </button>
                        </div>
                    </div>
                )}
            </div>

            {/* Info */}
            <div className="mt-4 p-3 rounded-lg border border-ide-border">
                <p className="text-xs text-ide-muted">
                    <span className="font-medium text-ide-text">{t('messengerConnector.info.title')}</span> {t('messengerConnector.info.description')}
                </p>
                <p className="text-[11px] text-amber-500 mt-2">
                    {t('messengerConnector.hitlApprovalWarning')}
                </p>
            </div>
        </div>
    )
}

export default MessengerConnectorPanel

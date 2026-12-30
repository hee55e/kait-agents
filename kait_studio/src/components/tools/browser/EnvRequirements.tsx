import { useState, useEffect, useMemo } from 'react'
import { Check, AlertTriangle, Plus, Key, Loader2, Eye, EyeOff } from 'lucide-react'
import useEnvStore from '../../../stores/envStore'
import clsx from 'clsx'
// import { toast } from 'sonner' // Sonner not available yet

export interface EnvRequirementOption {
    id: string
    label: string
    description?: string
    envKeys: string[]
    match?: 'all' | 'any'
}

interface EnvRequirementsProps {
    envKeys: string[]
    options?: EnvRequirementOption[]
    onUpdate?: () => void
}

export default function EnvRequirements({ envKeys, options, onUpdate }: EnvRequirementsProps) {
    const { envVars, loadEnvVars, addEnvVar, checkEnvVarExists, isLoading } = useEnvStore()
    const normalizedEnvKeys = Array.isArray(envKeys) ? envKeys : []
    const configuredOptions = useMemo(() => (
        (options && options.length > 0
            ? options
            : [{ id: 'default', label: 'Environment Variables', envKeys: normalizedEnvKeys, match: 'all' as const }])
            .map((option) => ({
                ...option,
                match: option.match || 'all',
                envKeys: (option.envKeys || []).filter(Boolean),
            }))
    ), [normalizedEnvKeys, options])
    const [selectedOptionId, setSelectedOptionId] = useState<string>(configuredOptions[0]?.id || 'default')
    const [addingKey, setAddingKey] = useState<string | null>(null)
    const [newValue, setNewValue] = useState('')
    const [isSubmitting, setIsSubmitting] = useState(false)
    const [showValue, setShowValue] = useState(false)

    // 컴포넌트 마운트 시 최신 환경변수 강제 로드 (동기화 보장)
    useEffect(() => {
        loadEnvVars(true)
    }, [loadEnvVars])

    useEffect(() => {
        const selectedStillExists = configuredOptions.some((option) => option.id === selectedOptionId)
        if (!selectedStillExists) {
            setSelectedOptionId(configuredOptions[0]?.id || 'default')
            return
        }

        const preferredConfigured = configuredOptions.find((option) => {
            if ((option.match || 'all') === 'any') {
                return option.envKeys.some((key) => checkEnvVarExists(key))
            }
            return option.envKeys.every((key) => checkEnvVarExists(key))
        })
        if (preferredConfigured && preferredConfigured.id !== selectedOptionId) {
            setSelectedOptionId(preferredConfigured.id)
        }
    }, [checkEnvVarExists, configuredOptions, selectedOptionId])

    const activeOption = configuredOptions.find((option) => option.id === selectedOptionId) || configuredOptions[0]
    const activeEnvKeys = activeOption?.envKeys || normalizedEnvKeys

    if (normalizedEnvKeys.length === 0) return null

    if (isLoading && envVars.length === 0) {
        return (
            <div className="space-y-3">
                <h4 className="text-xs font-bold text-ide-muted uppercase tracking-wider flex items-center gap-2">
                    <Key size={12} />
                    Environment Variables
                </h4>
                <div className="animate-pulse space-y-2">
                    <div className="h-10 rounded-lg border border-ide-border/50" />
                </div>
            </div>
        )
    }

    const handleAdd = async () => {
        if (!addingKey || !newValue.trim()) return

        setIsSubmitting(true)
        try {
            await addEnvVar(addingKey, newValue, 'tools', `Required by tool`, true)
            setAddingKey(null)
            setNewValue('')
            if (onUpdate) onUpdate()
        } catch (error) {
            // Error is handled in store but we can show toast here
            alert('Failed to save environment variable.')
        } finally {
            setIsSubmitting(false)
        }
    }

    return (
        <div className="space-y-3">
            <h4 className="text-xs font-bold text-ide-muted uppercase tracking-wider flex items-center gap-2">
                <Key size={12} />
                Environment Variables
            </h4>

            {configuredOptions.length > 1 && (
                <div className="space-y-2">
                    <p className="text-[11px] text-ide-muted">Choose which credential source you want to activate for this tool.</p>
                    <div className="flex flex-wrap gap-2">
                        {configuredOptions.map((option) => {
                            const matchMode = option.match || 'all'
                            const isConfigured = matchMode === 'any'
                                ? option.envKeys.some((key) => checkEnvVarExists(key))
                                : option.envKeys.every((key) => checkEnvVarExists(key))
                            const isActive = option.id === selectedOptionId
                            return (
                                <button
                                    key={option.id}
                                    type="button"
                                    onClick={() => setSelectedOptionId(option.id)}
                                    className={clsx(
                                        'rounded-lg border px-3 py-2 text-left transition-colors',
                                        isActive
                                            ? 'border-ide-accent text-ide-text'
                                            : 'border-ide-border hover:bg-ide-hover',
                                    )}
                                >
                                    <div className="flex items-center gap-2">
                                        <span className="text-xs font-semibold">{option.label}</span>
                                        <span className={clsx(
                                            'rounded-full px-2 py-0.5 text-[10px] font-medium',
                                            isConfigured
                                                ? 'text-ide-success'
                                                : 'text-ide-error'
                                        )}>
                                            {isConfigured ? 'Configured' : 'Missing'}
                                        </span>
                                    </div>
                                    {option.description && (
                                        <p className="mt-1 text-[11px] text-ide-muted">{option.description}</p>
                                    )}
                                </button>
                            )
                        })}
                    </div>
                </div>
            )}

            <div className="space-y-2">
                {activeEnvKeys.map(key => {
                    // 이미 Settings되어 있는지 Confirm (현재 로드된 envVars 기준)
                    // envVars가 아직 로딩중이면 보수적으로 처리하지 않고 기존 상태 보여줌
                    const isConfigured = checkEnvVarExists(key)
                    const isAdding = addingKey === key

                    return (
                        <div
                            key={key}
                            className={clsx(
                                "p-3 rounded-lg border text-sm transition-colors",
                                isConfigured
                                    ? "border-ide-border"
                                    : "bg-red-500/5 border-red-500/20"
                            )}
                        >
                            <div className="flex items-center justify-between mb-1">
                                <span className="font-mono font-medium text-ide-text select-all">{key}</span>
                                {isConfigured ? (
                                    <span className="flex items-center gap-1 text-xs text-ide-success font-medium px-2 py-0.5 rounded-full">
                                        <Check size={10} strokeWidth={3} />
                                        Configured
                                    </span>
                                ) : (
                                    <span className="flex items-center gap-1 text-xs text-ide-error font-medium px-2 py-0.5 rounded-full">
                                        <AlertTriangle size={10} strokeWidth={3} />
                                        Missing
                                    </span>
                                )}
                            </div>

                            {!isConfigured && !isAdding && (
                                <button
                                    onClick={() => setAddingKey(key)}
                                    disabled={isLoading}
                                    className="mt-2 w-full flex items-center justify-center gap-1.5 py-1.5 text-xs bg-ide-elevated hover:bg-ide-hover border border-ide-border rounded-md text-ide-text font-medium transition-colors"
                                >
                                    <Plus size={12} />
                                    Configure Variable
                                </button>
                            )}

                            {isAdding && (
                                <div className="mt-2 space-y-2 animate-in fade-in slide-in-from-top-1">
                                    <div className="relative">
                                        <input
                                            type={showValue ? "text" : "password"}
                                            value={newValue}
                                            onChange={(e) => setNewValue(e.target.value)}
                                            placeholder={`Enter value for ${key}`}
                                            className="w-full h-8 pl-3 pr-8 text-xs bg-ide-bg border border-ide-border rounded focus:border-ide-accent focus:ring-1 focus:ring-ide-accent focus:outline-none placeholder:text-ide-muted font-mono"
                                            autoFocus
                                            onKeyDown={(e) => {
                                                if (e.key === 'Enter') handleAdd()
                                                if (e.key === 'Escape') {
                                                    setAddingKey(null)
                                                    setNewValue('')
                                                }
                                            }}
                                        />
                                        <button
                                            type="button"
                                            onClick={() => setShowValue(!showValue)}
                                            className="absolute right-2 top-1/2 -translate-y-1/2 text-ide-muted hover:text-ide-text"
                                        >
                                            {showValue ? <EyeOff size={12} /> : <Eye size={12} />}
                                        </button>
                                    </div>
                                    <div className="flex items-center gap-2">
                                        <button
                                            onClick={handleAdd}
                                            disabled={!newValue.trim() || isSubmitting}
                                            className="flex-1 py-1.5 text-xs bg-ide-accent text-white rounded font-medium disabled:opacity-50 flex items-center justify-center gap-1"
                                        >
                                            {isSubmitting ? <Loader2 size={12} className="animate-spin" /> : 'Save'}
                                        </button>
                                        <button
                                            onClick={() => {
                                                setAddingKey(null)
                                                setNewValue('')
                                            }}
                                            className="px-3 py-1.5 text-xs bg-ide-elevated hover:bg-ide-hover border border-ide-border text-ide-text rounded"
                                        >
                                            Cancel
                                        </button>
                                    </div>
                                </div>
                            )}
                        </div>
                    )
                })}
            </div>
        </div>
    )
}

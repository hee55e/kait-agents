import React, { useState, useCallback, ChangeEvent } from 'react'
import { Play, Loader2 } from 'lucide-react'
import useExecutionStore from '../../stores/executionStore'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import { shallow } from 'zustand/shallow'
import { useTranslation } from '../../locales'

const GraphRunPanel: React.FC = () => {
    const { t } = useTranslation()
    // Execution Store
    const { 
        show, 
        running, 
        runOutput, 
        setShowRunPanel, 
        runGraph 
    } = useExecutionStore(state => ({
        show: state.showRunPanel,
        running: state.running,
        runOutput: state.runOutput,
        setShowRunPanel: state.setShowRunPanel,
        runGraph: state.runGraph
    }), shallow)

    // Graph Store (for export)
    const exportGraph = useGraphStoreContext(state => state.exportGraph)

    const [testInput, setTestInput] = useState('')

    const handleRunClick = useCallback(async () => {
        const pipeline = exportGraph()
        await runGraph(pipeline, testInput)
    }, [runGraph, exportGraph, testInput])

    const handleClose = useCallback(() => {
        setShowRunPanel(false)
    }, [setShowRunPanel])

    if (!show) return null

    return (
        <div className="panel p-4 w-96">
            <div className="flex justify-between items-center mb-3">
                    <h3 className="text-sm font-medium text-ide-text">{t('processorEditor.systemOne.run.title')}</h3>
                    <button
                        aria-label={t('common.close')}
                        onClick={handleClose}
                        className="text-ide-muted hover:text-ide-text"
                    >
                        ✕
                    </button>
                </div>

                {/* Input */}
                <div className="mb-3">
                    <label className="text-xs text-ide-muted block mb-1">{t('processorEditor.systemOne.run.input')}</label>
                    <textarea
                        aria-label={t('processorEditor.systemOne.run.input')}
                        value={testInput}
                        onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setTestInput(e.target.value)}
                        placeholder={t('processorEditor.systemOne.run.placeholder')}
                        className="input w-full h-20 resize-none"
                        disabled={running}
                    />
                </div>

                {/* Execute Button */}
                <button
                    onClick={handleRunClick}
                    disabled={running || !testInput.trim()}
                    className="btn-success w-full mb-3"
                >
                    {running ? (
                        <>
                            <Loader2 size={14} className="animate-spin" />
                            {t('processorEditor.systemOne.run.running')}
                        </>
                    ) : (
                        <>
                            <Play size={14} />
                            {t('processorEditor.systemOne.run.start')}
                        </>
                    )}
                </button>

                {/* Result */}
                {runOutput && (
                    <div className="border-t border-ide-border pt-3">
                        <label className="text-xs text-ide-muted block mb-1">
                            {t('processorEditor.systemOne.run.output')}
                            {runOutput.processing_time_ms && (
                                <span className="ml-2 text-ide-accent">
                                    ({runOutput.processing_time_ms.toFixed(0)}ms)
                                </span>
                            )}
                        </label>
                        {runOutput.error ? (
                            <div className="text-xs text-red-400 bg-red-400/10 p-2 rounded">
                                {runOutput.error}
                            </div>
                        ) : (
                            <div className="text-xs text-ide-text p-2 rounded max-h-40 overflow-auto whitespace-pre-wrap">
                                {runOutput.output == null || runOutput.output === ''
                                    ? t('processorEditor.systemOne.run.empty')
                                    : typeof runOutput.output === 'string' ? runOutput.output : JSON.stringify(runOutput.output, null, 2)}
                                {!runOutput.complete && (
                                    <span className="animate-pulse">▊</span>
                                )}
                            </div>
                        )}
                    </div>
                )}
        </div>
    )
}

export default React.memo(GraphRunPanel)


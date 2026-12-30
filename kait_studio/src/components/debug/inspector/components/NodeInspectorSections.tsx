import { AlertTriangle, ArrowDown, ArrowUp, Brain, Hand, Sparkles } from 'lucide-react'
import DataViewer from './DataViewer'
import InspectorSection from './InspectorSection'
import type {
  CognitiveState,
  ExpandedSections,
  InspectorSectionKey,
  TraceNode,
  TraceNodeChild,
  TraceNodeMetadata,
} from '../model/types'

interface NodeInspectorSectionsProps {
  node: TraceNode
  expandedSections: ExpandedSections
  onToggleSection: (section: InspectorSectionKey) => void
}

export default function NodeInspectorSections({
  node,
  expandedSections,
  onToggleSection,
}: NodeInspectorSectionsProps) {
  return (
    <>
      <InspectorSection
        title="Input"
        icon={ArrowDown}
        expanded={expandedSections.input}
        onToggle={() => onToggleSection('input')}
        color="debug-section-icon--input"
      >
        <DataViewer data={node.input} />
      </InspectorSection>

      {((node.output !== undefined && node.output !== null) || node.type !== 'tool' || !node.error) && (
        <InspectorSection
          title="Output"
          icon={ArrowUp}
          expanded={expandedSections.output}
          onToggle={() => onToggleSection('output')}
          color="debug-section-icon--output"
        >
          <DataViewer data={node.output} />
        </InspectorSection>
      )}

      {node.children && node.children.length > 0 && (
        <ThinkingSection
          children={node.children}
          expanded={expandedSections.thinking}
          onToggle={() => onToggleSection('thinking')}
        />
      )}

      {node.cognitiveState && (
        <CognitiveSection
          state={node.cognitiveState}
          expanded={expandedSections.cognitive}
          onToggle={() => onToggleSection('cognitive')}
        />
      )}

      {node.metadata && Object.keys(node.metadata).length > 0 && (
        <InspectorSection
          title="Metadata"
          expanded={expandedSections.metadata}
          onToggle={() => onToggleSection('metadata')}
        >
          <DataViewer data={node.metadata} />
        </InspectorSection>
      )}

      {node.awaitingInput && <HitlSection metadata={node.metadata} />}

      {node.error && (
        <ErrorSection
          error={node.error}
          expanded={expandedSections.error}
          onToggle={() => onToggleSection('error')}
        />
      )}
    </>
  )
}

interface ThinkingSectionProps {
  children: TraceNodeChild[]
  expanded: boolean
  onToggle: () => void
}

function ThinkingSection({ children, expanded, onToggle }: ThinkingSectionProps) {
  return (
    <InspectorSection
      title="Thinking"
      icon={Brain}
      expanded={expanded}
      onToggle={onToggle}
      color="debug-section-icon--thinking"
    >
      <div className="space-y-2">
        {children.map((child, idx) => (
          <div key={child.id || idx} className="debug-thinking-block">
            <span className="debug-thinking-label">
              {child.type === 'thinking' ? 'Reasoning' : child.type}
            </span>
            <pre className="debug-thinking-content">
              {child.content}
            </pre>
          </div>
        ))}
      </div>
    </InspectorSection>
  )
}

interface CognitiveSectionProps {
  state: CognitiveState
  expanded: boolean
  onToggle: () => void
}

function CognitiveSection({ state, expanded, onToggle }: CognitiveSectionProps) {
  return (
    <InspectorSection
      title="Cognitive State"
      icon={Sparkles}
      expanded={expanded}
      onToggle={onToggle}
      color="debug-section-icon--cognitive"
    >
      <div className="debug-cognitive">
        {state.primary_intent && (
          <div className="debug-cognitive-row">
            <span className="debug-cognitive-label">Intent:</span>
            <span className="debug-cognitive-value">{state.primary_intent}</span>
          </div>
        )}
        {state.confidence !== undefined && (
          <div className="debug-cognitive-row">
            <span className="debug-cognitive-label">Confidence:</span>
            <span className="debug-cognitive-value">{(state.confidence * 100).toFixed(0)}%</span>
          </div>
        )}
        {(state.history_stretching_factor ?? 0) > 1 && (
          <div className="debug-cognitive-row">
            <span className="debug-cognitive-label">History Stretch:</span>
            <span className="debug-cognitive-value--blue">×{state.history_stretching_factor?.toFixed(1)}</span>
          </div>
        )}
        {state.primed_tools && state.primed_tools.length > 0 && (
          <div>
            <span className="debug-cognitive-label">Primed Tools:</span>
            <div className="debug-cognitive-tags">
              {state.primed_tools.map((tool, i) => (
                <span key={i} className="debug-cognitive-tag">
                  {tool}
                </span>
              ))}
            </div>
          </div>
        )}
        {state.temporal_keywords && state.temporal_keywords.length > 0 && (
          <div>
            <span className="debug-cognitive-label">Temporal Keywords:</span>
            <div className="debug-cognitive-tags">
              {state.temporal_keywords.map((keyword, i) => (
                <span key={i} className="debug-cognitive-tag debug-cognitive-tag--blue">
                  {keyword}
                </span>
              ))}
            </div>
          </div>
        )}
      </div>
    </InspectorSection>
  )
}

interface HitlSectionProps {
  metadata?: TraceNodeMetadata
}

function HitlSection({ metadata }: HitlSectionProps) {
  return (
    <div className="debug-hitl-box">
      <h4 className="debug-hitl-title">
        <Hand size={12} />
        Awaiting User Input
      </h4>
      <div className="debug-hitl-content">
        {metadata?.prompt && (
          <div>
            <span className="debug-hitl-label">Prompt: </span>
            <span className="debug-hitl-value">{metadata.prompt}</span>
          </div>
        )}
        {metadata?.input_type && (
          <div>
            <span className="debug-hitl-label">Type: </span>
            <span className="debug-hitl-value">{metadata.input_type}</span>
          </div>
        )}
        {metadata?.choices && metadata.choices.length > 0 && (
          <div>
            <span className="debug-hitl-label">Choices: </span>
            <div className="mt-1 space-y-1">
              {metadata.choices.map((choice, idx) => (
                <div key={idx} className="debug-hitl-choice">
                  {choice}
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

interface ErrorSectionProps {
  error: TraceNode['error']
  expanded: boolean
  onToggle: () => void
}

function ErrorSection({ error, expanded, onToggle }: ErrorSectionProps) {
  return (
    <InspectorSection
      title={typeof error === 'object' && error.errorType ? error.errorType : 'Error'}
      icon={AlertTriangle}
      expanded={expanded}
      onToggle={onToggle}
      color="debug-section-icon--error"
    >
      <div className="debug-error-box">
        <div className="debug-error-message">
          {typeof error === 'string'
            ? error
            : error?.message || 'An error occurred'}
        </div>
        {typeof error === 'object' && error?.nodeId && (
          <div className="debug-error-node">
            Node: <code>{error.nodeId}</code>
          </div>
        )}
        {typeof error === 'object' && error?.traceback && (
          <details className="debug-error-traceback">
            <summary>
              Traceback
            </summary>
            <pre>
              {error.traceback}
            </pre>
          </details>
        )}
      </div>
    </InspectorSection>
  )
}

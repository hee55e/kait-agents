import { Panel, PanelContent } from '../ui/Panel'

export interface ChatPanelOpeningFrameProps {
  dockSide?: 'left' | 'right'
  embeddedInTabbedPanel?: boolean
}

export default function ChatPanelOpeningFrame({
  dockSide = 'right',
  embeddedInTabbedPanel = false,
}: ChatPanelOpeningFrameProps) {
  const rootClassName = embeddedInTabbedPanel
    ? 'chat-panel-root chat-panel-root--tabbed chat-panel-root--opening chat-material-surface chat-material-surface--panel'
    : 'chat-panel-root chat-panel-root--opening chat-material-surface chat-material-surface--panel'

  return (
    <Panel
      variant={dockSide === 'left' ? 'surface-left' : 'surface-right'}
      className={rootClassName}
    >
      <PanelContent className="chat-panel-opening-placeholder" aria-hidden="true">
        <div className="chat-panel-opening-skeleton" />
        <div className="chat-panel-opening-line chat-panel-opening-line--wide" />
        <div className="chat-panel-opening-line" />
        <div className="chat-panel-opening-line chat-panel-opening-line--short" />
      </PanelContent>
    </Panel>
  )
}

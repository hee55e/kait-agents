import { useCallback, useEffect, useMemo, useState } from 'react'
import { ChevronRight, Sparkles } from 'lucide-react'

import BrowserAuthChatFixture from './BrowserAuthChatFixture'
import { translate, type TranslationKey } from '../locales'
import MarkdownRenderer from '../components/common/MarkdownRenderer'
import { ensureMarkdownThemeContractStyle } from '../components/common/markdown/markdownThemeContract'
import SessionCollaborationPanelView from '../components/sidebar/aiSessions/SessionCollaborationPanelView'
import AIIdentityAvatar from '../components/ui/AIIdentityAvatar'
import { ToolPolicyRenderScope } from '../components/chat/ToolPolicyRenderScope'
import UiSurface from '../components/common/markdown/surfaces/UiSurface'
import { ToolCallSegmentHeader } from '../components/chat/blocks/tool_call/ToolCallSegmentHeader'
import { resolveToolCallSegmentChrome } from '../components/chat/blocks/tool_call/segmentModes'
import {
  VISUAL_LAB_FIXTURES,
  type VisualLabFixture,
  type VisualLabFixtureId,
} from './fixtureRegistry'

interface VisualLabAppProps {
  fixture: VisualLabFixture
}

const sessionRows = Array.from({ length: 30 }, (_, index) => ({
  id: `visual-lab-session-row-${index + 1}`,
  title: index === 0 ? 'HITL architecture review' : `Archived Studio session ${index + 1}`,
  meta: index === 0 ? 'Active fixture session' : `Session ${String(index + 1).padStart(2, '0')}`,
}))

function buildFixtureHref(id: VisualLabFixtureId): string {
  return `/visual-lab.html?fixture=${encodeURIComponent(id)}`
}

const avatarSizeSamples = [12, 14, 24, 32, 40, 48, 64] as const


const sidebarTreeProfileImageFixture = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAABgAAAAYCAYAAADgdz34AAAAXklEQVR42mM4X5Pyn5aYYdSCwWnB/x/vsIohY2L04PUBTAO6wdgswmU4wSDC5Vpi5Qn6gJBmYtQRDCJiMMkWEOt6YtSPWkCeBTSPZLokU7pkNJoVFXQp7EYrnOFjAQDGq1ozZe4Z4QAAAABJRU5ErkJggg=='


function AIIdentityAvatarSurfaceSamples() {
  return (
    <section className="mt-6" data-testid="ai-identity-surface-fixture">
      <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-ide-muted">Production surface wrappers</p>
      <div className="mt-4 grid grid-cols-6 gap-3 rounded-[18px] border border-ide-border/70 bg-ide-bg/60 p-4">
        <div className="flex flex-col items-center gap-2">
          <div className="relative h-8 w-8 shrink-0 overflow-visible">
            <div className="flex h-full w-full items-center justify-center overflow-hidden rounded-full border bg-ide-bg" data-testid="visual-lab-surface-header">
              <AIIdentityAvatar aiInstanceId="visual-lab-header" decorative size={32} state="streaming" testId="visual-lab-surface-avatar-header" />
            </div>
            <span className="absolute bottom-0 right-0 z-10 h-2.5 w-2.5 rounded-full border border-ide-bg/70 bg-sky-400" />
          </div>
          <span className="text-[9px] text-ide-muted">Header</span>
        </div>

        <div className="flex flex-col items-center gap-2">
          <button type="button" className="activity-rail-button activity-rail-avatar-button relative" data-testid="visual-lab-surface-activity" aria-label="Activity subscription">
            <AIIdentityAvatar aiInstanceId="visual-lab-activity" alt="Activity AI" size={32} state="streaming" imageShape="rounded" testId="visual-lab-surface-avatar-activity" />
            <span className="absolute bottom-0 right-0 h-2.5 w-2.5 rounded-full bg-sky-400 ring-2 ring-ide-bg" />
          </button>
          <span className="text-[9px] text-ide-muted">Activity</span>
        </div>

        <div className="flex flex-col items-center gap-2">
          <div className="relative h-10 w-10 shrink-0 overflow-hidden rounded-2xl border border-ide-border/70" data-testid="visual-lab-surface-menu">
            <AIIdentityAvatar aiInstanceId="visual-lab-menu" decorative size={40} state="streaming" imageShape="rounded" testId="visual-lab-surface-avatar-menu" />
            <span className="absolute right-1 top-1 h-2 w-2 animate-pulse rounded-full bg-ide-accent ring-2 ring-ide-bg" />
          </div>
          <span className="text-[9px] text-ide-muted">Menu</span>
        </div>

        <div className="flex flex-col items-center gap-2">
          <span className="sidebar-favorite-avatar" data-testid="visual-lab-surface-favorite" aria-hidden="true">
            <AIIdentityAvatar aiInstanceId="visual-lab-favorite" decorative size={32} imageShape="rounded" testId="visual-lab-surface-avatar-favorite" />
          </span>
          <span className="text-[9px] text-ide-muted">Favorite</span>
        </div>

        <div className="flex flex-col items-center gap-2">
          <div className="ai-instance-tree-item flex h-8 items-center gap-1" data-testid="visual-lab-surface-ai-tree">
            <span className="sidebar-ai-avatar" data-testid="visual-lab-surface-ai-tree-image-wrapper">
              <AIIdentityAvatar
                aiInstanceId="visual-lab-ai-tree-image"
                profileImageUrl={sidebarTreeProfileImageFixture}
                alt="AI tree profile image"
                size={24}
                imageShape="rounded"
                testId="visual-lab-surface-avatar-ai-tree-image"
              />
            </span>
            <span className="sidebar-ai-avatar" data-testid="visual-lab-surface-ai-tree-fallback-wrapper">
              <AIIdentityAvatar
                aiInstanceId="visual-lab-ai-tree-fallback"
                alt="AI tree Soft Shell"
                size={24}
                imageShape="rounded"
                testId="visual-lab-surface-avatar-ai-tree-fallback"
              />
            </span>
          </div>
          <span className="text-[9px] text-ide-muted">AI tree 24</span>
        </div>

        <div className="flex flex-col items-center gap-2">
          <div className="canvas-entity-collapsed" data-size-mode="tight" data-testid="visual-lab-surface-canvas" style={{ width: 52, height: 48 }}>
            <div className="canvas-entity-collapsed-toolbar">
              <div className="canvas-entity-collapsed-toolbar-group canvas-entity-collapsed-toolbar-group--start">
                <button type="button" className="canvas-entity-expand-btn" aria-label="Expand fixture AI node">+</button>
              </div>
              <div className="canvas-entity-collapsed-toolbar-group canvas-entity-collapsed-toolbar-group--end">
                <button type="button" className="canvas-entity-close-btn" aria-label="Close fixture AI node">x</button>
              </div>
            </div>
            <AIIdentityAvatar
              aiInstanceId="visual-lab-canvas"
              alt="Canvas AI"
              size={40}
              state="streaming"
              imageShape="rounded"
              className="canvas-entity-avatar scale-[1.03] ring-2 ring-sky-400"
              testId="visual-lab-surface-avatar-canvas"
            />
            <span className="absolute bottom-1 right-7 h-2.5 w-2.5 scale-110 animate-pulse rounded-full bg-sky-400 ring-2 ring-ide-bg" />
          </div>
          <span className="text-[9px] text-ide-muted">Canvas 52×48</span>
        </div>
      </div>
    </section>
  )
}

function AIIdentityAvatarFixture() {
  return (
    <div className="h-full overflow-y-auto p-6" data-testid="ai-identity-avatar-fixture">
      <section>
        <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-ide-muted">Optical sizes</p>
        <div className="mt-4 grid grid-cols-7 gap-4 rounded-[18px] border border-ide-border/70 bg-ide-bg/60 p-5">
          {avatarSizeSamples.map((size) => (
            <div key={size} className="flex min-w-0 flex-col items-center gap-3 text-center">
              <div className="flex h-20 items-center justify-center">
                <AIIdentityAvatar
                  aiInstanceId={`visual-lab-avatar-${size}`}
                  alt={`${size}px Soft Shell`}
                  size={size}
                  testId={`visual-lab-avatar-${size}`}
                />
              </div>
              <span className="text-[10px] font-medium text-ide-muted">{size}px</span>
            </div>
          ))}
        </div>
      </section>

      <section className="mt-6">
        <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-ide-muted">State ownership</p>
        <div className="mt-4 grid grid-cols-4 gap-4">
          <div className="rounded-[18px] border border-ide-border/70 bg-ide-bg/60 p-4 text-center">
            <AIIdentityAvatar aiInstanceId="visual-lab-idle" alt="Idle Soft Shell" size={48} testId="visual-lab-avatar-idle" />
            <p className="mt-3 text-[10px] font-medium text-ide-muted">Idle</p>
          </div>
          <div className="rounded-[18px] border border-ide-border/70 bg-ide-bg/60 p-4 text-center">
            <AIIdentityAvatar aiInstanceId="visual-lab-streaming" alt="Streaming Soft Shell" size={48} state="streaming" testId="visual-lab-avatar-streaming" />
            <p className="mt-3 text-[10px] font-medium text-ide-muted">Streaming</p>
          </div>
          <div className="rounded-[18px] border border-ide-border/70 bg-ide-bg/60 p-4 text-center">
            <AIIdentityAvatar aiInstanceId="visual-lab-inactive" alt="Inactive Soft Shell" size={48} inactive testId="visual-lab-avatar-inactive" />
            <p className="mt-3 text-[10px] font-medium text-ide-muted">Inactive</p>
          </div>
          <div className="rounded-[18px] border border-ide-border/70 bg-ide-bg/60 p-4 text-center">
            <AIIdentityAvatar
              aiInstanceId="visual-lab-image-error"
              profileImageUrl="/visual-lab-missing-avatar.png"
              alt="Image error Soft Shell"
              size={48}
              testId="visual-lab-avatar-image-error"
            />
            <p className="mt-3 text-[10px] font-medium text-ide-muted">Image error fallback</p>
          </div>
        </div>
      </section>

      <AIIdentityAvatarSurfaceSamples />
    </div>
  )
}


function ToolPolicyFixture() {
  return (
    <div className="h-full bg-[var(--surface-workspace)] p-5 text-[var(--on-surface-control)]">
      <div className="rounded-2xl bg-[var(--surface-control)] p-4 ring-1 ring-inset ring-[var(--edge-control-inset)]">
        <p className="text-[9px] font-semibold uppercase tracking-[0.16em] text-[var(--on-surface-control-muted)]">Session TRACE</p>
        <p className="mt-1 text-xs font-semibold">Image generation</p>
        <p className="mt-1 text-[10px] leading-4 text-[var(--on-surface-control-muted)]">Open the leading icon to change only this session&apos;s ordinary Owner-policy decision.</p>
        <div className="mt-4 rounded-xl bg-[var(--surface-control-inset)] p-3 ring-1 ring-inset ring-[var(--edge-hairline)]">
          <ToolPolicyRenderScope
            sessionId="visual-lab-policy-session"
            block={{ type: 'tool_call', toolName: 'generate', action: 'run' }}
          >
            <ToolCallSegmentHeader
              chrome={resolveToolCallSegmentChrome('signal')}
              status="running"
              icon={Sparkles}
              label="GENERATE · XBRUSH"
              after={<span className="rounded-md px-1.5 py-0.5 text-[9px] text-[var(--status-warning-text)] ring-1 ring-inset ring-[var(--status-warning-border)]">waiting</span>}
              canExpand
              expanded={false}
              onToggleExpanded={() => undefined}
              expandIconSize={12}
            />
          </ToolPolicyRenderScope>
          <div className="mt-3 flex items-center gap-2 text-[10px] text-[var(--on-surface-control-muted)]">
            <ChevronRight size={11} />
            <span>Pending HITL remains a separate exact request.</span>
          </div>
        </div>
      </div>
    </div>
  )
}

function MarkdownTableFixture({ fixture }: { fixture: VisualLabFixture }) {
  useEffect(() => {
    ensureMarkdownThemeContractStyle()
  }, [])

  const markdown = fixture.kind === 'markdown-table' ? fixture.markdown : ''
  const narrow = fixture.kind === 'markdown-table' && fixture.narrow === true

  return (
    <div className="h-full overflow-y-auto bg-ide-bg px-5 py-5" data-testid="markdown-table-fixture">
      <div className={narrow ? 'mx-auto w-[360px] max-w-full' : 'mx-auto w-full max-w-[680px]'}>
        <MarkdownRenderer content={markdown} disableCustomProfile showLinkCards={false} />
      </div>
    </div>
  )
}

function KaitUiFixture({ fixture }: { fixture: VisualLabFixture }) {
  useEffect(() => {
    ensureMarkdownThemeContractStyle()
  }, [])

  const code = fixture.kind === 'kait-ui' ? fixture.code : ''

  return (
    <div className="h-full overflow-y-auto bg-ide-bg px-5 py-5" data-testid="kait-ui-fixture">
      <div className="mx-auto w-full max-w-[680px]">
        {/* `submit` is present so the card renders as a card rather than falling back to source;
            the fixture never presses it, so nothing is typed into a conversation. */}
        <UiSurface
          code={code}
          ctx={{
            loginScope: null,
            submit: () => undefined,
            declaration: true,
          }}
        />
      </div>
    </div>
  )
}

export default function VisualLabApp({ fixture }: VisualLabAppProps) {
  const [lastAction, setLastAction] = useState('none')
  const t = useMemo(
    () => (key: TranslationKey, params?: Record<string, string | number>) => (
      translate(key, fixture.locale, params)
    ),
    [fixture.locale],
  )

  useEffect(() => {
    const root = document.getElementById('root')
    document.documentElement.setAttribute('data-kait-qa-state', 'ready')
    root?.setAttribute('data-kait-qa-state', 'ready')
  }, [fixture.id])

  const recordAction = useCallback((action: string) => {
    setLastAction(action)
  }, [])

  return (
    <main className="min-h-screen bg-ide-bg px-5 py-6 text-ide-text md:px-8 md:py-8">
      <header className="mx-auto mb-5 flex w-full max-w-5xl flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-[10px] font-semibold uppercase tracking-[0.22em] text-ide-accent">
            KAIT Studio · development only
          </p>
          <h1 className="mt-1 text-xl font-semibold">Visual Lab</h1>
          <p className="mt-1 max-w-2xl text-xs leading-5 text-ide-muted">
            Production components, appearance contracts, locale resources, and deterministic fixtures.
          </p>
        </div>
        <nav aria-label="Visual Lab fixtures" className="flex max-w-full flex-wrap gap-1.5">
          {VISUAL_LAB_FIXTURES.map((candidate) => (
            <a
              key={candidate.id}
              href={buildFixtureHref(candidate.id)}
              aria-current={candidate.id === fixture.id ? 'page' : undefined}
              className={`rounded-full border px-2.5 py-1 text-[10px] font-medium transition-colors ${
                candidate.id === fixture.id
                  ? 'border-ide-accent bg-[var(--accent-palette-surface)] text-ide-text'
                  : 'border-ide-border bg-ide-panel text-ide-muted hover:bg-ide-hover hover:text-ide-text'
              }`}
            >
              {candidate.id.replace(/^collaboration-|^ai-identity-avatar-/, '')}
            </a>
          ))}
        </nav>
      </header>

      <section className="mx-auto w-full max-w-5xl">
        <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2 text-xs">
          <div>
            <h2 className="font-semibold text-ide-text">{fixture.title}</h2>
            <p className="mt-0.5 text-[10px] text-ide-muted">{fixture.description}</p>
          </div>
          <output
            data-testid="visual-lab-action-log"
            className="rounded-full border border-ide-border bg-ide-panel px-2 py-1 font-mono text-[9px] text-ide-muted"
          >
            last action: {lastAction}
          </output>
        </div>

        <div
          data-kait-visual-target="true"
          data-fixture-id={fixture.id}
          className="overflow-hidden rounded-[22px] border border-ide-border bg-ide-panel"
          style={{ width: fixture.frameWidth, height: fixture.frameHeight, maxWidth: fixture.kind === 'browser-auth-chat' ? '100%' : undefined }}
        >
          {fixture.kind === 'browser-auth-chat' ? (
            <BrowserAuthChatFixture />
          ) : fixture.kind === 'markdown-table' ? (
            <MarkdownTableFixture fixture={fixture} />
          ) : fixture.kind === 'ai-identity-avatar' ? (
            <AIIdentityAvatarFixture />
          ) : fixture.kind === 'tool-policy' ? (
            <ToolPolicyFixture />
          ) : fixture.kind === 'kait-ui' ? (
            <KaitUiFixture fixture={fixture} />
          ) : (
            <div className="flex h-full min-h-0 flex-col">
              <div className="shrink-0 border-b border-ide-border px-3 py-2.5">
                <p className="text-[9px] font-semibold uppercase tracking-[0.14em] text-ide-muted">Session fixture</p>
                <p className="mt-0.5 truncate text-xs font-semibold text-ide-text">Conversation history</p>
              </div>

              <div className="shrink-0 p-2 pb-1.5">
                <SessionCollaborationPanelView
                  key={fixture.id}
                  sessionId={fixture.sessionId}
                  sessionName={fixture.sessionName}
                  entities={fixture.entities}
                  observation={fixture.observation}
                  t={t}
                  onStartObservation={() => recordAction('start-observation')}
                  onStopObservation={() => recordAction('stop-observation')}
                  onMarkSeen={() => recordAction('mark-seen')}
                  onOpenEntity={(entity) => recordAction(`open:${entity.sourceId}`)}
                  initialExpanded={fixture.initialExpanded}
                  initialVisibleCount={fixture.initialVisibleCount}
                />
              </div>

              <div
                data-testid="visual-lab-session-scroll"
                className="min-h-0 flex-1 overflow-y-auto overscroll-contain border-t border-ide-border/60 px-2 py-1.5 scrollbar-thin"
              >
                {sessionRows.map((session, index) => (
                  <button
                    key={session.id}
                    type="button"
                    className={`mb-1 flex w-full flex-col rounded-xl px-2.5 py-2 text-left transition-colors ${
                      index === 0 ? 'bg-ide-hover text-ide-text' : 'text-ide-muted hover:bg-ide-hover hover:text-ide-text'
                    }`}
                    onClick={() => recordAction(`session:${session.id}`)}
                  >
                    <span className="truncate text-[10.5px] font-semibold">{session.title}</span>
                    <span className="mt-0.5 truncate text-[9px] opacity-75">{session.meta}</span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      </section>
    </main>
  )
}

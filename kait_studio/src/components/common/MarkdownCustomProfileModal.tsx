import { useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import {
  Check,
  Copy,
  Palette,
  Plus,
  Sparkles,
  Trash2,
} from 'lucide-react'
import {
  Modal,
  ModalBody,
  ModalFooter,
  ModalHeader,
} from '../ui/Modal'
import MarkdownRenderer from './MarkdownRenderer'
import {
  compileMarkdownCustomProfileCss,
  createMarkdownCustomProfile,
  createMarkdownCustomProfileRule,
  getMarkdownCustomProfileScopeClass,
  MARKDOWN_CUSTOM_PROFILE_SCOPE_PLACEHOLDER,
  markdownCustomCssNeedsScopePlaceholder,
  MARKDOWN_PROFILE_SELECTOR_OPTIONS,
  MARKDOWN_PROFILE_VARIABLE_DEFINITIONS,
  type MarkdownCustomProfile,
  type MarkdownCustomProfileRule,
  type MarkdownProfileSelectorTarget,
} from './markdown/markdownCustomProfiles'
import { useTranslation } from '../../locales'
import { useMarkdownCustomProfileStore } from '../../stores/markdownCustomProfileStore'

interface MarkdownCustomProfileModalProps {
  onClose: () => void
  open: boolean
}

const SAMPLE_MARKDOWN = [
  '# Custom Markdown Title',
  '',
  'Paragraph with [link](https://example.com), [#roadmap](#tag:roadmap), and `inline code`.',
  '',
  '> Quote block for emphasis',
  '',
  '- [ ] Task item',
  '- Bullet item',
  '',
  '```ts',
  'const answer = 42',
  '```',
].join('\n')

function cloneProfileDraft(profile: MarkdownCustomProfile): MarkdownCustomProfile {
  return {
    ...profile,
    selectorRules: profile.selectorRules.map((rule) => ({ ...rule })),
    variables: { ...profile.variables },
  }
}

function MarkdownCustomProfileModal({
  onClose,
  open,
}: MarkdownCustomProfileModalProps) {
  const { t } = useTranslation()
  const profiles = useMarkdownCustomProfileStore((state) => state.profiles)
  const activeProfileId = useMarkdownCustomProfileStore((state) => state.activeProfileId)
  const deleteProfile = useMarkdownCustomProfileStore((state) => state.deleteProfile)
  const duplicateProfile = useMarkdownCustomProfileStore((state) => state.duplicateProfile)
  const setActiveProfileId = useMarkdownCustomProfileStore((state) => state.setActiveProfileId)
  const upsertProfile = useMarkdownCustomProfileStore((state) => state.upsertProfile)

  const [selectedProfileId, setSelectedProfileId] = useState<string | 'draft-new' | null>(null)
  const [draft, setDraft] = useState<MarkdownCustomProfile>(() => createMarkdownCustomProfile())

  useEffect(() => {
    if (!open) return
    if (selectedProfileId === 'draft-new') return

    const preferredId = (activeProfileId && profiles.some((profile) => profile.id === activeProfileId))
      ? activeProfileId
      : profiles[0]?.id

    if (preferredId) {
      const profile = profiles.find((candidate) => candidate.id === preferredId)
      if (profile) {
        setSelectedProfileId(preferredId)
        setDraft(cloneProfileDraft(profile))
        return
      }
    }

    setSelectedProfileId('draft-new')
    setDraft(createMarkdownCustomProfile())
  }, [activeProfileId, open, profiles, selectedProfileId])

  const selectedStoredProfile = useMemo(
    () => selectedProfileId && selectedProfileId !== 'draft-new'
      ? profiles.find((profile) => profile.id === selectedProfileId) ?? null
      : null,
    [profiles, selectedProfileId]
  )

  const previewScopeClass = useMemo(
    () => getMarkdownCustomProfileScopeClass(draft.id),
    [draft.id]
  )
  const previewCss = useMemo(
    () => compileMarkdownCustomProfileCss(draft),
    [draft]
  )
  const customCssNeedsScopePlaceholder = useMemo(
    () => markdownCustomCssNeedsScopePlaceholder(draft.customCss),
    [draft.customCss]
  )

  const persistDraft = (): MarkdownCustomProfile => {
    const saved = upsertProfile(draft)
    setSelectedProfileId(saved.id)
    setDraft(cloneProfileDraft(saved))
    return saved
  }

  const handleNewProfile = () => {
    setSelectedProfileId('draft-new')
    setDraft(createMarkdownCustomProfile())
  }

  const handleSelectProfile = (profileId: string) => {
    const profile = profiles.find((candidate) => candidate.id === profileId)
    if (!profile) return
    setSelectedProfileId(profileId)
    setDraft(cloneProfileDraft(profile))
  }

  const handleDeleteProfile = () => {
    if (!selectedStoredProfile) {
      handleNewProfile()
      return
    }
    deleteProfile(selectedStoredProfile.id)
    const nextProfile = profiles.find((profile) => profile.id !== selectedStoredProfile.id) ?? null
    if (nextProfile) {
      setSelectedProfileId(nextProfile.id)
      setDraft(cloneProfileDraft(nextProfile))
      return
    }
    handleNewProfile()
  }

  const handleDuplicateProfile = () => {
    if (!selectedStoredProfile) return
    const duplicated = duplicateProfile(selectedStoredProfile.id)
    if (!duplicated) return
    setSelectedProfileId(duplicated.id)
    setDraft(cloneProfileDraft(duplicated))
  }

  const handleActivateProfile = () => {
    const saved = persistDraft()
    setActiveProfileId(saved.id)
  }

  const updateRule = (
    ruleId: string,
    updates: Partial<MarkdownCustomProfileRule>
  ) => {
    setDraft((current) => ({
      ...current,
      selectorRules: current.selectorRules.map((rule) => (
        rule.id === ruleId ? { ...rule, ...updates } : rule
      )),
    }))
  }

  const removeRule = (ruleId: string) => {
    setDraft((current) => ({
      ...current,
      selectorRules: current.selectorRules.filter((rule) => rule.id !== ruleId),
    }))
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="4xl"
      showCloseButton={false}
    >
      <ModalHeader
        title="Custom Markdown Profiles"
        subtitle={t('markdownCustomProfiles.subtitle')}
        icon={<Palette size={18} />}
        onClose={onClose}
      />

      <ModalBody className="overflow-hidden p-0">
        <div className="grid h-[78vh] grid-cols-[260px_minmax(0,1fr)] overflow-hidden">
          <aside className="border-r border-ide-border p-4">
            <div className="mb-3 flex items-center justify-between">
              <div>
                <div className="text-sm font-semibold text-ide-text">Profiles</div>
                <div className="text-xs text-ide-muted">Global markdown style presets</div>
              </div>
              <button
                type="button"
                onClick={handleNewProfile}
                className="rounded-md border border-ide-border px-2 py-1 text-xs text-ide-text transition-colors hover:text-ide-accent"
              >
                <Plus size={12} className="mr-1 inline" />
                New
              </button>
            </div>

            <div className="space-y-2">
              {profiles.length === 0 ? (
                <div className="rounded-lg border border-dashed border-ide-border/70 px-3 py-4 text-xs leading-5 text-ide-muted">
                  No saved profile yet. Create one from the right panel.
                </div>
              ) : (
                profiles.map((profile) => (
                  <button
                    key={profile.id}
                    type="button"
                    onClick={() => handleSelectProfile(profile.id)}
                    className={clsx(
                      'w-full rounded-xl border px-3 py-2 text-left transition-colors',
                      selectedProfileId === profile.id
                        ? ''
                        : 'border-ide-border hover:border-ide-accent/30'
                    )}
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <div className="truncate text-sm font-medium text-ide-text">{profile.name}</div>
                        <div className="mt-1 line-clamp-2 text-xs text-ide-muted">
                          {profile.description || 'No description'}
                        </div>
                      </div>
                      {activeProfileId === profile.id && (
                        <span className="rounded-full bg-emerald-500/15 px-2 py-0.5 text-[10px] font-medium uppercase tracking-[0.12em] text-emerald-300">
                          Active
                        </span>
                      )}
                    </div>
                  </button>
                ))
              )}
            </div>
          </aside>

          <section className="grid min-h-0 grid-cols-[minmax(0,1fr)_360px] overflow-hidden">
            <div className="min-h-0 overflow-y-auto p-5">
              <div className="space-y-5">
                <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_220px]">
                  <label className="space-y-2">
                    <span className="text-xs font-medium uppercase tracking-[0.12em] text-ide-muted">Profile Name</span>
                    <input
                      value={draft.name}
                      onChange={(event) => setDraft((current) => ({ ...current, name: event.target.value }))}
                      className="w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text outline-none transition-colors"
                      placeholder="e.g. Minimal Notes"
                    />
                  </label>

                  <div className="rounded-xl border border-ide-border px-3 py-3">
                    <div className="text-[11px] font-medium uppercase tracking-[0.14em] text-ide-muted">Status</div>
                    <div className="mt-2 flex items-center gap-2 text-sm text-ide-text">
                      {activeProfileId === draft.id ? (
                        <>
                          <Check size={14} className="text-emerald-300" />
                          Active globally
                        </>
                      ) : (
                        <>
                          <Sparkles size={14} className="text-ide-muted" />
                          Saved but inactive
                        </>
                      )}
                    </div>
                  </div>
                </div>

                <label className="space-y-2">
                  <span className="text-xs font-medium uppercase tracking-[0.12em] text-ide-muted">Description</span>
                  <textarea
                    value={draft.description}
                    onChange={(event) => setDraft((current) => ({ ...current, description: event.target.value }))}
                    className="min-h-[84px] w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text outline-none transition-colors"
                    placeholder="Scope, mood, or usage notes"
                  />
                </label>

                <div className="space-y-3">
                  <div>
                    <div className="text-xs font-medium uppercase tracking-[0.12em] text-ide-muted">Theme Variables</div>
                    <div className="mt-1 text-xs text-ide-muted">
                      Guide variables map directly to the shared markdown root contract.
                    </div>
                  </div>

                  <div className="grid gap-3 md:grid-cols-2">
                    {MARKDOWN_PROFILE_VARIABLE_DEFINITIONS.map((definition) => (
                      <label key={definition.name} className="space-y-2">
                        <span className="text-sm text-ide-text">{definition.label}</span>
                        <input
                          value={draft.variables[definition.name] || ''}
                          onChange={(event) => setDraft((current) => ({
                            ...current,
                            variables: {
                              ...current.variables,
                              [definition.name]: event.target.value,
                            },
                          }))}
                          className="w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text outline-none transition-colors"
                          placeholder={definition.placeholder}
                        />
                      </label>
                    ))}
                  </div>
                </div>

                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <div>
                      <div className="text-xs font-medium uppercase tracking-[0.12em] text-ide-muted">Selector Rules</div>
                      <div className="mt-1 text-xs text-ide-muted">
                        Declaration-only rules that compile under the shared hook selectors.
                      </div>
                    </div>

                    <button
                      type="button"
                      onClick={() => setDraft((current) => ({
                        ...current,
                        selectorRules: [...current.selectorRules, createMarkdownCustomProfileRule()],
                      }))}
                      className="rounded-md border border-ide-border px-2 py-1 text-xs text-ide-text transition-colors hover:text-ide-accent"
                    >
                      <Plus size={12} className="mr-1 inline" />
                      Add Rule
                    </button>
                  </div>

                  <div className="space-y-3">
                    {draft.selectorRules.length === 0 ? (
                      <div className="rounded-lg border border-dashed border-ide-border/70 px-3 py-4 text-xs text-ide-muted">
                        No selector rules yet. Variables alone can already restyle the shared markdown contract.
                      </div>
                    ) : (
                      draft.selectorRules.map((rule) => (
                        <div key={rule.id} className="rounded-xl border border-ide-border p-3">
                          <div className="grid gap-3 md:grid-cols-[220px_minmax(0,1fr)_auto]">
                            <label className="space-y-2">
                              <span className="text-xs font-medium uppercase tracking-[0.12em] text-ide-muted">Target</span>
                              <select
                                value={rule.target}
                                onChange={(event) => updateRule(rule.id, {
                                  target: event.target.value as MarkdownProfileSelectorTarget,
                                })}
                                className="w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text outline-none transition-colors"
                              >
                                {MARKDOWN_PROFILE_SELECTOR_OPTIONS.map((option) => (
                                  <option key={option.value} value={option.value}>
                                    {option.label}
                                  </option>
                                ))}
                              </select>
                            </label>

                            <label className="space-y-2">
                              <span className="text-xs font-medium uppercase tracking-[0.12em] text-ide-muted">CSS Declarations</span>
                              <textarea
                                value={rule.cssText}
                                onChange={(event) => updateRule(rule.id, { cssText: event.target.value })}
                                className="min-h-[88px] w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 font-mono text-xs text-ide-text outline-none transition-colors"
                                placeholder={'font-weight: 700 !important;\nletter-spacing: 0.02em !important;'}
                              />
                            </label>

                            <button
                              type="button"
                              onClick={() => removeRule(rule.id)}
                              className="mt-7 h-10 rounded-md border border-ide-border px-3 text-ide-muted transition-colors hover:border-rose-400/50 hover:text-rose-300"
                              title="Remove rule"
                            >
                              <Trash2 size={14} />
                            </button>
                          </div>
                        </div>
                      ))
                    )}
                  </div>
                </div>

                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <div className="text-xs font-medium uppercase tracking-[0.12em] text-ide-muted">Scoped Custom CSS</div>
                    <code className="rounded px-2 py-1 text-[11px] text-ide-muted">
                      {MARKDOWN_CUSTOM_PROFILE_SCOPE_PLACEHOLDER}
                    </code>
                  </div>

                  <textarea
                    value={draft.customCss}
                    onChange={(event) => setDraft((current) => ({ ...current, customCss: event.target.value }))}
                    className="min-h-[180px] w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 font-mono text-xs text-ide-text outline-none transition-colors"
                    placeholder={[
                      `${MARKDOWN_CUSTOM_PROFILE_SCOPE_PLACEHOLDER} .markdown-h1 {`,
                      '  background: linear-gradient(90deg, #667eea, #764ba2) !important;',
                      '  -webkit-background-clip: text !important;',
                      '  -webkit-text-fill-color: transparent !important;',
                      '}',
                    ].join('\n')}
                  />

                  {customCssNeedsScopePlaceholder && (
                    <div className="rounded-lg border border-amber-400/30 bg-amber-400/10 px-3 py-2 text-xs leading-5 text-amber-100">
                      Raw CSS with selectors must include <code>{MARKDOWN_CUSTOM_PROFILE_SCOPE_PLACEHOLDER}</code> or
                      <code className="ml-1">:scope</code> so the compiler can keep it local to markdown surfaces.
                    </div>
                  )}
                </div>
              </div>
            </div>

            <aside className="border-l border-ide-border p-4">
              <div className="mb-3">
                <div className="text-sm font-semibold text-ide-text">Preview</div>
                <div className="mt-1 text-xs text-ide-muted">
                  Draft CSS is previewed against the shared markdown renderer contract before saving.
                </div>
              </div>

              <div className="rounded-2xl border border-ide-border p-4">
                {previewCss && <style>{previewCss}</style>}
                <div className={previewScopeClass}>
                  <MarkdownRenderer
                    content={SAMPLE_MARKDOWN}
                    className="text-sm leading-6"
                    disableCustomProfile
                  />
                </div>
              </div>

              <div className="mt-4 rounded-xl border border-ide-border px-3 py-3 text-xs leading-5 text-ide-muted">
                Selector rules compile to shared hooks such as <code>.markdown-h1</code>, <code>.markdown-p</code>,
                <code> .markdown-code-block-container</code>, and language-aware code selectors via
                <code> [data-language="..."]</code>.
              </div>
            </aside>
          </section>
        </div>
      </ModalBody>

      <ModalFooter align="between">
        <div className="flex items-center gap-2">
          {activeProfileId && (
            <button
              type="button"
              onClick={() => setActiveProfileId(null)}
              className="rounded-md border border-ide-border px-3 py-2 text-sm text-ide-text transition-colors hover:border-ide-accent/40 hover:text-ide-accent"
            >
              Deactivate
            </button>
          )}
          {selectedStoredProfile && (
            <>
              <button
                type="button"
                onClick={handleDuplicateProfile}
                className="rounded-md border border-ide-border px-3 py-2 text-sm text-ide-text transition-colors hover:text-ide-accent"
              >
                <Copy size={14} className="mr-1.5 inline" />
                Duplicate
              </button>
              <button
                type="button"
                onClick={handleDeleteProfile}
                className="rounded-md border border-rose-400/30 px-3 py-2 text-sm text-rose-200 transition-colors hover:border-rose-400/60 hover:text-rose-100"
              >
                <Trash2 size={14} className="mr-1.5 inline" />
                Delete
              </button>
            </>
          )}
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onClose}
            className="rounded-md border border-ide-border px-3 py-2 text-sm text-ide-text transition-colors hover:border-ide-accent/40"
          >
            Close
          </button>
          <button
            type="button"
            onClick={persistDraft}
            className="rounded-md border border-ide-border bg-ide-panel px-3 py-2 text-sm text-ide-text transition-colors hover:border-ide-accent/40 hover:text-ide-accent"
          >
            Save
          </button>
          <button
            type="button"
            onClick={handleActivateProfile}
            className="rounded-md bg-ide-accent px-3 py-2 text-sm font-medium text-white transition-opacity hover:opacity-90"
          >
            <Check size={14} className="mr-1.5 inline" />
            Save and Activate
          </button>
        </div>
      </ModalFooter>
    </Modal>
  )
}

export default MarkdownCustomProfileModal

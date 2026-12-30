import type { TranslationKey } from '../../locales'

export const STUDIO_SHORTCUTS = {
  TOGGLE_LEFT_EXPLORER: 'ArrowLeft',
  TOGGLE_ACTIVITY_BAR: 'Shift+ArrowLeft',
  TOGGLE_RIGHT_PANEL: 'ArrowRight',
  TOGGLE_TOP_CHROME: 'ArrowUp',
  OPEN_SHORTCUT_HELP: ['F1', 'Mod+/'],
  OPEN_BINDING: 'Mod+K',
  SAVE_ACTIVE_EDITOR: 'Mod+S',
  APPLY_ACTIVE_CONFIG: 'Mod+Enter',
  CLOSE_OVERLAY: 'Escape',
} as const

export type ShortcutGroupId = 'spatial' | 'command' | 'editor'

export interface ShortcutDefinition {
  id: string
  group: ShortcutGroupId
  titleKey: TranslationKey
  descriptionKey: TranslationKey
  shortcuts: string | readonly string[]
  scopeKey: TranslationKey
}

export interface ShortcutGroupDefinition {
  id: ShortcutGroupId
  titleKey: TranslationKey
  descriptionKey: TranslationKey
}

export const SHORTCUT_GROUPS: ShortcutGroupDefinition[] = [
  {
    id: 'spatial',
    titleKey: 'app.shortcuts.groups.spatial.title',
    descriptionKey: 'app.shortcuts.groups.spatial.description',
  },
  {
    id: 'command',
    titleKey: 'app.shortcuts.groups.command.title',
    descriptionKey: 'app.shortcuts.groups.command.description',
  },
  {
    id: 'editor',
    titleKey: 'app.shortcuts.groups.editor.title',
    descriptionKey: 'app.shortcuts.groups.editor.description',
  },
]

export const STUDIO_SHORTCUT_DEFINITIONS: ShortcutDefinition[] = [
  {
    id: 'toggle-left-explorer',
    group: 'spatial',
    titleKey: 'app.shortcuts.items.toggleLeftExplorer.title',
    descriptionKey: 'app.shortcuts.items.toggleLeftExplorer.description',
    shortcuts: STUDIO_SHORTCUTS.TOGGLE_LEFT_EXPLORER,
    scopeKey: 'app.shortcuts.scope.spatialShell',
  },
  {
    id: 'toggle-activity-bar',
    group: 'spatial',
    titleKey: 'app.shortcuts.items.toggleActivityBar.title',
    descriptionKey: 'app.shortcuts.items.toggleActivityBar.description',
    shortcuts: STUDIO_SHORTCUTS.TOGGLE_ACTIVITY_BAR,
    scopeKey: 'app.shortcuts.scope.spatialShell',
  },
  {
    id: 'toggle-right-panel',
    group: 'spatial',
    titleKey: 'app.shortcuts.items.toggleRightPanel.title',
    descriptionKey: 'app.shortcuts.items.toggleRightPanel.description',
    shortcuts: STUDIO_SHORTCUTS.TOGGLE_RIGHT_PANEL,
    scopeKey: 'app.shortcuts.scope.spatialShell',
  },
  {
    id: 'toggle-top-chrome',
    group: 'spatial',
    titleKey: 'app.shortcuts.items.toggleTopChrome.title',
    descriptionKey: 'app.shortcuts.items.toggleTopChrome.description',
    shortcuts: STUDIO_SHORTCUTS.TOGGLE_TOP_CHROME,
    scopeKey: 'app.shortcuts.scope.spatialShell',
  },
  {
    id: 'open-shortcut-help',
    group: 'command',
    titleKey: 'app.shortcuts.items.openShortcutHelp.title',
    descriptionKey: 'app.shortcuts.items.openShortcutHelp.description',
    shortcuts: STUDIO_SHORTCUTS.OPEN_SHORTCUT_HELP,
    scopeKey: 'app.shortcuts.scope.global',
  },
  {
    id: 'open-binding',
    group: 'command',
    titleKey: 'app.shortcuts.items.openBinding.title',
    descriptionKey: 'app.shortcuts.items.openBinding.description',
    shortcuts: STUDIO_SHORTCUTS.OPEN_BINDING,
    scopeKey: 'app.shortcuts.scope.global',
  },
  {
    id: 'close-overlay',
    group: 'command',
    titleKey: 'app.shortcuts.items.closeOverlay.title',
    descriptionKey: 'app.shortcuts.items.closeOverlay.description',
    shortcuts: STUDIO_SHORTCUTS.CLOSE_OVERLAY,
    scopeKey: 'app.shortcuts.scope.overlay',
  },
  {
    id: 'save-active-editor',
    group: 'editor',
    titleKey: 'app.shortcuts.items.saveActiveEditor.title',
    descriptionKey: 'app.shortcuts.items.saveActiveEditor.description',
    shortcuts: STUDIO_SHORTCUTS.SAVE_ACTIVE_EDITOR,
    scopeKey: 'app.shortcuts.scope.activeEditor',
  },
  {
    id: 'apply-active-config',
    group: 'editor',
    titleKey: 'app.shortcuts.items.applyActiveConfig.title',
    descriptionKey: 'app.shortcuts.items.applyActiveConfig.description',
    shortcuts: STUDIO_SHORTCUTS.APPLY_ACTIVE_CONFIG,
    scopeKey: 'app.shortcuts.scope.activeEditor',
  },
]

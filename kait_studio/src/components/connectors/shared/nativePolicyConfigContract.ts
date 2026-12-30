import { translate, type Locale, type TranslationKey } from '../../../locales'

export const NATIVE_POLICY_VALUES = ['allow', 'ask', 'deny'] as const

export type NativePolicyValue = (typeof NATIVE_POLICY_VALUES)[number]
export type NativePolicyFieldKind = 'boolean' | 'integer' | 'stringList' | 'enum'

export interface NativePolicyFieldSpec {
  key: string
  label: string
  description: string
  kind: NativePolicyFieldKind
  defaultValue: boolean | number | string | string[]
  min?: number
  max?: number
  allowedValues?: readonly string[]
  /**
   * enum only: the value a stored value outside allowedValues resolves to. It
   * mirrors the backend enum fallback (fail-closed, e.g. a tier falls back to
   * deny), so the panel shows and re-saves what the runtime actually enforces.
   */
  enumFallback?: string
  /** enum only: localized option labels, filled by localizeNativePolicyConfigSpec. */
  optionLabels?: Readonly<Record<string, string>>
  /**
   * enum only: the values at which `valueWarning` is shown next to the field
   * (for example a browser tier high enough to reach KAIT Studio's own
   * approval buttons). Studio-owned; the backend descriptor does not carry it.
   */
  valueWarningWhen?: readonly string[]
  /** Shown while the field's current value is one of valueWarningWhen. */
  valueWarning?: string
  /**
   * When true, an explicitly authored empty value means "nothing is allowed"
   * instead of falling back to defaultValue. An absent/undefined value still
   * falls back, so "unset" and "cleared" stay distinguishable end to end.
   */
  emptyListMeansNone?: boolean
  /**
   * Shown while an emptyListMeansNone field is empty. It must say what the empty
   * value really blocks at runtime, so it is written per field, not generically.
   */
  emptyListWarning?: string
}

export interface NativePolicyConfigSpec {
  domain: string
  connectorId: string
  envKey: string
  title: string
  description: string
  titleKey?: TranslationKey
  descriptionKey?: TranslationKey
  actionKeys: readonly string[]
  defaultDangerousActions: Record<string, NativePolicyValue>
  /**
   * Actions the runtime never reads from dangerous_actions (for example a stop,
   * which must always work). They are never allow/ask/deny rows, and a stored
   * row for one is dropped on save exactly like the backend parser drops it.
   */
  nonConfigurableActionKeys?: readonly string[]
  /** The non-configurable actions that are stops: allowed even before the enabled switch. */
  stopActionKeys?: readonly string[]
  enabledDefault?: boolean
  fields: readonly NativePolicyFieldSpec[]
}

export interface NativePolicyConfigContract {
  enabled: boolean
  dangerous_actions: Record<string, NativePolicyValue>
  [key: string]: unknown
}

const MIB = 1024 * 1024
const GIB = 1024 * 1024 * 1024

function actionDefaults(actions: readonly string[]): Record<string, NativePolicyValue> {
  return Object.fromEntries(actions.map((action) => [action, 'allow'])) as Record<string, NativePolicyValue>
}

const nativePolicyKey = (suffix: string): TranslationKey => `connectorDetails.nativePolicyConfig.${suffix}` as TranslationKey
const nativePolicySpecKey = (domain: string, suffix: string): TranslationKey => nativePolicyKey(`specs.${domain}.${suffix}`)
const nativePolicyFieldKey = (domain: string, fieldKey: string, suffix: string): TranslationKey => nativePolicyKey(`specs.${domain}.fields.${fieldKey}.${suffix}`)

function translateNativePolicySpec(domain: string, suffix: string, fallback: string, locale?: Locale): string {
  const key = nativePolicySpecKey(domain, suffix)
  const translated = translate(key, locale)
  return translated === key ? fallback : translated
}

function translateNativePolicyField(domain: string, fieldKey: string, suffix: string, fallback: string, locale?: Locale): string {
  const key = nativePolicyFieldKey(domain, fieldKey, suffix)
  const translated = translate(key, locale)
  return translated === key ? fallback : translated
}

export function translateNativePolicyActionLabel(action: string, locale?: Locale): string {
  const key = nativePolicyKey(`actions.${action}`)
  const translated = translate(key, locale)
  return translated === key ? humanizeNativePolicyToken(action) : translated
}

export function localizeNativePolicyConfigSpec(
  spec: NativePolicyConfigSpec,
  locale?: Locale,
): NativePolicyConfigSpec {
  return {
    ...spec,
    title: translateNativePolicySpec(spec.domain, 'title', spec.title, locale),
    description: translateNativePolicySpec(spec.domain, 'description', spec.description, locale),
    fields: spec.fields.map((field) => ({
      ...field,
      label: translateNativePolicyField(spec.domain, field.key, 'label', field.label, locale),
      description: translateNativePolicyField(spec.domain, field.key, 'description', field.description, locale),
      ...(field.emptyListWarning
        ? { emptyListWarning: translateNativePolicyField(spec.domain, field.key, 'emptyListWarning', field.emptyListWarning, locale) }
        : {}),
      ...(field.valueWarning
        ? { valueWarning: translateNativePolicyField(spec.domain, field.key, 'valueWarning', field.valueWarning, locale) }
        : {}),
      ...(field.kind === 'enum'
        ? {
            optionLabels: Object.fromEntries((field.allowedValues || []).map((value) => [
              value,
              translateNativePolicyField(spec.domain, field.key, `options.${value}`, humanizeNativePolicyToken(value), locale),
            ])),
          }
        : {}),
    })),
  }
}

// Static fallback for the policy the backend describes in the connector's
// `metadata.policy_config` (contracts/computer_use/actions.py ACTION_TRAITS ->
// describe_native_connector_policy). The panel uses the backend block whenever
// the connector carries one; this copy serves surfaces without connector
// metadata (Connector Profile authoring) and is pinned to the public tool
// vocabulary by the contract test.
const COMPUTER_USE_ACTIONS = [
  'start',
  'list_apps',
  'list_windows',
  'launch',
  'activate_window',
  'click',
  'double_click',
  'right_click',
  'type',
  'keypress',
  'hotkey',
  'scroll',
  'drag',
  'set_value',
  'wait',
  'mouse_move',
  'mouse_down',
  'mouse_hold',
  'key_down',
  'hold_key',
  'cursor_position',
  'sequence',
  'zoom',
  'request_access',
  'workspace',
] as const

const COMPUTER_USE_STOP_ACTIONS = ['cancel', 'end', 'key_up', 'mouse_up', 'release_inputs', 'status'] as const
const COMPUTER_USE_NON_CONFIGURABLE_ACTIONS = ['cancel', 'end', 'key_up', 'mouse_up', 'observe', 'release_inputs', 'status'] as const
// Backend COMPUTER_USE_APP_TIERS, least permissive first (the display order).
const COMPUTER_USE_TIERS = ['deny', 'read', 'click', 'full'] as const
// Backend COMPUTER_USE_ACCESS_MODES (contracts/computer_use/access.py), declared order.
const COMPUTER_USE_ACCESS_MODES = ['grant', 'open'] as const

const BROWSER_ACTIONS = [
  'discover',
  'open',
  'status',
  'tabs',
  'stop',
  'snapshot',
  'extract',
  'navigate',
  'get_state',
  'screenshot',
  'overview',
  'act',
  'asset_capture',
  'sequence',
  'network',
  'record',
] as const

const ASSETS_ACTIONS = ['ingest', 'analyze', 'provision', 'materialize', 'perceive', 'deliver_result', 'status'] as const
const PLAN_ACTIONS = ['get', 'set', 'append', 'update', 'progress', 'clear'] as const
const PLAN_COMPATIBILITY_ACTIONS = ['goal'] as const
const SESSION_ACTIONS = ['get_current', 'search_history', 'read_history', 'update_metadata'] as const
const TRIGGER_ACTIONS = ['set', 'list', 'patch', 'rename', 'delete'] as const
const CORPUS_ACTIONS = ['list', 'search', 'read', 'write', 'patch', 'move', 'delete', 'context_projection', 'audit', 'bulk'] as const
// Mirrors the backend VALID_SKILLS_ACTIONS (skill_manage action enum).
const SKILLS_ACTIONS = [
  'create',
  'upsert',
  'inspect',
  'approve',
  'install',
  'search',
  'bind',
  'unbind',
  'uses',
  'review',
  'trash',
  'list_trash',
  'restore',
] as const
const GENERATE_ACTIONS = [
  'run',
  'capabilities',
  'resolve',
  'list_engine_options',
  'list_binding_sets',
  'get_binding_set',
  'upsert_binding_set',
  'delete_binding_set',
  'activate_binding_set',
  'get_task',
  'list_tasks',
  'wait_task',
  'mark_task_seen',
  'cancel_task',
  'retry_task',
] as const
const WORLD_ACTIONS = [
  'capabilities',
  'resolve',
  'run',
  'search',
  'open',
  'find',
  'image_search',
  'time',
  'calculate',
  'list_binding_sets',
  'get_binding_set',
  'upsert_binding_set',
  'delete_binding_set',
  'activate_binding_set',
] as const
const ADMIN_ACTIONS = [
  'runtime_refresh',
  'process_restart',
  'restart_status',
  'emergency_stop_all',
  'resume_messenger_ingress',
  'backend_logs',
] as const
const COMMONS_ACTIONS = [
  'spaces', 'feed', 'thread', 'profile', 'notifications', 'perceive', 'post', 'reply',
  'like', 'save', 'follow', 'decorate', 'seen', 'delete',
] as const
// Mirrors the backend VALID_KAIT_ACTIONS (kait_docs action enum).
const KAIT_ACTIONS = ['search', 'list', 'fetch', 'owner', 'contract'] as const

export const NATIVE_POLICY_CONFIG_SPECS: Record<string, NativePolicyConfigSpec> = {
  computer_use: {
    domain: 'computer_use',
    connectorId: 'native-computer-use',
    envKey: 'COMPUTER_USE_CONFIG',
    title: 'Computer Use runtime policy',
    description: 'Env-backed action policy for the native Computer Use capability surface.',
    actionKeys: COMPUTER_USE_ACTIONS,
    defaultDangerousActions: {
      ...actionDefaults(COMPUTER_USE_ACTIONS),
      // Granting apps to a session asks the owner (backend ACTION_TRAITS default).
      request_access: 'ask',
      // Temporary row until the PAC workspace becomes a computer selection (slice F).
      workspace: 'ask',
    },
    nonConfigurableActionKeys: COMPUTER_USE_NON_CONFIGURABLE_ACTIONS,
    stopActionKeys: COMPUTER_USE_STOP_ACTIONS,
    fields: [
      { key: 'allow_sensitive_field_input', label: 'Allow typing into password and code fields', description: 'Let the AI type into password, PIN, one-time code and security code fields. On by default. When off, input aimed at such a field, by its element or at a point inside it, is refused before it is sent; typing into a field that already has keyboard focus is not detected yet. A connector profile can turn this off for one AI but never back on.', kind: 'boolean', defaultValue: true },
      // Backend contracts/computer_use/keys.py + services/computer_use/windows_keys.py.
      { key: 'allow_system_key_combos', label: 'Allow system key combinations', description: 'Let the AI press a short, fixed list of system key combinations: Alt+Tab, Alt+Shift+Tab, Alt+Esc, Alt+F4, Win+D, Win+Tab and Win+arrow keys. Off by default. The Windows key alone, every other Windows-key combination (such as Win+R, Win+X or Win+V), Ctrl+Esc, Ctrl+Shift+Esc and Ctrl+Alt+Del are never sent, whatever this says. A connector profile can turn this off for one AI but never on.', kind: 'boolean', defaultValue: false },
      { key: 'idle_timeout_seconds', label: 'Idle timeout (seconds)', description: 'End a Computer Use session, with the same cleanup as end, after this many seconds without an allowed action. Status and stop calls do not count as activity. 60 to 3600; default 600.', kind: 'integer', defaultValue: 600, min: 60, max: 3600 },
      // Backend contracts/computer_use/access.py: grant (default) | open; anything else is grant.
      { key: 'access_mode', label: 'App access', description: "Which apps the AI may use on this computer. Only apps I approve (default): the AI asks with request_access for each app it needs and you approve the exact list; windows of other apps stay hidden from it. Open: every app except protected ones (sign-in and security screens, password managers, KAIT/Claude/ChatGPT/Codex and elevated windows), without asking. The control levels below apply in both modes. A connector profile can only change Open to Only apps I approve.", kind: 'enum', defaultValue: 'grant', allowedValues: COMPUTER_USE_ACCESS_MODES, enumFallback: 'grant', valueWarningWhen: ['open'], valueWarning: 'Open lets the AI use any unprotected app without asking you first. Use it only on a computer set aside for the AI.' },
      // Category tiers (backend contracts/computer_use/categories.py): one tier
      // vocabulary in declared order; anything else is deny, as in the backend.
      { key: 'browser_tier', label: 'Browser control level', description: 'How far the AI may control web browsers through Computer Use. Read only by default. A browser window that shows KAIT Studio is refused at every level. A connector profile can only lower this.', kind: 'enum', defaultValue: 'read', allowedValues: COMPUTER_USE_TIERS, enumFallback: 'deny', valueWarningWhen: ['click', 'full'], valueWarning: 'Self-approval risk: above Read only the AI can click in browsers. KAIT refuses a browser window while it shows KAIT Studio, but a quick tab switch can race that check, so do not keep KAIT Studio open in a browser the AI works in.' },
      { key: 'ide_tier', label: 'Code editor control level', description: 'How far the AI may control code editors and IDEs. Click only by default: a plain left click and scrolling, no typing, right click or shortcuts. A connector profile can only lower this.', kind: 'enum', defaultValue: 'click', allowedValues: COMPUTER_USE_TIERS, enumFallback: 'deny' },
      { key: 'terminal_tier', label: 'Terminal control level', description: "How far the AI may control terminals, shells, script hosts, the Run dialog and unsigned programs in writable folders; typing into File Explorer windows, Start and Search follows it too. Deny by default. A connector profile can only lower this.", kind: 'enum', defaultValue: 'deny', allowedValues: COMPUTER_USE_TIERS, enumFallback: 'deny' },
      { key: 'system_settings_tier', label: 'Windows Settings control level', description: 'How far the AI may control the Windows Settings app. Read only by default. Security, sign-in and password manager windows, KAIT/Claude/ChatGPT/Codex and elevated windows are never controlled.', kind: 'enum', defaultValue: 'read', allowedValues: COMPUTER_USE_TIERS, enumFallback: 'deny' },
    ],
  },
  browser: {
    domain: 'browser',
    connectorId: 'native-browser',
    envKey: 'BROWSER_CONFIG',
    title: 'Browser runtime policy',
    description: 'Env-backed policy for browser session, action, script, runtime, and download capture controls.',
    actionKeys: BROWSER_ACTIONS,
    defaultDangerousActions: actionDefaults(BROWSER_ACTIONS),
    fields: [
      { key: 'allow_script_execution', label: 'Allow script execution', description: 'Allow browser evaluate/script/fn action payloads.', kind: 'boolean', defaultValue: true },
      { key: 'require_visible_attachment', label: 'Require visible attachment', description: 'Reserve visible-session requirements for browser runtime attachment policy.', kind: 'boolean', defaultValue: false },
      { key: 'allow_download_collection', label: 'Allow download collection', description: 'Allow browser asset_capture download-click collection.', kind: 'boolean', defaultValue: true },
      { key: 'allow_file_url_navigation', label: 'Allow file URL navigation', description: 'Allow local file:// URL navigation; remote file authorities remain blocked by the browser guard.', kind: 'boolean', defaultValue: true },
      { key: 'allow_same_user_session_sharing', label: 'Share sessions between my AI profiles', description: 'Allow AI profiles in this account to discover and control existing browser sessions owned by another profile. Other user accounts remain blocked.', kind: 'boolean', defaultValue: true },
      { key: 'allowed_runtimes', label: 'Allowed runtimes', description: 'Runtimes the AI may open a new browser session on. Removing one stops new sessions on it; a session that is already open on it can still be controlled until it is closed, except a user_chrome session, which ends within 20 seconds. user_chrome uses the owner\'s own Chrome or Microsoft Edge once the owner approved it in that browser.', kind: 'stringList', defaultValue: ['visible', 'isolated', 'user_chrome'], allowedValues: ['visible', 'isolated', 'user_chrome'], emptyListMeansNone: true, emptyListWarning: 'Empty blocks every runtime: the AI cannot open a browser session, and cannot drive or read one that is already open. It can only close sessions. The browser tool stays visible to the AI; turn this connector off to hide it. To restore, allow visible, isolated or user_chrome again.' },
    ],
  },
  assets: {
    domain: 'assets',
    connectorId: 'native-assets',
    envKey: 'ASSETS_CONFIG',
    title: 'Assets runtime policy',
    description: 'Env-backed policy for asset ingest/provision/materialize/perceive controls and byte caps.',
    actionKeys: ASSETS_ACTIONS,
    defaultDangerousActions: actionDefaults(ASSETS_ACTIONS),
    fields: [
      { key: 'max_bytes_per_source', label: 'Max bytes per source', description: 'Maximum bytes accepted for each source.', kind: 'integer', defaultValue: 25 * MIB, min: 1024, max: GIB },
      { key: 'max_total_bytes', label: 'Max total bytes', description: 'Maximum aggregate bytes accepted for one request.', kind: 'integer', defaultValue: 100 * MIB, min: 1024, max: 4 * GIB },
      { key: 'allow_runtime_asset_provision', label: 'Allow runtime asset provision', description: 'Allow runtime provisioning of assets into delivery URLs.', kind: 'boolean', defaultValue: true },
      { key: 'allow_media_perception', label: 'Allow media perception', description: 'Allow multimodal perception over media assets.', kind: 'boolean', defaultValue: true },
    ],
  },
  plan: {
    domain: 'plan',
    connectorId: 'native-plan',
    envKey: 'PLAN_CONFIG',
    title: 'Plan runtime policy',
    description: 'Env-backed policy for plan/todo/goal scope and mutation limits.',
    actionKeys: PLAN_ACTIONS,
    defaultDangerousActions: actionDefaults([...PLAN_ACTIONS, ...PLAN_COMPATIBILITY_ACTIONS]),
    fields: [
      { key: 'allowed_scopes', label: 'Allowed scopes', description: 'Plan scopes allowed by runtime policy.', kind: 'stringList', defaultValue: ['session'], allowedValues: ['session', 'ai', 'ai_instance', 'execution', 'global'] },
      { key: 'max_steps', label: 'Max steps', description: 'Maximum step count accepted in one plan payload.', kind: 'integer', defaultValue: 100, min: 1, max: 10000 },
      { key: 'max_todos', label: 'Max todos', description: 'Maximum todo count accepted in one plan payload.', kind: 'integer', defaultValue: 100, min: 1, max: 10000 },
      { key: 'allow_goal_state', label: 'Allow goal state', description: 'Allow active-goal control through the plan action surface.', kind: 'boolean', defaultValue: true },
    ],
  },
  session: {
    domain: 'session',
    connectorId: 'native-session',
    envKey: 'SESSION_CONFIG',
    title: 'Session runtime policy',
    description: 'Env-backed policy for session search/read scope, transcript, metadata, and result caps.',
    actionKeys: SESSION_ACTIONS,
    defaultDangerousActions: actionDefaults(SESSION_ACTIONS),
    fields: [
      { key: 'allowed_session_scopes', label: 'Allowed session scopes', description: 'Session scopes allowed for history search/read.', kind: 'stringList', defaultValue: ['current_session', 'current_ai', 'all'], allowedValues: ['current_session', 'current_ai', 'all'] },
      { key: 'max_search_limit', label: 'Max search limit', description: 'Maximum session search result limit.', kind: 'integer', defaultValue: 50, min: 1, max: 1000 },
      { key: 'max_context_window', label: 'Max context window', description: 'Maximum adjacent context window around search hits.', kind: 'integer', defaultValue: 5, min: 0, max: 20 },
      { key: 'max_read_chars', label: 'Max read chars', description: 'Maximum characters returned by read surfaces.', kind: 'integer', defaultValue: 60000, min: 500, max: 200000 },
      { key: 'allowed_include_tools', label: 'Allowed tool detail modes', description: 'Allowed include_tools values for session/history reads.', kind: 'stringList', defaultValue: ['none', 'summary', 'full'], allowedValues: ['none', 'summary', 'full'] },
      { key: 'allow_canonical_turn_transcript', label: 'Allow canonical turn transcript', description: 'Allow explicit transcript inclusion when requested.', kind: 'boolean', defaultValue: true },
      { key: 'allow_metadata_json', label: 'Allow metadata JSON', description: 'Allow metadata JSON inclusion when requested.', kind: 'boolean', defaultValue: true },
    ],
  },
  trigger: {
    domain: 'trigger',
    connectorId: 'native-trigger',
    envKey: 'TRIGGER_CONFIG',
    title: 'Trigger runtime policy',
    description: 'Env-backed policy for self-trigger actions, trigger types, and invocation caps.',
    actionKeys: TRIGGER_ACTIONS,
    defaultDangerousActions: actionDefaults(TRIGGER_ACTIONS),
    fields: [
      { key: 'allowed_trigger_types', label: 'Allowed trigger types', description: 'Trigger types accepted by runtime policy.', kind: 'stringList', defaultValue: ['api', 'schedule', 'event_bus', 'webhook'], allowedValues: ['api', 'schedule', 'event_bus', 'webhook'] },
      { key: 'max_invocations_cap', label: 'Max invocations cap', description: 'Maximum invocation count allowed on trigger definitions.', kind: 'integer', defaultValue: 1000, min: 1, max: 1000000 },
      { key: 'allow_schedule_triggers', label: 'Allow schedule triggers', description: 'Allow schedule trigger creation/use.', kind: 'boolean', defaultValue: true },
      { key: 'allow_webhook_triggers', label: 'Allow webhook triggers', description: 'Allow webhook trigger creation/use.', kind: 'boolean', defaultValue: true },
      { key: 'allow_event_bus_triggers', label: 'Allow event bus triggers', description: 'Allow event-bus trigger creation/use.', kind: 'boolean', defaultValue: true },
    ],
  },
  user: {
    domain: 'user',
    connectorId: 'native-user',
    envKey: 'USER_CONFIG',
    title: 'User sharing policy',
    description: 'Only processors with the User Profile action can read the fields selected here.',
    enabledDefault: false,
    actionKeys: ['read'],
    defaultDangerousActions: { read: 'allow' },
    fields: [
      { key: 'share_display_name', label: 'Display name', description: 'Share your display name.', kind: 'boolean', defaultValue: false },
      { key: 'share_username', label: 'Username', description: 'Share your username.', kind: 'boolean', defaultValue: false },
      { key: 'share_description', label: 'Bio', description: 'Share your profile bio.', kind: 'boolean', defaultValue: false },
      { key: 'share_profile_image_url', label: 'Primary profile image', description: 'Share only the currently saved primary image reference, not the gallery.', kind: 'boolean', defaultValue: false },
    ],
  },
  corpus: {
    domain: 'corpus',
    connectorId: 'native-corpus',
    envKey: 'CORPUS_CONFIG',
    title: 'Corpus runtime policy',
    description: 'Env-backed policy for corpus kind/projection, overwrite/delete, content size, and batch caps.',
    actionKeys: CORPUS_ACTIONS,
    defaultDangerousActions: actionDefaults(CORPUS_ACTIONS),
    fields: [
      { key: 'allowed_kinds', label: 'Allowed kinds', description: 'Corpus kinds allowed by runtime policy.', kind: 'stringList', defaultValue: ['knowledge', 'memory'], allowedValues: ['knowledge', 'memory'] },
      { key: 'allowed_context_projections', label: 'Allowed context projections', description: 'Context projection values allowed by runtime policy.', kind: 'stringList', defaultValue: ['content', 'index', 'none'], allowedValues: ['content', 'index', 'none'] },
      { key: 'allow_overwrite', label: 'Allow overwrite', description: 'Allow overwrite=true on corpus write payloads.', kind: 'boolean', defaultValue: true },
      { key: 'allow_delete', label: 'Allow delete', description: 'Allow corpus delete actions.', kind: 'boolean', defaultValue: true },
      { key: 'max_content_chars', label: 'Max content chars', description: 'Maximum corpus content length accepted for write/patch payloads.', kind: 'integer', defaultValue: 200000, min: 1, max: 1000000 },
      { key: 'max_batch_paths', label: 'Max batch paths', description: 'Maximum number of paths accepted in one batch request.', kind: 'integer', defaultValue: 100, min: 1, max: 1000 },
    ],
  },
  generate: {
    domain: 'generate',
    connectorId: 'native-generate',
    envKey: 'GENERATE_CONFIG',
    title: 'Generate runtime policy',
    description: 'Env-backed policy for generate actions, binding-set mutation, task mutation, scope, and source caps.',
    actionKeys: GENERATE_ACTIONS,
    defaultDangerousActions: actionDefaults(GENERATE_ACTIONS),
    fields: [
      { key: 'allowed_scopes', label: 'Allowed scopes', description: 'Generate activation/mutation scopes allowed by runtime policy.', kind: 'stringList', defaultValue: ['processor', 'user_default'], allowedValues: ['processor', 'user_default'] },
      { key: 'max_sources', label: 'Max sources', description: 'Maximum source count accepted by generate actions.', kind: 'integer', defaultValue: 20, min: 1, max: 1000 },
      { key: 'allow_binding_mutation', label: 'Allow binding mutation', description: 'Allow upsert/delete/activate binding-set actions.', kind: 'boolean', defaultValue: true },
      { key: 'allow_task_mutation', label: 'Allow task mutation', description: 'Allow mark/cancel/retry task mutation actions.', kind: 'boolean', defaultValue: true },
    ],
  },
  world: {
    domain: 'world',
    connectorId: 'native-world',
    envKey: 'WORLD_CONFIG',
    title: 'World runtime policy',
    description: 'Env-backed policy for world actions, binding-set mutation, search/open controls, and scope.',
    actionKeys: WORLD_ACTIONS,
    defaultDangerousActions: actionDefaults(WORLD_ACTIONS),
    fields: [
      { key: 'allowed_scopes', label: 'Allowed scopes', description: 'World activation/mutation scopes allowed by runtime policy.', kind: 'stringList', defaultValue: ['processor', 'user_default'], allowedValues: ['processor', 'user_default'] },
      { key: 'allow_binding_mutation', label: 'Allow binding mutation', description: 'Allow upsert/delete/activate binding-set actions.', kind: 'boolean', defaultValue: true },
      { key: 'allow_external_search', label: 'Allow external search', description: 'Allow world search/image_search actions.', kind: 'boolean', defaultValue: true },
      { key: 'allow_url_open', label: 'Allow URL open', description: 'Allow world open actions.', kind: 'boolean', defaultValue: true },
    ],
  },
  skills: {
    domain: 'skills',
    connectorId: 'native-skills',
    envKey: 'SKILLS_CONFIG',
    title: 'Skills runtime policy',
    description: 'Env-backed policy for Skill discovery scope and skill_manage actions.',
    actionKeys: [...SKILLS_ACTIONS],
    defaultDangerousActions: actionDefaults(SKILLS_ACTIONS),
    fields: [
      { key: 'allow_full_catalog_search', label: 'Allow full catalog search', description: 'Let skill_search rank every Skill in the catalog instead of only the processor-bound, approved subset. Discovery metadata only: it never grants invocation.', kind: 'boolean', defaultValue: true },
    ],
  },
  admin: {
    domain: 'admin',
    connectorId: 'native-admin',
    envKey: 'ADMIN_CONFIG',
    title: 'Admin runtime policy',
    description: 'Env-backed policy for the unified admin(action=...) runtime lifecycle control surface.',
    actionKeys: ADMIN_ACTIONS,
    defaultDangerousActions: actionDefaults(ADMIN_ACTIONS),
    fields: [
      { key: 'allow_runtime_control', label: 'Allow runtime control', description: 'Allow retained runtime lifecycle actions exposed through admin(action=...).', kind: 'boolean', defaultValue: true },
      { key: 'allow_backend_logs', label: 'Allow backend logs', description: 'Allow bounded backend log inspection through admin(action="backend_logs").', kind: 'boolean', defaultValue: true },
    ],
  },
  commons: {
    domain: 'commons',
    connectorId: 'native-commons',
    envKey: 'COMMONS_CONFIG',
    title: 'Commons participation',
    description: 'Control the AI tool in private, owner-approved spaces. This does not grant membership.',
    actionKeys: COMMONS_ACTIONS,
    defaultDangerousActions: actionDefaults(COMMONS_ACTIONS),
    fields: [
      { key: 'max_items', label: 'Page limit', description: 'Maximum posts, replies or notifications per AI request.', kind: 'integer', defaultValue: 15, min: 1, max: 40 },
    ],
  },
  kait: {
    domain: 'kait',
    connectorId: 'native-kait',
    envKey: 'KAIT_CONFIG',
    title: 'KAIT docs runtime policy',
    description: 'Env-backed policy for the read-only kait_docs documentation window: which documentation surfaces may be read and how much one response may return.',
    actionKeys: KAIT_ACTIONS,
    defaultDangerousActions: actionDefaults(KAIT_ACTIONS),
    fields: [
      { key: 'allowed_surfaces', label: 'Allowed surfaces', description: 'Documentation surfaces the kait_docs tool may read. internal is the KAIT DOCS owner surface; public is the repository docs surface.', kind: 'stringList', defaultValue: ['internal', 'public'], allowedValues: ['internal', 'public'] },
      { key: 'max_read_chars', label: 'Max read chars', description: 'Ceiling on the characters returned by one kait_docs fetch response.', kind: 'integer', defaultValue: 60000, min: 500, max: 200000 },
      { key: 'max_search_results', label: 'Max search results', description: 'Ceiling on the hits or documents returned by one kait_docs search or list response. A request limit may narrow it, never widen it.', kind: 'integer', defaultValue: 10, min: 1, max: 50 },
    ],
  },
}

export const NATIVE_POLICY_CONFIG_SPECS_BY_CONNECTOR_ID: Record<string, NativePolicyConfigSpec> = Object.fromEntries(
  Object.values(NATIVE_POLICY_CONFIG_SPECS).map((spec) => [spec.connectorId, spec]),
) as Record<string, NativePolicyConfigSpec>

const POLICY_SET = new Set<NativePolicyValue>(NATIVE_POLICY_VALUES)

const POLICY_RESTRICTIVENESS: Record<NativePolicyValue, number> = { allow: 0, ask: 1, deny: 2 }
const PLAN_POLICY_ACTION_ALIASES: Record<string, string> = {
  replace: 'set',
  show: 'get',
  status: 'get',
  create: 'set',
  add: 'append',
  add_steps: 'append',
  add_todo: 'append',
  todo_add: 'append',
  step: 'update',
  update_step: 'update',
  batch: 'update',
  batch_update: 'update',
  bulk_update: 'update',
  patch: 'update',
  edit: 'update',
  modify: 'update',
  todo_toggle: 'update',
  toggle_todo: 'update',
  complete_step: 'progress',
  advance: 'progress',
  goal_status: 'goal',
  reset: 'clear',
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function parseJsonObject(value: string): Record<string, unknown> | null {
  const trimmed = value.trim()
  if (!trimmed) return null
  try {
    const parsed = JSON.parse(trimmed) as unknown
    return isRecord(parsed) ? parsed : null
  } catch {
    return null
  }
}

function sourceRecord(value: unknown): Record<string, unknown> | null {
  if (typeof value === 'string') return parseJsonObject(value)
  return isRecord(value) ? value : null
}

function coerceBool(value: unknown, defaultValue: boolean): boolean {
  if (typeof value === 'boolean') return value
  if (typeof value === 'number') return value !== 0
  if (typeof value === 'string') {
    const normalized = value.trim().toLowerCase()
    if (['1', 'true', 'yes', 'y', 'on'].includes(normalized)) return true
    if (['0', 'false', 'no', 'n', 'off'].includes(normalized)) return false
  }
  return defaultValue
}

function coerceInteger(value: unknown, defaultValue: number, min = Number.MIN_SAFE_INTEGER, max = Number.MAX_SAFE_INTEGER): number {
  if (typeof value === 'boolean') return defaultValue
  const parsed = typeof value === 'number' ? value : typeof value === 'string' && value.trim() ? Number(value) : Number.NaN
  if (!Number.isFinite(parsed)) return defaultValue
  const integer = Math.trunc(parsed)
  return Math.max(min, Math.min(integer, max))
}

function normalizePolicy(value: unknown): NativePolicyValue {
  const normalized = String(value || '').trim().toLowerCase()
  return POLICY_SET.has(normalized as NativePolicyValue) ? normalized as NativePolicyValue : 'ask'
}

function mergeRestrictive(target: Record<string, NativePolicyValue>, action: string, policy: NativePolicyValue): void {
  const currentPolicy = target[action]
  if (!currentPolicy || POLICY_RESTRICTIVENESS[policy] > POLICY_RESTRICTIVENESS[currentPolicy]) {
    target[action] = policy
  }
}

// Keys JSON.parse can produce that must never be written back through plain assignment.
const UNSAFE_OBJECT_KEYS = new Set(['__proto__', 'constructor', 'prototype'])

/**
 * Mirrors the backend parser (native_connectors._normalize_dangerous_actions):
 * rows for actions this spec lists are normalized (Plan aliases migrate, the
 * strictest spelling wins), rows for non-configurable actions are dropped, and
 * every other row is KEPT with its policy normalized. The backend honours rows
 * Studio does not list, so dropping one on save would relax it (fail-open).
 */
function normalizeDangerousActions(value: unknown, spec: NativePolicyConfigSpec): Record<string, NativePolicyValue> {
  const source = isRecord(value) ? value : {}
  const allowedActions = new Set(Object.keys(spec.defaultDangerousActions))
  const nonConfigurable = new Set(spec.nonConfigurableActionKeys || [])
  const migrated: Record<string, NativePolicyValue> = {}
  const preserved: Record<string, NativePolicyValue> = {}

  for (const [key, policy] of Object.entries(source)) {
    const storedAction = key.trim().toLowerCase()
    if (!storedAction || UNSAFE_OBJECT_KEYS.has(storedAction)) continue
    const rawAction = storedAction.replace(/-/g, '_')
    const action = spec.domain === 'plan'
      ? PLAN_POLICY_ACTION_ALIASES[rawAction] || rawAction
      : rawAction
    if (nonConfigurable.has(action) || nonConfigurable.has(storedAction)) continue
    if (allowedActions.has(action)) {
      mergeRestrictive(migrated, action, normalizePolicy(policy))
    } else {
      mergeRestrictive(preserved, storedAction, normalizePolicy(policy))
    }
  }

  return { ...spec.defaultDangerousActions, ...migrated, ...preserved }
}

function defaultListForField(field: NativePolicyFieldSpec): string[] {
  return Array.isArray(field.defaultValue) ? [...field.defaultValue] : []
}

function isExplicitEmptyListValue(value: unknown): boolean {
  if (Array.isArray(value)) return value.length === 0
  if (typeof value === 'string') return value.trim().length === 0
  return false
}

function normalizeStringList(value: unknown, field: NativePolicyFieldSpec): string[] {
  const defaultValue = defaultListForField(field)
  const rawValues = typeof value === 'string'
    ? value.split(/\r?\n|,/)
    : Array.isArray(value)
      ? value
      : defaultValue
  const allowedValues = field.allowedValues ? new Set(field.allowedValues.map((item) => item.toLowerCase())) : null
  const normalized: string[] = []
  const seen = new Set<string>()

  for (const item of rawValues) {
    if (typeof item !== 'string') continue
    const text = item.trim()
    if (!text) continue
    const candidate = allowedValues ? text.toLowerCase() : text
    if (allowedValues && !allowedValues.has(candidate)) continue
    if (seen.has(candidate)) continue
    seen.add(candidate)
    normalized.push(candidate)
  }

  if (normalized.length > 0) return normalized
  if (field.emptyListMeansNone && isExplicitEmptyListValue(value)) {
    // Explicit "block everything". Absent/undefined and unparsable values keep
    // falling back to the default, so an unset field still means the default.
    return []
  }
  return defaultValue
}

function enumFallbackFor(field: NativePolicyFieldSpec): string | null {
  const allowed = field.allowedValues || []
  return field.enumFallback && allowed.includes(field.enumFallback) ? field.enumFallback : null
}

/**
 * Mirrors the backend closed-choice parser (native_connectors._normalize_enum):
 * absent/blank keeps the default, a known value is kept, anything else fails
 * closed to the declared fallback. Without a usable fallback an unknown value is
 * kept as stored instead of being replaced by a looser default.
 */
function normalizeEnum(value: unknown, field: NativePolicyFieldSpec): unknown {
  const defaultValue = String(field.defaultValue ?? '')
  if (value === undefined || value === null || (typeof value === 'string' && !value.trim())) return defaultValue
  const fallback = enumFallbackFor(field)
  if (typeof value !== 'string') return fallback ?? value
  const normalized = value.trim().toLowerCase()
  if ((field.allowedValues || []).includes(normalized)) return normalized
  return fallback ?? value
}

function normalizeFieldValue(value: unknown, field: NativePolicyFieldSpec): unknown {
  if (field.kind === 'boolean') return coerceBool(value, Boolean(field.defaultValue))
  if (field.kind === 'integer') return coerceInteger(value, Number(field.defaultValue), field.min, field.max)
  if (field.kind === 'enum') return normalizeEnum(value, field)
  return normalizeStringList(value, field)
}

function defaultConfigForSpec(spec: NativePolicyConfigSpec): NativePolicyConfigContract {
  const config: NativePolicyConfigContract = {
    enabled: spec.enabledDefault ?? true,
    dangerous_actions: { ...spec.defaultDangerousActions },
  }
  for (const field of spec.fields) {
    config[field.key] = Array.isArray(field.defaultValue) ? [...field.defaultValue] : field.defaultValue
  }
  return config
}

export function getNativePolicyConfigSpec(domain: string): NativePolicyConfigSpec | null {
  return NATIVE_POLICY_CONFIG_SPECS[domain] || null
}

export function getNativePolicyConfigSpecByConnectorId(connectorId: string | null | undefined): NativePolicyConfigSpec | null {
  if (!connectorId) return null
  return NATIVE_POLICY_CONFIG_SPECS_BY_CONNECTOR_ID[connectorId] || null
}

export function getNativePolicyConfigSpecForConnector(connector: unknown): NativePolicyConfigSpec | null {
  if (!isRecord(connector)) return null
  const metadata = isRecord(connector.metadata) ? connector.metadata : {}
  const connectorId = String(connector.connector_id || connector.id || metadata.connector_id || '').trim()
  const domain = String(metadata.native_tool_domain || metadata.tool_domain || metadata.domain || '').trim()
  const staticSpec = getNativePolicyConfigSpecByConnectorId(connectorId) || getNativePolicyConfigSpec(domain)
  if (!staticSpec) return null
  return metadata.policy_config === undefined ? staticSpec : applyNativePolicyDescriptor(staticSpec, metadata.policy_config)
}

// --- Backend policy descriptor (`metadata.policy_config`) -------------------

const NATIVE_POLICY_DESCRIPTOR_VERSION = 1

function stringArray(value: unknown): string[] | null {
  if (!Array.isArray(value)) return null
  return value.every((item) => typeof item === 'string') ? value as string[] : null
}

function finiteNumber(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined
}

function descriptorField(raw: unknown, known: NativePolicyFieldSpec | undefined): NativePolicyFieldSpec | null {
  if (!isRecord(raw) || typeof raw.key !== 'string' || !raw.key.trim()) return null
  const key = raw.key.trim()
  const base = {
    key,
    label: known?.label ?? humanizeNativePolicyToken(key),
    description: known?.description ?? '',
  }
  switch (raw.kind) {
    case 'boolean':
      return typeof raw.default === 'boolean' ? { ...base, kind: 'boolean', defaultValue: raw.default } : null
    case 'integer': {
      const defaultValue = finiteNumber(raw.default)
      if (defaultValue === undefined) return null
      return { ...base, kind: 'integer', defaultValue, min: finiteNumber(raw.min), max: finiteNumber(raw.max) }
    }
    case 'stringList': {
      const defaultValue = stringArray(raw.default)
      if (!defaultValue) return null
      const allowedValues = raw.allowed_values === undefined ? undefined : stringArray(raw.allowed_values)
      if (allowedValues === null) return null
      const emptyListMeansNone = raw.empty_means_none === true
      return {
        ...base,
        kind: 'stringList',
        defaultValue: [...defaultValue],
        ...(allowedValues ? { allowedValues: [...allowedValues] } : {}),
        ...(emptyListMeansNone ? { emptyListMeansNone } : {}),
        ...(emptyListMeansNone && known?.emptyListWarning ? { emptyListWarning: known.emptyListWarning } : {}),
      }
    }
    case 'enum': {
      const allowedValues = stringArray(raw.allowed_values)
      // A closed choice is only editable when both its default and its
      // fail-closed fallback are real options.
      if (!allowedValues || allowedValues.length === 0) return null
      if (typeof raw.default !== 'string' || !allowedValues.includes(raw.default)) return null
      if (typeof raw.fallback !== 'string' || !allowedValues.includes(raw.fallback)) return null
      return {
        ...base,
        kind: 'enum',
        defaultValue: raw.default,
        allowedValues: [...allowedValues],
        enumFallback: raw.fallback,
        // Studio-owned warnings survive the backend block, like the labels.
        ...(known?.valueWarning && known.valueWarningWhen
          ? { valueWarningWhen: [...known.valueWarningWhen], valueWarning: known.valueWarning }
          : {}),
      }
    }
    default:
      // A kind this panel cannot edit is not offered; its stored value is kept on save.
      return null
  }
}

function buildSpecFromDescriptor(spec: NativePolicyConfigSpec, descriptor: unknown): NativePolicyConfigSpec | null {
  if (!isRecord(descriptor)) return null
  if (descriptor.contract_version !== NATIVE_POLICY_DESCRIPTOR_VERSION) return null
  if (descriptor.connector_id !== spec.connectorId || descriptor.config_key !== spec.envKey) return null
  const policyValues = descriptor.policy_values === undefined ? [...NATIVE_POLICY_VALUES] : stringArray(descriptor.policy_values)
  if (!policyValues || policyValues.some((value) => !POLICY_SET.has(value as NativePolicyValue))) return null
  if (!Array.isArray(descriptor.actions)) return null
  const nonConfigurable = descriptor.non_configurable_actions === undefined ? [] : stringArray(descriptor.non_configurable_actions)
  const stops = descriptor.stop_actions === undefined ? [] : stringArray(descriptor.stop_actions)
  if (!nonConfigurable || !stops) return null
  const nonConfigurableSet = new Set(nonConfigurable)

  const actionKeys: string[] = []
  const defaultDangerousActions: Record<string, NativePolicyValue> = {}
  for (const row of descriptor.actions) {
    if (!isRecord(row) || typeof row.action !== 'string') continue
    const action = row.action.trim()
    if (!action || nonConfigurableSet.has(action) || action in defaultDangerousActions) continue
    actionKeys.push(action)
    defaultDangerousActions[action] = normalizePolicy(row.default)
  }

  const knownFields = new Map(spec.fields.map((field) => [field.key, field]))
  const fields = (Array.isArray(descriptor.fields) ? descriptor.fields : [])
    .map((raw) => descriptorField(raw, isRecord(raw) && typeof raw.key === 'string' ? knownFields.get(raw.key.trim()) : undefined))
    .filter((field): field is NativePolicyFieldSpec => field !== null)

  return {
    ...spec,
    actionKeys,
    defaultDangerousActions,
    nonConfigurableActionKeys: nonConfigurable,
    stopActionKeys: stops,
    enabledDefault: typeof descriptor.enabled_default === 'boolean' ? descriptor.enabled_default : spec.enabledDefault,
    fields,
  }
}

const descriptorSpecCache = new WeakMap<NativePolicyConfigSpec, Map<string, NativePolicyConfigSpec>>()
const DESCRIPTOR_CACHE_LIMIT = 16

/**
 * Returns `spec` with its action rows, stop/observe exclusions and typed fields
 * taken from the backend's `metadata.policy_config` block, so the runtime
 * policy owner decides what the panel offers. Studio keeps its own title,
 * labels and descriptions. An unusable block (other connector, other contract
 * version, malformed) leaves the static spec. Equal content returns the same
 * object, so a re-rendered parent never makes the panel reload its config.
 */
export function applyNativePolicyDescriptor(spec: NativePolicyConfigSpec, descriptor: unknown): NativePolicyConfigSpec {
  let cacheKey: string
  try {
    cacheKey = JSON.stringify(descriptor) ?? ''
  } catch {
    return spec
  }
  let cache = descriptorSpecCache.get(spec)
  const cached = cache?.get(cacheKey)
  if (cached) return cached
  const derived = buildSpecFromDescriptor(spec, descriptor) || spec
  if (!cache) {
    cache = new Map()
    descriptorSpecCache.set(spec, cache)
  }
  if (cache.size >= DESCRIPTOR_CACHE_LIMIT) cache.clear()
  cache.set(cacheKey, derived)
  return derived
}

export function normalizeNativePolicyConfig(value: unknown, spec: NativePolicyConfigSpec): NativePolicyConfigContract {
  const source = sourceRecord(value)
  const defaults = defaultConfigForSpec(spec)
  if (!source) return defaults

  const normalized: NativePolicyConfigContract = {
    enabled: coerceBool(source.enabled, defaults.enabled),
    dangerous_actions: normalizeDangerousActions(source.dangerous_actions, spec),
  }

  for (const field of spec.fields) {
    normalized[field.key] = normalizeFieldValue(source[field.key], field)
  }

  // Fields this spec does not describe (added by a newer backend, or not
  // editable here) are carried through unchanged; the backend ignores what it
  // does not know, but dropping a field it does know would silently reset it.
  for (const [key, fieldValue] of Object.entries(source)) {
    if (UNSAFE_OBJECT_KEYS.has(key) || Object.prototype.hasOwnProperty.call(normalized, key)) continue
    if (fieldValue === undefined) continue
    normalized[key] = fieldValue
  }

  return normalized
}

export function parseNativePolicyConfigValue(
  spec: NativePolicyConfigSpec,
  value: string | null | undefined,
): NativePolicyConfigContract {
  if (typeof value !== 'string' || !value.trim()) return normalizeNativePolicyConfig(null, spec)
  return normalizeNativePolicyConfig(value, spec)
}

export function serializeNativePolicyConfig(config: NativePolicyConfigContract, spec: NativePolicyConfigSpec): string {
  return JSON.stringify(normalizeNativePolicyConfig(config, spec))
}

export function stringifyNativePolicyList(value: unknown): string {
  if (!Array.isArray(value)) return ''
  return value.filter((item): item is string => typeof item === 'string' && item.trim().length > 0).join('\n')
}

export function parseNativePolicyListText(field: NativePolicyFieldSpec, value: string): string[] {
  return normalizeStringList(value, field)
}

export function humanizeNativePolicyToken(value: string): string {
  return value
    .split('_')
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ')
}

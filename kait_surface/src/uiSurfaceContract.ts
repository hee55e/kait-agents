/**
 * Typed view of the `kait-ui` wire declaration.
 *
 * The declaration itself lives in `kait_os_main/contracts/ui_surface.json` because two runtimes must
 * read it: this renderer and the backend system-prompt projection. A number written here would be a
 * constraint the JSON does not own, so the prompt could never learn it and the renderer would enforce
 * something the model was never told — the exact way a prompt and a renderer drift apart.
 *
 * This file adds no constraints of its own. It narrows the JSON into types and fails loudly at load
 * if the declaration is not usable.
 */
import raw from '../../kait_os_main/contracts/ui_surface.json'

export const UI_SURFACE_LANGUAGE: string = raw.language
export const UI_SURFACE_WIRE_VERSION: number = raw.wireVersion
export const MAX_UI_PAYLOAD_BYTES: number = raw.maxPayloadBytes
export const UI_SURFACE_FRAME = raw.frame
export const UI_SURFACE_SANDBOX: string = raw.sandbox.join(' ')
export const UI_SURFACE_MAX_SENDS: number = raw.maxSends
export const UI_SURFACE_CSP: string = raw.contentSecurityPolicy
export const UI_SURFACE_INTERACTION = raw.interaction
export const UI_SURFACE_STATE = raw.state
export const UI_SURFACE_THEME = raw.theme

export const UI_SURFACE_BRIDGE = raw.bridge
export const UI_SURFACE_GLOBAL_NAME: string = raw.bridge.globalName
export const UI_SURFACE_SEND_METHOD: string = raw.bridge.sendMethod
export const UI_SURFACE_SEND_TEXT_MAX_LENGTH: number = raw.bridge.sendTextMaxLength
export const UI_SURFACE_SEND_TYPE: string = raw.bridge.childToParent.send.type
export const UI_SURFACE_RESIZE_TYPE: string = raw.bridge.childToParent.resize.type
export const UI_SURFACE_SPENT_TYPE: string = raw.bridge.parentToChild.spent.type
export const UI_SURFACE_STATE_TYPE: string = raw.bridge.childToParent.state.type
export const UI_SURFACE_STATE_RESTORE_TYPE: string = raw.bridge.parentToChild.stateRestore.type

export const UI_SURFACE_ASSET_ATTRIBUTE: string = raw.assets.attribute
export const UI_SURFACE_ASSET_RESOLVE_NAME: string = raw.assets.resolveInFragment
export const UI_SURFACE_ASSET_MAX_COUNT: number = raw.assets.maxAssets
export const UI_SURFACE_ASSET_MAX_BYTES: number = raw.assets.maxAssetBytes
export const UI_SURFACE_ASSET_PREFIXES: readonly string[] = raw.assets.allowedPrefixes
export const UI_SURFACE_ASSET_SCHEMES: readonly string[] = raw.assets.allowedSchemes
export const UI_SURFACE_ASSET_REQUEST_TYPE: string = raw.assets.messages.request.type
export const UI_SURFACE_ASSET_DELIVER_TYPE: string = raw.assets.messages.deliver.type
export const UI_SURFACE_ASSET_FAILED_TYPE: string = raw.assets.messages.failed.type

/**
 * Reject a declaration this build cannot honour. Without this, a contract edit that renamed a
 * message type would leave the renderer posting a string the child never listens for, and the card
 * would simply stop working with nothing in the console to explain it.
 */
function assertContractIsReadable(): void {
  const frame = UI_SURFACE_FRAME
  if (!(frame.minHeightPx > 0) || !(frame.maxHeightPx >= frame.minHeightPx)) {
    throw new Error('ui_surface.json: frame height bounds are not a usable range')
  }
  if (!(frame.defaultHeightPx >= frame.minHeightPx && frame.defaultHeightPx <= frame.maxHeightPx)) {
    throw new Error('ui_surface.json: default frame height is outside the declared bounds')
  }
  // `allow-same-origin` would let the fragment reach the host page's storage and DOM. The whole
  // safety story of this surface is that it cannot, so a contract that grants it is rejected here
  // rather than trusted.
  if (raw.sandbox.includes('allow-same-origin')) {
    throw new Error('ui_surface.json: allow-same-origin defeats the sandbox for model-authored HTML')
  }
  if (!raw.sandbox.includes('allow-scripts')) {
    throw new Error('ui_surface.json: allow-scripts is required for the card to be pressable')
  }
  for (const [name, message] of Object.entries(raw.bridge.childToParent)) {
    for (const key of message.requiredKeys) {
      if (!message.keys.includes(key)) {
        throw new Error(`ui_surface.json: bridge message ${name} requires undeclared key ${key}`)
      }
    }
  }
  if (!(UI_SURFACE_SEND_TEXT_MAX_LENGTH > 0)) {
    throw new Error('ui_surface.json: send text bound must be positive')
  }

  // The sandbox denies storage and host-page access on its own, but it does not stop the frame from
  // making outbound requests: a sandboxed `srcdoc` frame still reached a local server in three
  // different ways (fetch, no-cors fetch, image beacon) during measurement. `deniedCapabilities`
  // promised `network`, so the policy that actually enforces it must be declared and must be real.
  const csp = UI_SURFACE_CSP
  if (typeof csp !== 'string' || !csp.trim()) {
    throw new Error('ui_surface.json: contentSecurityPolicy is required to deny network access')
  }
  const directives = new Map<string, string>()
  for (const part of csp.split(';')) {
    const trimmed = part.trim()
    if (!trimmed) continue
    const [name, ...values] = trimmed.split(/\s+/)
    directives.set(name.toLowerCase(), values.join(' '))
  }
  const denied = (name: string) => {
    const value = directives.get(name)
    return value === undefined ? directives.get('default-src') === "'none'" : value === "'none'"
  }
  for (const name of ['connect-src', 'form-action', 'base-uri', 'frame-src', 'object-src']) {
    if (!denied(name)) {
      throw new Error(`ui_surface.json: contentSecurityPolicy must deny ${name} for a model-authored card`)
    }
  }
  // `allow-scripts` in the sandbox list is useless if the policy forbids the inline script the card
  // is built from, and the press would silently stop working.
  if (!/script-src[^;]*'unsafe-inline'/.test(csp)) {
    throw new Error("ui_surface.json: contentSecurityPolicy must allow inline script for the card to be pressable")
  }
  if (!/style-src[^;]*'unsafe-inline'/.test(csp)) {
    throw new Error('ui_surface.json: contentSecurityPolicy must allow inline style for the card to render')
  }

  // A card that sends on every local change cannot hold the state a slider needs: the first drag
  // would spend the card's sends before the Owner finished choosing. The declaration must keep
  // local state and dispatch distinct, or the guidance and the renderer disagree about what a
  // press means.
  if (UI_SURFACE_INTERACTION.localStateSends !== false) {
    throw new Error('ui_surface.json: local state changes must not send; dispatch must be explicit')
  }
  if (UI_SURFACE_INTERACTION.dispatchIsExplicit !== true) {
    throw new Error('ui_surface.json: dispatchIsExplicit must be true for a card with bounded sends')
  }
  // A streaming reply rebuilds the frame document as the fragment grows. If the renderer did not
  // carry the Owner's control values across that rebuild, a slider they moved would snap back on
  // the next token. The declaration and the renderer must agree that this is the contract.
  if (UI_SURFACE_INTERACTION.preservesStateAcrossUpdates !== true) {
    throw new Error('ui_surface.json: preservesStateAcrossUpdates must be true for a streaming card')
  }
  if (!(UI_SURFACE_STATE.maxEntries > 0) || !(UI_SURFACE_STATE.maxValueLength > 0)) {
    throw new Error('ui_surface.json: state bounds must be positive')
  }
  // A card that could send forever would type an unbounded stream of messages into the Owner's
  // conversation from one reply. The bound is declared here, so the prompt and the renderer quote
  // the same number instead of each carrying its own.
  if (!Number.isInteger(UI_SURFACE_MAX_SENDS) || UI_SURFACE_MAX_SENDS < 1) {
    throw new Error('ui_surface.json: maxSends must be a positive integer')
  }

  // The frame is opaque-origin, so it cannot inherit the host stylesheet. The theme it should
  // paint must be declared here, together with the token names the fragment is told to use.
  const theme = UI_SURFACE_THEME
  if (!theme.attribute || !Array.isArray(theme.values) || theme.values.length === 0) {
    throw new Error('ui_surface.json: theme must declare an attribute and at least one value')
  }
  if (!theme.values.includes(theme.default)) {
    throw new Error('ui_surface.json: theme default must be one of the declared values')
  }
  for (const [role, token] of Object.entries(theme.tokens)) {
    if (typeof token !== 'string' || !token.startsWith('--')) {
      throw new Error(`ui_surface.json: theme token ${role} must be a CSS custom property`)
    }
  }

  // The asset bridge exists so a card can show a real image without the frame gaining network
  // access. Measured: a sandboxed srcdoc frame reached a local server through fetch, no-cors fetch
  // and an image beacon, so `connect-src 'none'` is the property that makes the bridge necessary
  // rather than convenient. A contract that opened it would let the fragment fetch on its own and
  // the parent-side proxy would be dead code with a false promise attached.
  const assets = raw.assets
  if (!assets || typeof assets !== 'object') {
    throw new Error('ui_surface.json: assets declaration is required for the asset bridge')
  }
  if (typeof assets.attribute !== 'string' || !assets.attribute.trim()) {
    throw new Error('ui_surface.json: assets.attribute must name the element attribute')
  }
  if (typeof assets.resolveInFragment !== 'string' || !assets.resolveInFragment.trim()) {
    throw new Error('ui_surface.json: assets.resolveInFragment must name the fragment helper')
  }
  if (!(assets.maxAssets > 0) || !(assets.maxAssetBytes > 0)) {
    throw new Error('ui_surface.json: asset count and byte bounds must be positive')
  }
  if (!Array.isArray(assets.allowedPrefixes) || assets.allowedPrefixes.length === 0) {
    throw new Error('ui_surface.json: assets.allowedPrefixes must be a non-empty list')
  }
  // The bridge is only honest while the frame cannot fetch for itself.
  if (!denied('connect-src')) {
    throw new Error('ui_surface.json: the asset bridge requires connect-src to stay denied')
  }
  for (const [name, message] of Object.entries(assets.messages ?? {})) {
    if (typeof message.type !== 'string' || !message.type.trim()) {
      throw new Error(`ui_surface.json: asset message ${name} has no type`)
    }
    for (const key of message.requiredKeys) {
      if (!message.keys.includes(key)) {
        throw new Error(`ui_surface.json: asset message ${name} requires undeclared key ${key}`)
      }
    }
  }
}

assertContractIsReadable()

// Which chrome.* APIs this service worker really has.
//
// The owner's browser loads this folder with "Load unpacked". After an update the pages and
// files on disk are new, but the browser may keep running the service worker with the manifest
// (and so the permissions) it read when the extension was last loaded. A v2 worker without
// `tabGroups`, `nativeMessaging` or `alarms` must not throw at the top level: it reports
// "reload required" (badge "!", popup notice, and `capabilities` in its hello to KAIT).

export const REQUIRED_CAPABILITIES = Object.freeze(['debugger', 'tabs', 'windows', 'tabGroups', 'nativeMessaging', 'alarms']);

export function readCapabilities(api = globalThis.chrome) {
  const present = [];
  const has = (object, name) => Boolean(object) && typeof object[name] === 'function';
  if (has(api?.debugger, 'attach') && has(api?.debugger, 'sendCommand')) present.push('debugger');
  if (has(api?.tabs, 'query') && has(api?.tabs, 'create')) present.push('tabs');
  if (has(api?.windows, 'create')) present.push('windows');
  if (has(api?.tabGroups, 'update') && has(api?.tabs, 'group') && has(api?.tabs, 'ungroup')) present.push('tabGroups');
  if (has(api?.runtime, 'connectNative')) present.push('nativeMessaging');
  if (has(api?.alarms, 'create')) present.push('alarms');
  if (api?.storage?.local) present.push('storage');
  const missing = REQUIRED_CAPABILITIES.filter((name) => !present.includes(name));
  return Object.freeze({ list: Object.freeze(present), missing: Object.freeze(missing), reloadRequired: missing.length > 0 });
}

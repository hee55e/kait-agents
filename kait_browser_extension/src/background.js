// Service worker: wires chrome.* to the connector (control plane, connector.js), the KAIT
// workspaces (window + tab group, agent_group.js) and each session's relay connection
// (relay_session.js), and serves the extension's own pages (connect page, popup).
//
// Everything here must survive running with an older manifest's permissions (the owner has not
// reloaded the unpacked extension yet): missing APIs are reported as "reload required", never
// thrown at the top level. Listeners are registered synchronously, as MV3 requires.

import { DEFAULT_TITLES, WorkspaceManager } from './agent_group.js';
import { detectBrowserBrand, productString } from './browser_brand.js';
import { readCapabilities } from './capabilities.js';
import { parseConnectFragment } from './connect_params.js';
import { Connector, NativeHost } from './connector.js';
import { CONTROL_PROTOCOL_VERSION, OWNER_STOP_REASON } from './connector_protocol.js';
import { RelaySession } from './relay_session.js';
import { isShareableUrl } from './tab_rules.js';
import { TrustStore, defaultKeyStore, migrateLegacyPrefs } from './trust_store.js';

const TICK_ALARM = 'kait-connector-tick';

function log(...args) {
  console.warn('[KAIT Connector]', ...args);
}

const capabilities = readCapabilities(globalThis.chrome);
const extensionVersion = chrome.runtime.getManifest().version;

function storageArea(area) {
  if (!area) {
    const memory = new Map();
    return {
      get: async (key) => (memory.has(key) ? { [key]: memory.get(key) } : {}),
      set: async (items) => {
        for (const [key, value] of Object.entries(items)) memory.set(key, value);
      },
      remove: async (key) => {
        memory.delete(key);
      },
    };
  }
  return {
    get: (keys) => area.get(keys),
    set: (items) => area.set(items),
    remove: (keys) => area.remove(keys),
  };
}

const localArea = storageArea(chrome.storage.local);
// Per browser session: cleared when the browser restarts, kept across service worker restarts.
const browserSessionArea = storageArea(chrome.storage.session);

const message = (key, fallback, substitutions) => {
  try {
    return chrome.i18n.getMessage(key, substitutions) || fallback;
  } catch {
    return fallback;
  }
};

const titles = {
  active: DEFAULT_TITLES.active,
  resting: message('groupTitleResting', DEFAULT_TITLES.resting),
  disconnected: message('groupTitleDisconnected', DEFAULT_TITLES.disconnected),
};

// Promise-based chrome.* surface. `async` wrappers turn a missing API into a rejection.
const chromeApi = {
  debugger: {
    attach: (target, version) => chrome.debugger.attach(target, version),
    detach: (target) => chrome.debugger.detach(target),
    sendCommand: (target, method, params) => chrome.debugger.sendCommand(target, method, params),
    getTargets: () => chrome.debugger.getTargets(),
  },
  tabs: {
    get: (tabId) => chrome.tabs.get(tabId),
    query: (query) => chrome.tabs.query(query),
    create: (props) => chrome.tabs.create(props),
    remove: (tabIds) => chrome.tabs.remove(tabIds),
    update: (tabId, props) => chrome.tabs.update(tabId, props),
    move: (tabIds, props) => chrome.tabs.move(tabIds, props),
    group: async (options) => chrome.tabs.group(options),
    ungroup: async (tabIds) => chrome.tabs.ungroup(tabIds),
  },
  windows: {
    create: (props) => chrome.windows.create(props),
    remove: (windowId) => chrome.windows.remove(windowId),
    get: (windowId) => chrome.windows.get(windowId),
  },
  tabGroups: {
    get: async (groupId) => chrome.tabGroups.get(groupId),
    query: async (query) => chrome.tabGroups.query(query),
    update: async (groupId, props) => chrome.tabGroups.update(groupId, props),
  },
};

/** Who we are for KAIT: Chrome and Edge run this same extension. */
async function browserInfo() {
  const userAgent = navigator.userAgent;
  let brands = [];
  const data = navigator.userAgentData;
  if (data && typeof data.getHighEntropyValues === 'function') {
    try {
      const values = await data.getHighEntropyValues(['fullVersionList']);
      brands = values.fullVersionList || [];
    } catch (error) {
      log('reading the browser version failed', error);
    }
  }
  const brand = detectBrowserBrand({ brands, userAgent });
  return { userAgent, product: productString(brand), family: brand.family };
}

/** "Allow access to file URLs" (uploads of local files need it); null when unknown. */
async function fileSchemeAccess() {
  try {
    const allowed = await chrome.extension.isAllowedFileSchemeAccess();
    return typeof allowed === 'boolean' ? allowed : null;
  } catch (error) {
    log('reading file URL access failed', error);
    return null;
  }
}

let connector = null;

const workspaces = new WorkspaceManager({
  chromeApi,
  sessionStore: browserSessionArea,
  localStore: localArea,
  isShareableUrl,
  titles,
  log,
  onShare: (sessionKey, tabId, origin) => {
    const session = connector?.sessionByKey(sessionKey);
    if (session) session.shareTab(tabId, origin);
  },
  onUnshare: (sessionKey, tabId, reason) => {
    const session = connector?.sessionByKey(sessionKey);
    if (session) session.unshareTab(tabId, reason);
  },
  onWorkspaceClosed: (sessionKey) => connector?.onWorkspaceClosed(sessionKey),
});

const native = new NativeHost({
  connectNative: capabilities.list.includes('nativeMessaging') ? (name) => chrome.runtime.connectNative(name) : null,
  lastError: () => chrome.runtime.lastError?.message ?? null,
  onEndpoints: (endpoints) => connector?.onEndpoints(endpoints),
  onChange: () => {
    refresh();
    connector?.nativeChanged();
  },
  log,
});

connector = new Connector({
  WebSocketImpl: WebSocket,
  trustStore: new TrustStore({ storage: localArea, keyStore: defaultKeyStore() }),
  storage: localArea,
  workspaces,
  native,
  extensionId: chrome.runtime.id,
  extensionVersion,
  capabilities,
  browserInfo,
  fileAccess: fileSchemeAccess,
  onChange: () => refresh(),
  log,
  createRelaySession: (options) => new RelaySession({ chromeApi, WebSocketImpl: WebSocket, log, onChange: () => refresh(), ...options }),
});

// ------------------------------------------------------------------------ badge & pages
let reloadWhenIdle = false;

async function renderBadge() {
  const status = connector.status();
  let text = '';
  let color = '#5f6368';
  let title = message('badgeNotPaired', 'KAIT Browser Connector');
  const tabs = status.sessions.reduce((sum, session) => sum + session.tabs, 0);
  if (status.reloadRequired) {
    text = '!';
    color = '#b3261e';
    title = message('badgeReload', 'KAIT Browser Connector: reload required');
  } else if (status.paused) {
    text = '||';
    color = '#b3261e';
    title = message('badgePaused', 'KAIT is stopped in this browser');
  } else if (status.sessions.length) {
    text = String(tabs);
    color = '#0b57d0';
    title = message('badgeWorking', `KAIT is working (${tabs} tabs)`, [String(tabs)]);
  } else if (status.trusts.some((trust) => trust.connected)) {
    title = message('badgeConnected', 'KAIT Browser Connector: connected');
  } else if (status.trusts.length) {
    title = message('badgeWaiting', 'KAIT Browser Connector: waiting for KAIT');
  }
  await chrome.action.setBadgeBackgroundColor({ color });
  await chrome.action.setBadgeText({ text });
  await chrome.action.setTitle({ title });
}

function refresh() {
  if (!connector) return;
  renderBadge().catch((error) => log('badge update failed', error));
  chrome.runtime.sendMessage({ type: 'statusChanged' }).catch(() => {
    // No extension page is open to receive the notification; nothing to update.
  });
  if (reloadWhenIdle && connector.sessions.size === 0) {
    chrome.runtime.reload();
  }
}

function isOwnPage(sender) {
  return sender && sender.id === chrome.runtime.id && typeof sender.url === 'string' && sender.url.startsWith(chrome.runtime.getURL('ui/'));
}

async function isOnToolbar() {
  try {
    const settings = await chrome.action.getUserSettings();
    return typeof settings?.isOnToolbar === 'boolean' ? settings.isOnToolbar : null;
  } catch {
    return null;
  }
}

async function currentTabInfo(tabId) {
  if (!Number.isInteger(tabId)) return null;
  let tab;
  try {
    tab = await chrome.tabs.get(tabId);
  } catch {
    return null;
  }
  const url = tab.pendingUrl || tab.url || '';
  const member = workspaces.members.get(tabId);
  return {
    tabId,
    shareable: isShareableUrl(url),
    shared: Boolean(member),
    origin: member ? member.origin : null,
    popup: member ? member.popup : false,
  };
}

async function handlePageMessage(request, sender) {
  switch (request.type) {
    case 'getProtocol':
      return { protocol: CONTROL_PROTOCOL_VERSION, reloadRequired: capabilities.reloadRequired, missing: [...capabilities.missing] };
    case 'getStatus':
      return { ...connector.status(), currentTab: await currentTabInfo(request.tabId) };
    case 'connectHints': {
      const [helper, pinned, fileAccess] = await Promise.all([native.ping(1_500), isOnToolbar(), fileSchemeAccess()]);
      return { helper, pinned, fileAccess };
    }
    case 'pair': {
      const params = parseConnectFragment(request.fragment);
      if (params.mode !== 'pair') throw new Error('This page is not a pairing request.');
      return connector.pair(params, request.decision === 'denied' ? 'denied' : 'approved');
    }
    case 'resume': {
      const params = parseConnectFragment(request.fragment);
      if (params.mode !== 'resume') throw new Error('This page is not a reconnect request.');
      return connector.resume(params);
    }
    case 'stop':
      await connector.stopAll(OWNER_STOP_REASON.POPUP_STOP);
      return {};
    case 'allowAgain':
      await connector.resumeOwner();
      return {};
    case 'revokeTrust':
      return connector.revokeTrust(String(request.trustId || ''));
    case 'forgetTrust':
      await connector.forgetTrust(String(request.trustId || ''));
      return {};
    case 'sendTab':
      if (!Number.isInteger(request.tabId)) throw new Error('No tab.');
      if (sender.tab && sender.tab.id === request.tabId) throw new Error('This page cannot be shared.');
      await workspaces.sendTabToWorkspace(request.tabId, request.wsId);
      refresh();
      return {};
    case 'removeTab':
      if (!Number.isInteger(request.tabId)) throw new Error('No tab.');
      await workspaces.removeTabFromWorkspace(request.tabId);
      refresh();
      return {};
    case 'adoptGroup':
      if (!Number.isInteger(request.groupId)) throw new Error('No group.');
      await workspaces.adoptGroup(request.groupId);
      refresh();
      return {};
    case 'setPolicy':
      await connector.setPolicy(request.policy ?? {});
      return {};
    default:
      throw new Error('Unknown request.');
  }
}

// ------------------------------------------------------------------ bootstrap & events
// A service worker restart loses every session. Any debugger this extension still holds
// belongs to such a lost session: release it so no tab stays under control without one.
async function releaseOrphanedDebuggers() {
  const targets = await chrome.debugger.getTargets();
  for (const target of targets) {
    if (target.attached && Number.isInteger(target.tabId)) {
      await chrome.debugger.detach({ tabId: target.tabId }).catch(() => {
        // Attached by DevTools or another extension, not by us: leave it alone.
      });
    }
  }
}

async function bootstrap() {
  await releaseOrphanedDebuggers().catch((error) => log('releasing orphaned debuggers failed', error));
  await migrateLegacyPrefs(localArea).catch((error) => log('migrating the old settings failed', error));
  if (capabilities.list.includes('tabGroups')) {
    await workspaces.restore().catch((error) => log('restoring the KAIT workspaces failed', error));
  }
  await connector.start().catch((error) => log('starting the connector failed', error));
  if (capabilities.list.includes('alarms')) {
    chrome.alarms.create(TICK_ALARM, { periodInMinutes: 1 });
  }
  refresh();
}

const ready = bootstrap();

/** Run event handlers after the saved state is back, in the order the events arrived. */
function whenReady(handler) {
  return (...args) => {
    ready.then(() => handler(...args)).catch((error) => log('handling a browser event failed', error));
  };
}

chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
  if (!isOwnPage(sender) || !request || typeof request.type !== 'string') {
    return false;
  }
  ready
    .then(() => handlePageMessage(request, sender))
    .then(
      (result) => sendResponse({ ok: true, result }),
      (error) => sendResponse({ ok: false, error: error && error.message ? error.message : String(error) }),
    );
  return true;
});

chrome.debugger.onEvent.addListener(
  whenReady((source, method, params) => {
    const session = source ? connector.sessionForTab(source.tabId) : null;
    if (session) session.handleDebuggerEvent(source, method, params);
  }),
);
chrome.debugger.onDetach.addListener(
  whenReady((source, reason) => {
    const session = source ? connector.sessionForTab(source.tabId) : null;
    if (session) {
      session.handleDebuggerDetach(source, reason);
    } else if (reason === 'canceled_by_user' && connector.sessions.size) {
      connector.stopAll(OWNER_STOP_REASON.INFOBAR_CANCEL).catch((error) => log('pausing after Cancel failed', error));
    }
  }),
);
chrome.tabs.onCreated.addListener(whenReady((tab) => workspaces.handleTabCreated(tab)));
chrome.tabs.onUpdated.addListener(
  whenReady((tabId, changeInfo, tab) => {
    workspaces.handleTabUpdated(tabId, changeInfo, tab);
    const session = connector.sessionForTab(tabId);
    if (session) session.handleTabUpdated(tabId, changeInfo, tab);
  }),
);
chrome.tabs.onRemoved.addListener(whenReady((tabId) => workspaces.handleTabRemoved(tabId)));
chrome.tabs.onReplaced.addListener(whenReady((addedTabId, removedTabId) => workspaces.handleTabReplaced(addedTabId, removedTabId)));
if (capabilities.list.includes('tabGroups')) {
  chrome.tabGroups.onRemoved.addListener(whenReady((group) => workspaces.handleGroupRemoved(group)));
  chrome.tabGroups.onUpdated.addListener(whenReady((group) => workspaces.handleGroupUpdated(group)));
  chrome.tabGroups.onMoved.addListener(whenReady((group) => workspaces.handleGroupMoved(group)));
}
chrome.windows.onRemoved.addListener(whenReady((windowId) => workspaces.handleWindowRemoved(windowId)));
if (chrome.windows.onBoundsChanged) {
  chrome.windows.onBoundsChanged.addListener(whenReady((window) => workspaces.rememberBounds(window)));
}
if (capabilities.list.includes('alarms')) {
  chrome.alarms.onAlarm.addListener(
    whenReady((alarm) => {
      if (alarm.name !== TICK_ALARM) return;
      // Keep looking for KAIT while pairings exist (the helper port also keeps this worker alive).
      if (connector.status().trusts.length) {
        native.connect();
        connector._reconcile().catch((error) => log('reconnecting to KAIT failed', error));
      }
    }),
  );
}
chrome.runtime.onStartup.addListener(() => {
  // Browser start: bootstrap() above already restored state and started reconnecting.
});
if (chrome.runtime.onUpdateAvailable) {
  chrome.runtime.onUpdateAvailable.addListener(
    whenReady(() => {
      // Apply an update between sessions, never in the middle of one.
      if (connector.sessions.size === 0) {
        chrome.runtime.reload();
      } else {
        reloadWhenIdle = true;
      }
    }),
  );
}

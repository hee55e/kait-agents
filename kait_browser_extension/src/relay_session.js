// One AI session: the data-plane connection between this browser and one KAIT relay (protocol 2).
//
// The session exposes exactly the tabs of its KAIT workspace (agent_group.js): the tabs in its
// KAIT tab group and the tabs/windows opened from them, however many steps removed (a sign-in
// pop-up and the window it opens in turn). chrome.debugger is only ever attached to
// those tabs, and only when the relay asks for it. The relay token is derived from the
// authenticated control connection (connector.js) and never received. All chrome.* access goes
// through the injected `chromeApi` and `workspace` so the logic is unit-testable in Node.

import {
  CONNECT_TIMEOUT_MS,
  ConsentError,
  DEBUGGER_PROTOCOL_VERSION,
  HEARTBEAT_INTERVAL_MS,
  HEARTBEAT_TIMEOUT_MS,
  HELLO_TIMEOUT_MS,
  PROTOCOL_VERSION,
  ProtocolError,
  SESSION_MODE,
  STOP_REASON,
  TAB_ORIGIN,
  TAB_PLACEMENT_KAIT_GROUP,
  UNSHARE_REASON,
  parseRelayFrame,
  toProtocolError,
} from './protocol.js';
import { authorizeCdpCommand, isShareableUrl, navigationFloorRefusal } from './tab_rules.js';

const SOCKET_OPEN = 1;
const TARGET_LOOKUP_ATTEMPTS = 20;
const TARGET_LOOKUP_DELAY_MS = 50;
// Page-controlled values are capped so a page cannot break the connection with
// an enormous URL or title (mirrors the relay's limits).
const MAX_URL_CHARS = 16 * 1024;
const MAX_TITLE_CHARS = 4096;
// Workers that act for a whole origin (and therefore for tabs the owner did not
// share) are never exposed to KAIT.
const HIDDEN_CHILD_TARGET_TYPES = new Set(['service_worker', 'shared_worker']);

const pageText = (value, max) => (typeof value === 'string' ? value.slice(0, max) : '');

const defaultTimers = {
  setTimeout: (fn, ms) => setTimeout(fn, ms),
  clearTimeout: (handle) => clearTimeout(handle),
  setInterval: (fn, ms) => setInterval(fn, ms),
  clearInterval: (handle) => clearInterval(handle),
  now: () => Date.now(),
};

function closeReasonMessage(code) {
  switch (code) {
    case 4401:
      return 'KAIT did not accept this session (it may have expired). Start the task again from KAIT.';
    case 4403:
      return 'KAIT does not trust this extension (unexpected extension ID).';
    case 4409:
      return 'This session was already started.';
    case 4410:
      return 'This session has already ended.';
    case 4400:
      return 'KAIT and the extension versions do not match. Update both, then reload the extension.';
    default:
      return 'Could not reach KAIT on this computer.';
  }
}

export class RelaySession {
  /**
   * @param {object} options
   * @param {object} options.chromeApi { debugger, tabs } promise-based chrome APIs
   * @param {Function} options.WebSocketImpl WebSocket constructor
   * @param {string} options.relayUrl ws://127.0.0.1:<port>/extension from the session offer
   * @param {string} options.token the derived session token (never logged)
   * @param {string} options.sessionKey
   * @param {{allowCloseSharedTabs: boolean}} options.policy the owner's consent option
   * @param {{createTab: Function, closeTab: Function, groupIdOf: Function}} options.workspace
   * @param {boolean | null} [options.fileAccess] chrome.extension.isAllowedFileSchemeAccess() at connect
   * @param {string[]} [options.capabilities]
   * @param {(reason: string) => void} [options.onEnded]
   * @param {() => void} [options.onInfobarCancel] the owner pressed Cancel on the debugging bar
   */
  constructor({
    chromeApi,
    WebSocketImpl,
    relayUrl,
    token,
    sessionKey,
    clientName,
    policy,
    extensionVersion,
    browserInfo,
    fileAccess,
    capabilities,
    workspace,
    onChange,
    onEnded,
    onInfobarCancel,
    timers,
    log,
  }) {
    this.chrome = chromeApi;
    this.WebSocketImpl = WebSocketImpl;
    this.relayUrl = relayUrl;
    this._token = token;
    this.sessionKey = sessionKey;
    this.clientName = clientName ?? 'KAIT';
    this.policy = { allowCloseSharedTabs: Boolean(policy?.allowCloseSharedTabs) };
    this.extensionVersion = extensionVersion ?? '';
    this.browserInfo = browserInfo ?? { userAgent: '', product: '' };
    // Local file uploads need "Allow access to file URLs"; toggling it restarts the extension
    // (and this session), so the value read at connect stays true for the session.
    this.fileAccess = typeof fileAccess === 'boolean' ? fileAccess : null;
    this.capabilities = Array.isArray(capabilities) ? [...capabilities] : [];
    this.workspace = workspace;
    this.onChange = onChange ?? (() => {});
    this.onEnded = onEnded ?? (() => {});
    this.onInfobarCancel = onInfobarCancel ?? (() => {});
    this.timers = timers ?? defaultTimers;
    this.log = log ?? (() => {});
    this.state = 'idle';
    this.stopReason = null;
    /** @type {Map<number, object>} */
    this.shared = new Map();
    this.socket = null;
    this._handshake = null;
    this._heartbeat = null;
    this._lastRelaySeen = 0;
  }

  // ------------------------------------------------------------------ lifecycle
  /**
   * Connect with the derived token, announce the workspace's tabs and signal ready.
   * @param {{tabId: number, origin: string}[]} initialTabs
   * @returns {Promise<{shared: number[], failed: {tabId: number, message: string}[]}>}
   */
  async start(initialTabs = []) {
    if (this.state !== 'idle') {
      throw new Error('session already started');
    }
    this.state = 'connecting';
    this._changed();
    try {
      await this._open();
      await this._authenticate();
    } catch (error) {
      this.stop(STOP_REASON.RELAY_DISCONNECTED, { notifyRelay: false });
      throw error;
    }
    this.state = 'connected';
    this._token = null;
    const shared = [];
    const failed = [];
    for (const { tabId, origin } of initialTabs) {
      try {
        await this._registerTab(tabId, origin, { announce: true });
        shared.push(tabId);
      } catch (error) {
        failed.push({ tabId, message: toProtocolError(error).message });
      }
    }
    if (this.state !== 'connected') {
      throw new Error(closeReasonMessage(0));
    }
    this._send({ type: 'ready' });
    this._lastRelaySeen = this.timers.now();
    this._heartbeat = this.timers.setInterval(() => this._tickHeartbeat(), HEARTBEAT_INTERVAL_MS);
    this._changed();
    return { shared, failed };
  }

  stop(reason, { notifyRelay }) {
    if (this.state === 'closed') {
      return;
    }
    this.state = 'closed';
    this.stopReason = reason;
    this._token = null;
    if (this._heartbeat !== null) {
      this.timers.clearInterval(this._heartbeat);
      this._heartbeat = null;
    }
    if (notifyRelay) {
      this._send({ type: 'bye', reason });
    }
    for (const tab of this.shared.values()) {
      if (tab.attached) {
        this.chrome.debugger.detach({ tabId: tab.tabId }).catch((error) => this.log('detach during stop failed', error));
      }
    }
    this.shared.clear();
    if (this._handshake) {
      this._handshake.reject(new Error(closeReasonMessage(0)));
      this._handshake = null;
    }
    if (this.socket) {
      try {
        this.socket.close(1000, String(reason).slice(0, 100));
      } catch (error) {
        this.log('socket close failed', error);
      }
    }
    this._changed();
    try {
      this.onEnded(reason);
    } catch (error) {
      this.log('session end listener failed', error);
    }
  }

  snapshot() {
    return {
      state: this.state,
      stopReason: this.stopReason,
      sessionKey: this.sessionKey,
      clientName: this.clientName,
      policy: { ...this.policy },
      fileAccess: this.fileAccess,
      tabs: [...this.shared.values()].map((tab) => ({ tabId: tab.tabId, origin: tab.origin, attached: tab.attached })),
    };
  }

  setPolicy(policy) {
    this.policy = { allowCloseSharedTabs: Boolean(policy.allowCloseSharedTabs) };
    this._send({ type: 'policy_changed', policy: { ...this.policy } });
    this._changed();
  }

  /** The workspace added a tab to this session (it joined the KAIT group, or is a pop-up of one). */
  async shareTab(tabId, origin) {
    if (this.state !== 'connected') {
      return;
    }
    try {
      await this._registerTab(tabId, origin, { announce: true });
    } catch (error) {
      this.log('sharing a KAIT group tab failed', toProtocolError(error).message);
    }
  }

  unshareTab(tabId, reason) {
    const tab = this.shared.get(tabId);
    if (!tab) {
      return;
    }
    this.shared.delete(tabId);
    if (tab.attached && reason !== UNSHARE_REASON.TAB_CLOSED) {
      this.chrome.debugger.detach({ tabId }).catch((error) => this.log('detach on unshare failed', error));
    }
    this._send({ type: 'tab_unshared', tabId, reason });
    this._changed();
  }

  // ------------------------------------------------------------ socket plumbing
  _open() {
    return new Promise((resolve, reject) => {
      let settled = false;
      const socket = new this.WebSocketImpl(this.relayUrl);
      this.socket = socket;
      const timer = this.timers.setTimeout(() => {
        if (!settled) {
          settled = true;
          reject(new Error(closeReasonMessage(0)));
          try {
            socket.close();
          } catch (error) {
            this.log('closing timed out socket failed', error);
          }
        }
      }, CONNECT_TIMEOUT_MS);
      socket.onopen = () => {
        if (settled) return;
        settled = true;
        this.timers.clearTimeout(timer);
        resolve();
      };
      socket.onerror = () => {
        if (settled) return;
        settled = true;
        this.timers.clearTimeout(timer);
        reject(new Error(closeReasonMessage(0)));
      };
      socket.onmessage = (event) => this._onFrame(event);
      socket.onclose = (event) => {
        if (!settled) {
          settled = true;
          this.timers.clearTimeout(timer);
          reject(new Error(closeReasonMessage(event?.code)));
          return;
        }
        this._onSocketClosed(event);
      };
    });
  }

  _hello() {
    return {
      type: 'hello',
      protocol: PROTOCOL_VERSION,
      token: this._token,
      sessionKey: this.sessionKey,
      mode: SESSION_MODE,
      client: {
        extensionVersion: this.extensionVersion,
        capabilities: this.capabilities,
        ...(typeof this.fileAccess === 'boolean' ? { fileAccess: this.fileAccess } : {}),
      },
      browser: {
        userAgent: this.browserInfo.userAgent ?? '',
        product: this.browserInfo.product ?? '',
        // Chrome and Edge run this same extension; KAIT shows the owner which one connected.
        ...(typeof this.browserInfo.family === 'string' && this.browserInfo.family ? { family: this.browserInfo.family } : {}),
      },
      policy: { ...this.policy },
    };
  }

  _authenticate() {
    return new Promise((resolve, reject) => {
      const timer = this.timers.setTimeout(() => {
        if (this._handshake) {
          this._handshake = null;
          reject(new Error('KAIT did not answer the session in time.'));
        }
      }, HELLO_TIMEOUT_MS);
      this._handshake = {
        resolve: (value) => {
          this.timers.clearTimeout(timer);
          resolve(value);
        },
        reject: (error) => {
          this.timers.clearTimeout(timer);
          reject(error);
        },
      };
      this._send(this._hello());
    });
  }

  _onSocketClosed(event) {
    if (this._handshake) {
      const pending = this._handshake;
      this._handshake = null;
      pending.reject(new Error(closeReasonMessage(event?.code)));
    }
    this.stop(STOP_REASON.RELAY_DISCONNECTED, { notifyRelay: false });
  }

  _send(message) {
    if (!this.socket || this.socket.readyState !== SOCKET_OPEN) {
      return false;
    }
    this.socket.send(JSON.stringify(message));
    return true;
  }

  _changed() {
    try {
      this.onChange(this.snapshot());
    } catch (error) {
      this.log('onChange listener failed', error);
    }
  }

  _tickHeartbeat() {
    if (this.state !== 'connected') {
      return;
    }
    if (this.timers.now() - this._lastRelaySeen > HEARTBEAT_TIMEOUT_MS) {
      this.stop(STOP_REASON.HEARTBEAT_LOST, { notifyRelay: false });
      return;
    }
    this._send({ type: 'ping', t: this.timers.now() });
  }

  _onFrame(event) {
    let message;
    try {
      message = parseRelayFrame(event?.data);
    } catch (error) {
      if (error instanceof ProtocolError) {
        this.log('relay protocol error', error.message);
        this.stop(STOP_REASON.PROTOCOL_ERROR, { notifyRelay: false });
        return;
      }
      throw error;
    }
    this._lastRelaySeen = this.timers.now();
    switch (message.type) {
      case 'hello_ok':
        if (this._handshake) {
          const pending = this._handshake;
          this._handshake = null;
          if (message.protocol !== PROTOCOL_VERSION || message.sessionKey !== this.sessionKey) {
            pending.reject(new Error(closeReasonMessage(4400)));
          } else {
            pending.resolve(message);
          }
        }
        break;
      case 'pong':
        break;
      case 'shutdown':
        this.stop(STOP_REASON.RELAY_SHUTDOWN, { notifyRelay: false });
        break;
      case 'request':
        this._handleRequest(message);
        break;
      default:
        break;
    }
  }

  // -------------------------------------------------------------- relay requests
  _handleRequest(request) {
    let pending;
    try {
      if (this.state !== 'connected') {
        throw new ConsentError('The connection is closing.');
      }
      // Dispatch synchronously so chrome.debugger receives commands in frame order.
      pending = this._dispatch(request);
    } catch (error) {
      pending = Promise.reject(error);
    }
    Promise.resolve(pending).then(
      (result) => this._send({ type: 'response', id: request.id, result: result ?? {} }),
      (error) => this._send({ type: 'response', id: request.id, error: toProtocolError(error) }),
    );
  }

  _dispatch(request) {
    switch (request.op) {
      case 'cdp':
        return this._cdp(request);
      case 'attach':
        return this._attach(request.tabId);
      case 'detach':
        return this._detach(request.tabId);
      case 'create_tab':
        return this._createTab(request);
      case 'close_tab':
        return this._closeTab(request.tabId);
      case 'activate_tab':
        return this._activateTab(request.tabId);
      default:
        throw new ConsentError('Unknown request.');
    }
  }

  _requireTab(tabId) {
    const tab = Number.isInteger(tabId) ? this.shared.get(tabId) : undefined;
    if (!tab) {
      throw new ConsentError('The tab is not shared with KAIT.');
    }
    return tab;
  }

  _cdp(request) {
    const tab = this._requireTab(request.tabId);
    const sessionId = typeof request.sessionId === 'string' ? request.sessionId : null;
    const params = request.params ?? {};
    if (typeof params !== 'object' || Array.isArray(params)) {
      throw new ConsentError('Invalid parameters', -32602);
    }
    authorizeCdpCommand(tab, sessionId, request.method, params);
    const target = sessionId ? { tabId: tab.tabId, sessionId } : { tabId: tab.tabId };
    return this.chrome.debugger.sendCommand(target, request.method, params);
  }

  async _attach(tabId) {
    const tab = this._requireTab(tabId);
    if (!tab.attached) {
      if (!tab.attachPromise) {
        tab.attachPromise = this.chrome.debugger.attach({ tabId }, DEBUGGER_PROTOCOL_VERSION).finally(() => {
          tab.attachPromise = null;
        });
        await tab.attachPromise;
        tab.children.clear();
        tab.attached = true;
        if (this.shared.get(tabId) !== tab || this.state !== 'connected') {
          tab.attached = false;
          await this.chrome.debugger.detach({ tabId }).catch((error) => this.log('detach after stale attach failed', error));
          throw new ConsentError('The tab stopped being shared while attaching.');
        }
        this._changed();
      } else {
        await tab.attachPromise;
      }
    }
    let described;
    try {
      described = await this._describeTab(tabId);
    } catch (error) {
      // Never leave a debugger attached that the relay was told failed.
      if (tab.attached) {
        tab.attached = false;
        tab.children.clear();
        await this.chrome.debugger.detach({ tabId }).catch((detachError) => this.log('detach after failed attach', detachError));
        this._changed();
      }
      throw error;
    }
    tab.targetId = described.targetId;
    tab.url = described.url;
    tab.title = described.title;
    return { targetId: described.targetId, url: described.url, title: described.title };
  }

  async _detach(tabId) {
    const tab = this._requireTab(tabId);
    if (tab.attachPromise) {
      // A detach sent after an attach (for example the relay's compensating
      // detach after an attach timeout) must apply after that attach settles.
      await tab.attachPromise.catch(() => {
        // The attach failed; there is nothing to detach for it.
      });
    }
    if (tab.attached) {
      try {
        await this.chrome.debugger.detach({ tabId });
      } catch (error) {
        if (!/not attached/i.test(toProtocolError(error).message)) {
          throw error;
        }
      }
      tab.attached = false;
      tab.children.clear();
      this._changed();
    }
    return {};
  }

  /** New tabs always open inside this session's KAIT group (a new KAIT window when it has none). */
  async _createTab(request) {
    const url = typeof request.url === 'string' && request.url ? request.url : 'about:blank';
    const refusal = navigationFloorRefusal(url);
    if (refusal) {
      throw new ConsentError(`New tab refused: ${refusal}.`);
    }
    const created = await this.workspace.createTab(url, request.background === true);
    if (!created || !Number.isInteger(created.tabId)) {
      throw new ConsentError('The browser did not create a tab.');
    }
    const record = await this._registerTab(created.tabId, TAB_ORIGIN.AGENT, { announce: false });
    return { tab: this._descriptor(record), placement: TAB_PLACEMENT_KAIT_GROUP, windowCreated: Boolean(created.windowCreated) };
  }

  async _closeTab(tabId) {
    const tab = this._requireTab(tabId);
    // Tabs KAIT opened (and everything they opened) may be closed without asking. A tab the
    // owner shared, or one it opened, needs the owner's "allow closing" option.
    if (tab.origin !== TAB_ORIGIN.AGENT && !this.policy.allowCloseSharedTabs) {
      throw new ConsentError('The owner has not allowed KAIT to close tabs they shared.');
    }
    await this.workspace.closeTab(tabId);
    return {};
  }

  async _activateTab(tabId) {
    this._requireTab(tabId);
    // Only the tab strip changes: never the window's focus or state (a minimized KAIT window
    // stays minimized, the owner's window keeps the focus).
    await this.chrome.tabs.update(tabId, { active: true });
    return {};
  }

  async _targetIdForTab(tabId) {
    for (let attempt = 0; attempt < TARGET_LOOKUP_ATTEMPTS; attempt += 1) {
      const targets = await this.chrome.debugger.getTargets();
      const match = targets.find((target) => target.tabId === tabId && target.type === 'page');
      if (match) {
        return match.id;
      }
      await new Promise((resolve) => this.timers.setTimeout(resolve, TARGET_LOOKUP_DELAY_MS));
    }
    throw new ConsentError('The browser did not report a debuggable page for this tab.');
  }

  async _describeTab(tabId) {
    const chromeTab = await this.chrome.tabs.get(tabId);
    const targetId = await this._targetIdForTab(tabId);
    return {
      targetId,
      url: chromeTab.url || chromeTab.pendingUrl || '',
      title: chromeTab.title || '',
      windowId: chromeTab.windowId,
      openerTabId: chromeTab.openerTabId,
    };
  }

  async _registerTab(tabId, origin, { announce }) {
    const existing = this.shared.get(tabId);
    if (existing) {
      return existing;
    }
    const chromeTab = await this.chrome.tabs.get(tabId);
    let url = chromeTab.pendingUrl || chromeTab.url || '';
    if (url === '' && origin !== TAB_ORIGIN.USER) {
      url = 'about:blank';
    }
    if (!isShareableUrl(url)) {
      throw new ConsentError('This tab cannot be shared (browser, extension and web store pages are protected).');
    }
    const targetId = await this._targetIdForTab(tabId);
    if (this.state !== 'connected') {
      throw new ConsentError('The connection closed while sharing the tab.');
    }
    const raced = this.shared.get(tabId);
    if (raced) {
      return raced;
    }
    const record = {
      tabId,
      targetId,
      origin,
      url,
      title: chromeTab.title || '',
      windowId: Number.isInteger(chromeTab.windowId) ? chromeTab.windowId : null,
      openerTabId: Number.isInteger(chromeTab.openerTabId) ? chromeTab.openerTabId : null,
      groupId: this.workspace.groupIdOf(tabId),
      attached: false,
      attachPromise: null,
      children: new Set(),
    };
    this.shared.set(tabId, record);
    if (announce) {
      this._send({ type: 'tab_shared', tab: this._descriptor(record) });
    }
    this._changed();
    return record;
  }

  _descriptor(record) {
    const descriptor = {
      tabId: record.tabId,
      targetId: record.targetId,
      url: pageText(record.url, MAX_URL_CHARS),
      title: pageText(record.title, MAX_TITLE_CHARS),
      origin: record.origin,
      windowId: record.windowId,
    };
    if (Number.isInteger(record.groupId) && record.groupId >= 0) {
      descriptor.groupId = record.groupId;
    }
    if (record.openerTabId !== null && this.shared.has(record.openerTabId)) {
      descriptor.openerTabId = record.openerTabId;
    }
    return descriptor;
  }

  // ---------------------------------------------------------- chrome.* events
  handleDebuggerEvent(source, method, params) {
    if (this.state !== 'connected' || !source) {
      return;
    }
    const tab = this.shared.get(source.tabId);
    if (!tab || !tab.attached) {
      return;
    }
    const nested = params && typeof params.sessionId === 'string' ? params.sessionId : null;
    const parentSessionId = typeof source.sessionId === 'string' ? source.sessionId : null;
    if (parentSessionId !== null && !tab.children.has(parentSessionId)) {
      // Event from a child session KAIT does not own (for example a hidden worker).
      return;
    }
    if (nested && method === 'Target.attachedToTarget') {
      const targetType = params.targetInfo && params.targetInfo.type;
      if (HIDDEN_CHILD_TARGET_TYPES.has(targetType)) {
        const parent = parentSessionId ? { tabId: tab.tabId, sessionId: parentSessionId } : { tabId: tab.tabId };
        this.chrome.debugger
          .sendCommand(parent, 'Target.detachFromTarget', { sessionId: nested })
          .catch((error) => this.log('detaching a hidden worker session failed', toProtocolError(error).message));
        return;
      }
      tab.children.add(nested);
    } else if (nested && method === 'Target.detachedFromTarget') {
      if (!tab.children.has(nested)) {
        return;
      }
      tab.children.delete(nested);
    }
    this._send({
      type: 'cdp_event',
      tabId: tab.tabId,
      sessionId: typeof source.sessionId === 'string' ? source.sessionId : null,
      method,
      params: params ?? {},
    });
  }

  handleDebuggerDetach(source, reason) {
    const tab = source ? this.shared.get(source.tabId) : undefined;
    if (!tab) {
      return;
    }
    tab.attached = false;
    tab.children.clear();
    if (reason === 'canceled_by_user') {
      // The owner pressed "Cancel" on the browser's debugging bar: KAIT stops everywhere
      // (connector.js pauses until the owner allows KAIT again in the popup).
      this.onInfobarCancel();
      return;
    }
    this._send({ type: 'debugger_detached', tabId: tab.tabId, reason: typeof reason === 'string' ? reason : 'target_closed' });
    this._changed();
  }

  handleTabUpdated(tabId, changeInfo, chromeTab) {
    const tab = this.shared.get(tabId);
    if (!tab || !changeInfo || !('url' in changeInfo || 'title' in changeInfo)) {
      return;
    }
    tab.url = chromeTab?.url ?? tab.url;
    tab.title = chromeTab?.title ?? tab.title;
    this._send({
      type: 'tab_updated',
      tabId,
      url: pageText(tab.url, MAX_URL_CHARS),
      title: pageText(tab.title, MAX_TITLE_CHARS),
    });
    this._changed();
  }
}

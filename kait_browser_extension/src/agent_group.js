// The AI's own workspace in the owner's browser: a KAIT window holding a KAIT tab group.
//
// Standard form (Claude in Chrome's tabs_context "creates a new Window with a new tab group"):
// every AI session works in a tab group of its own, in a window of its own, so its tabs are the
// active tab of their window and keep rendering while the owner uses their other windows. The
// owner's other tabs are invisible to KAIT, except what the group's tabs open (see below). Sharing
// IS group membership:
//   * a tab KAIT opens joins the group (origin "agent"), and so does everything it opens;
//   * the owner shares a tab by dragging it into the group or with the popup's
//     "Send this tab to the KAIT window" (origin "user"); a tab those open is "opener";
//   * dragging a tab out of the group, or the popup's "Remove from KAIT", unshares it.
// No relay operation ever moves an owner's tab into the group.
//
// The group's title and colour are the visible indicator: "KAIT · <label>" blue while a session
// works, "KAIT (resting)" grey between sessions, "KAIT (disconnected)" grey for a group the browser
// restored after a restart (never adopted automatically). They are written only when the state
// changes, so an owner who renames the group keeps their name.
//
// Closing the KAIT window or group ends only that session. KAIT closing its own last tab leaves the
// session running without a window ("windowless"); its next new tab opens a new KAIT window.
//
// State lives in chrome.storage.session (`kaitWorkspaces`): it survives service worker restarts
// and is cleared when the browser restarts. This module is the only owner of that state.

import { TAB_ORIGIN, UNSHARE_REASON } from './protocol.js';

export const WORKSPACE_STATE = Object.freeze({ ACTIVE: 'active', RESTING: 'resting', WINDOWLESS: 'windowless' });
export const WORKSPACES_KEY = 'kaitWorkspaces';
export const GROUP_COLOR = Object.freeze({ ACTIVE: 'blue', RESTING: 'grey' });
// Every title this extension writes: "KAIT · <label>" or "KAIT (<state>)" in any UI language.
export const KAIT_GROUP_TITLE = /^KAIT(?: · .{1,24}| \([^()]{1,24}\))$/u;
const DEFAULT_WINDOW = Object.freeze({ width: 1280, height: 900 });
const BLANK_URLS = new Set(['', 'about:blank', 'chrome://newtab/', 'edge://newtab/', 'chrome://new-tab-page/']);
const NO_GROUP = -1;
// Chrome and Edge report a window.open() pop-up window in tabs.onCreated before they fill in its
// openerTabId (measured on Edge 153, 2026-09-24: onCreated without it, tabs.get a moment later with
// it). Such a tab is read again a few times before it counts as having no opener.
const LATE_OPENER_DELAYS_MS = Object.freeze([100, 300, 900]);

export const DEFAULT_TITLES = Object.freeze({
  active: (label) => `KAIT · ${label}`,
  resting: 'KAIT (resting)',
  disconnected: 'KAIT (disconnected)',
});

const tabUrl = (tab) => (tab && (tab.pendingUrl || tab.url)) || '';

export class WorkspaceManager {
  /**
   * @param {object} options
   * @param {object} options.chromeApi {tabs, windows, tabGroups} promise-based
   * @param {{get: Function, set: Function}} options.sessionStore chrome.storage.session-like area
   * @param {{get: Function, set: Function}} [options.localStore] for the KAIT window size
   * @param {(url: string) => boolean} options.isShareableUrl
   * @param {(sessionKey: string, tabId: number, origin: string, info: object) => void} options.onShare
   * @param {(sessionKey: string, tabId: number, reason: string) => void} options.onUnshare
   * @param {(sessionKey: string) => void} options.onWorkspaceClosed the owner closed the window/group
   */
  constructor({ chromeApi, sessionStore, localStore, isShareableUrl, onShare, onUnshare, onWorkspaceClosed, titles, now, log, delay }) {
    this.chrome = chromeApi;
    this.sessionStore = sessionStore;
    this.localStore = localStore ?? null;
    this.isShareableUrl = isShareableUrl;
    this.onShare = onShare ?? (() => {});
    this.onUnshare = onUnshare ?? (() => {});
    this.onWorkspaceClosed = onWorkspaceClosed ?? (() => {});
    this.titles = titles ?? DEFAULT_TITLES;
    this.now = now ?? (() => Date.now());
    this.log = log ?? (() => {});
    this.delay = delay ?? ((ms) => new Promise((resolve) => setTimeout(resolve, ms)));
    /** @type {Map<string, object>} */
    this.workspaces = new Map();
    /** tabId -> {wsId, origin, popup, shared} */
    this.members = new Map();
    /** tabId -> origin a tab will have when it joins (lineage from the tab that opened it). */
    this.lineage = new Map();
    this.expectAgent = new Set();
    this.discardable = new Map();
    /** groupId -> {groupId, windowId, title}: KAIT groups the browser restored after a restart. */
    this.disconnected = new Map();
    this._persistChain = Promise.resolve();
    this._nextId = 1;
  }

  // ------------------------------------------------------------------- queries
  _wsByGroup(groupId) {
    if (!Number.isInteger(groupId) || groupId === NO_GROUP) return null;
    for (const ws of this.workspaces.values()) {
      if (ws.groupId === groupId) return ws;
    }
    return null;
  }

  workspaceForSession(sessionKey) {
    for (const ws of this.workspaces.values()) {
      if (ws.sessionKey === sessionKey) return ws;
    }
    return null;
  }

  sessionOfTab(tabId) {
    const member = this.members.get(tabId);
    const ws = member ? this.workspaces.get(member.wsId) : null;
    return ws && ws.sessionKey ? ws.sessionKey : null;
  }

  originOf(tabId) {
    return this.members.get(tabId)?.origin ?? null;
  }

  groupIdOf(tabId) {
    const member = this.members.get(tabId);
    if (!member || member.popup) return null;
    return this.workspaces.get(member.wsId)?.groupId ?? null;
  }

  _membersOf(ws) {
    return [...this.members.entries()].filter(([, member]) => member.wsId === ws.wsId).map(([tabId, member]) => ({ tabId, ...member }));
  }

  snapshot() {
    return {
      workspaces: [...this.workspaces.values()].map((ws) => ({
        wsId: ws.wsId,
        state: ws.state,
        label: ws.label,
        inUse: Boolean(ws.sessionKey),
        windowId: ws.windowId,
        groupId: ws.groupId,
        tabs: this._membersOf(ws).map(({ tabId, origin, popup, shared }) => ({ tabId, origin, popup, shared })),
      })),
      disconnected: [...this.disconnected.values()],
    };
  }

  // ---------------------------------------------------------------- persistence
  _serialize() {
    return {
      next: this._nextId,
      workspaces: [...this.workspaces.values()].map((ws) => ({
        wsId: ws.wsId,
        trustId: ws.trustId,
        sessionKey: ws.sessionKey,
        windowId: ws.windowId,
        groupId: ws.groupId,
        state: ws.state,
        label: ws.label,
        lastUsedAt: ws.lastUsedAt,
      })),
      members: [...this.members.entries()].map(([tabId, member]) => [tabId, member.wsId, member.origin, member.popup]),
    };
  }

  _persist() {
    const snapshot = this._serialize();
    this._persistChain = this._persistChain
      .then(() => this.sessionStore.set({ [WORKSPACES_KEY]: snapshot }))
      .catch((error) => this.log('saving the KAIT workspaces failed', error));
    return this._persistChain;
  }

  async _getGroup(groupId) {
    if (!Number.isInteger(groupId) || groupId === NO_GROUP) return null;
    try {
      return await this.chrome.tabGroups.get(groupId);
    } catch {
      return null;
    }
  }

  async _paint(ws) {
    if (ws.groupId === null) return;
    const active = ws.state === WORKSPACE_STATE.ACTIVE && ws.sessionKey;
    const props = active
      ? { title: this.titles.active(ws.label || 'KAIT'), color: GROUP_COLOR.ACTIVE }
      : { title: this.titles.resting, color: GROUP_COLOR.RESTING };
    try {
      await this.chrome.tabGroups.update(ws.groupId, props);
    } catch (error) {
      this.log('updating the KAIT group title failed', error);
    }
  }

  /**
   * After a service worker restart the sessions are gone but the groups remain: every workspace
   * rests. After a browser restart storage.session is empty: groups that carry a KAIT title are
   * marked "disconnected" and offered for adoption in the popup, never adopted on their own.
   */
  async restore() {
    const stored = (await this.sessionStore.get(WORKSPACES_KEY))[WORKSPACES_KEY];
    if (stored && Array.isArray(stored.workspaces)) {
      this._nextId = Number.isInteger(stored.next) ? stored.next : this._nextId;
      for (const saved of stored.workspaces) {
        const group = await this._getGroup(saved.groupId);
        if (!group) continue;
        const ws = { ...saved, sessionKey: null, windowId: group.windowId, state: WORKSPACE_STATE.RESTING, expectGroupRemoval: false };
        this.workspaces.set(ws.wsId, ws);
      }
      for (const [tabId, wsId, origin, popup] of Array.isArray(stored.members) ? stored.members : []) {
        if (this.workspaces.has(wsId) && !popup) {
          this.members.set(tabId, { wsId, origin, popup: false, shared: false });
        }
      }
      for (const ws of this.workspaces.values()) {
        await this._reconcileMembers(ws);
        await this._paint(ws);
      }
      await this._persist();
      return;
    }
    let groups = [];
    try {
      groups = await this.chrome.tabGroups.query({});
    } catch (error) {
      this.log('reading tab groups failed', error);
    }
    for (const group of groups) {
      if (typeof group.title === 'string' && KAIT_GROUP_TITLE.test(group.title)) {
        this.disconnected.set(group.id, { groupId: group.id, windowId: group.windowId, title: group.title });
        try {
          await this.chrome.tabGroups.update(group.id, { title: this.titles.disconnected, color: GROUP_COLOR.RESTING });
        } catch (error) {
          this.log('marking a restored KAIT group failed', error);
        }
      }
    }
    await this._persist();
  }

  async _reconcileMembers(ws) {
    let tabs = [];
    try {
      tabs = await this.chrome.tabs.query({ groupId: ws.groupId });
    } catch (error) {
      this.log('reading the KAIT group tabs failed', error);
    }
    const inGroup = new Set(tabs.map((tab) => tab.id));
    for (const { tabId } of this._membersOf(ws)) {
      if (!inGroup.has(tabId)) this.members.delete(tabId);
    }
    for (const tab of tabs) {
      if (!this.members.has(tab.id)) {
        this.members.set(tab.id, { wsId: ws.wsId, origin: TAB_ORIGIN.USER, popup: false, shared: false });
      }
    }
    return tabs;
  }

  // ------------------------------------------------------------------- sessions
  async _bounds() {
    if (!this.localStore) return { ...DEFAULT_WINDOW };
    try {
      const saved = (await this.localStore.get('kaitWindowBounds')).kaitWindowBounds;
      if (saved && Number.isInteger(saved.width) && Number.isInteger(saved.height) && saved.width >= 400 && saved.height >= 300) {
        return { width: saved.width, height: saved.height };
      }
    } catch (error) {
      this.log('reading the KAIT window size failed', error);
    }
    return { ...DEFAULT_WINDOW };
  }

  /** Remember the size the owner gave the KAIT window (never its position or focus). */
  async rememberBounds(window) {
    if (!this.localStore || !window) return;
    const ours = [...this.workspaces.values()].some((ws) => ws.windowId === window.id);
    if (ours && Number.isInteger(window.width) && Number.isInteger(window.height)) {
      await this.localStore.set({ kaitWindowBounds: { width: window.width, height: window.height } });
    }
  }

  async _createWindow(ws, url) {
    const window = await this.chrome.windows.create({ focused: false, type: 'normal', url, ...(await this._bounds()) });
    const tab = window && Array.isArray(window.tabs) ? window.tabs[0] : null;
    if (!tab || !Number.isInteger(tab.id)) {
      throw new Error('The browser did not open a KAIT window.');
    }
    this.expectAgent.add(tab.id);
    let groupId;
    try {
      groupId = await this.chrome.tabs.group({ tabIds: [tab.id], createProperties: { windowId: window.id } });
    } catch (error) {
      await this.chrome.windows.remove(window.id).catch(() => {});
      throw error;
    }
    ws.windowId = window.id;
    ws.groupId = groupId;
    ws.expectGroupRemoval = false;
    ws.state = ws.sessionKey ? WORKSPACE_STATE.ACTIVE : WORKSPACE_STATE.RESTING;
    await this._paint(ws);
    this._join(ws, { ...tab, groupId, url: tabUrl(tab) || url }, TAB_ORIGIN.AGENT, { announce: false });
    return tab.id;
  }

  /**
   * Bind a session to a workspace: the most recently used resting KAIT group if one is still
   * open, otherwise a new KAIT window (never focused) with a new group.
   * @returns {Promise<{wsId: string, windowId: number, groupId: number, windowCreated: boolean, tabs: {tabId: number, origin: string}[]}>}
   */
  async startSession({ sessionKey, label, trustId }) {
    const resting = [...this.workspaces.values()]
      .filter((ws) => !ws.sessionKey && ws.state === WORKSPACE_STATE.RESTING && ws.groupId !== null)
      .sort((a, b) => (b.lastUsedAt ?? 0) - (a.lastUsedAt ?? 0));
    for (const ws of resting) {
      const group = await this._getGroup(ws.groupId);
      if (!group) {
        this._drop(ws);
        continue;
      }
      Object.assign(ws, { sessionKey, label, trustId, windowId: group.windowId, state: WORKSPACE_STATE.ACTIVE, lastUsedAt: this.now() });
      const tabs = await this._reconcileMembers(ws);
      await this._paint(ws);
      const shared = [];
      for (const tab of tabs) {
        const member = this.members.get(tab.id);
        await this._keepAlive(tab.id);
        if (this.isShareableUrl(tabUrl(tab))) {
          member.shared = true;
          shared.push({ tabId: tab.id, origin: member.origin });
        }
      }
      await this._persist();
      return { wsId: ws.wsId, windowId: ws.windowId, groupId: ws.groupId, windowCreated: false, tabs: shared };
    }
    const ws = {
      wsId: `ws${this._nextId++}`,
      trustId,
      sessionKey,
      label,
      windowId: null,
      groupId: null,
      state: WORKSPACE_STATE.ACTIVE,
      lastUsedAt: this.now(),
      expectGroupRemoval: false,
    };
    this.workspaces.set(ws.wsId, ws);
    try {
      const tabId = await this._createWindow(ws, 'about:blank');
      this.members.get(tabId).shared = true;
      await this._persist();
      return { wsId: ws.wsId, windowId: ws.windowId, groupId: ws.groupId, windowCreated: true, tabs: [{ tabId, origin: TAB_ORIGIN.AGENT }] };
    } catch (error) {
      this.workspaces.delete(ws.wsId);
      throw error;
    }
  }

  /**
   * The session is over: tabs that are only KAIT's empty pages are closed (with their window);
   * a group with anything else in it rests, grey, for the next session.
   */
  async endSession(sessionKey) {
    const ws = this.workspaceForSession(sessionKey);
    if (!ws) return;
    ws.sessionKey = null;
    const members = this._membersOf(ws);
    for (const member of members) {
      const entry = this.members.get(member.tabId);
      if (entry) entry.shared = false;
      if (member.popup) this.members.delete(member.tabId);
      await this._restoreDiscardable(member.tabId);
    }
    if (ws.groupId === null) {
      this._drop(ws);
      await this._persist();
      return;
    }
    const grouped = members.filter((member) => !member.popup);
    let blank = grouped.length > 0 && grouped.every((member) => member.origin === TAB_ORIGIN.AGENT);
    if (blank) {
      const tabs = await Promise.all(grouped.map((member) => this.chrome.tabs.get(member.tabId).catch(() => null)));
      blank = tabs.every((tab) => tab && BLANK_URLS.has(tabUrl(tab)));
    }
    if (blank) {
      ws.expectGroupRemoval = true;
      ws.state = WORKSPACE_STATE.RESTING;
      await this._persist();
      try {
        await this.chrome.tabs.remove(grouped.map((member) => member.tabId));
      } catch (error) {
        this.log('closing the empty KAIT window failed', error);
        ws.expectGroupRemoval = false;
        await this._paint(ws);
      }
      return;
    }
    ws.state = WORKSPACE_STATE.RESTING;
    await this._paint(ws);
    await this._persist();
  }

  _drop(ws) {
    for (const { tabId } of this._membersOf(ws)) {
      this.members.delete(tabId);
    }
    this.workspaces.delete(ws.wsId);
  }

  async _keepAlive(tabId) {
    // A discarded (sleeping) tab would drop the debugger; restore the owner's setting later.
    try {
      const tab = await this.chrome.tabs.get(tabId);
      if (!this.discardable.has(tabId)) this.discardable.set(tabId, tab.autoDiscardable !== false);
      await this.chrome.tabs.update(tabId, { autoDiscardable: false });
    } catch (error) {
      this.log('keeping a KAIT tab awake failed', error);
    }
  }

  async _restoreDiscardable(tabId) {
    if (!this.discardable.has(tabId)) return;
    const previous = this.discardable.get(tabId);
    this.discardable.delete(tabId);
    await this.chrome.tabs.update(tabId, { autoDiscardable: previous }).catch(() => {});
  }

  // --------------------------------------------------------------- relay ops
  /** create_tab: always inside the session's group; a windowless session gets a new KAIT window. */
  async createTab(sessionKey, { url, background }) {
    const ws = this.workspaceForSession(sessionKey);
    if (!ws) throw new Error('This KAIT session has no workspace.');
    if (ws.groupId === null) {
      ws.state = WORKSPACE_STATE.ACTIVE;
      const tabId = await this._createWindow(ws, url);
      this.members.get(tabId).shared = true;
      await this._persist();
      return { tabId, windowCreated: true };
    }
    const tab = await this.chrome.tabs.create({ windowId: ws.windowId, url, active: background !== true });
    this.expectAgent.add(tab.id);
    try {
      await this.chrome.tabs.group({ tabIds: [tab.id], groupId: ws.groupId });
    } catch (error) {
      this.expectAgent.delete(tab.id);
      await this.chrome.tabs.remove(tab.id).catch(() => {});
      throw error;
    }
    this._join(ws, { ...tab, groupId: ws.groupId, url: tabUrl(tab) || url }, TAB_ORIGIN.AGENT, { announce: false });
    const member = this.members.get(tab.id);
    if (member) member.shared = true;
    await this._keepAlive(tab.id);
    await this._persist();
    return { tabId: tab.id, windowCreated: false };
  }

  /** close_tab (the session already checked consent). KAIT closing its last tab keeps the session. */
  async closeTab(sessionKey, tabId) {
    const ws = this.workspaceForSession(sessionKey);
    const member = this.members.get(tabId);
    if (!ws || !member || member.wsId !== ws.wsId) throw new Error('The tab is not in this KAIT workspace.');
    const grouped = this._membersOf(ws).filter((entry) => !entry.popup);
    const last = !member.popup && grouped.length === 1;
    if (last) ws.expectGroupRemoval = true;
    try {
      await this.chrome.tabs.remove(tabId);
    } catch (error) {
      if (last) ws.expectGroupRemoval = false;
      throw error;
    }
  }

  // ------------------------------------------------------------ owner actions
  _preferredWorkspace(wsId) {
    if (wsId) return this.workspaces.get(wsId) ?? null;
    const open = [...this.workspaces.values()].filter((ws) => ws.groupId !== null);
    open.sort((a, b) => Number(Boolean(b.sessionKey)) - Number(Boolean(a.sessionKey)) || (b.lastUsedAt ?? 0) - (a.lastUsedAt ?? 0));
    return open[0] ?? null;
  }

  /** The popup's "Send this tab to the KAIT window": moves the owner's tab into the KAIT group. */
  async sendTabToWorkspace(tabId, wsId) {
    const ws = this._preferredWorkspace(wsId);
    if (!ws) throw new Error('No KAIT window is open. Start a KAIT browser task first.');
    const tab = await this.chrome.tabs.get(tabId);
    if (!this.isShareableUrl(tabUrl(tab))) {
      throw new Error('This tab cannot be shared (browser, extension and web store pages are protected).');
    }
    this.lineage.set(tabId, TAB_ORIGIN.USER);
    if (tab.windowId !== ws.windowId) {
      await this.chrome.tabs.move(tabId, { windowId: ws.windowId, index: -1 });
    }
    await this.chrome.tabs.group({ tabIds: [tabId], groupId: ws.groupId });
    this._join(ws, { ...tab, groupId: ws.groupId }, TAB_ORIGIN.USER);
    if (ws.sessionKey) await this._keepAlive(tabId);
    await this._persist();
  }

  /** The popup's "Remove from KAIT": ungroups (or, for a pop-up window, just unshares) the tab. */
  async removeTabFromWorkspace(tabId) {
    const member = this.members.get(tabId);
    if (!member) return;
    if (!member.popup) {
      await this.chrome.tabs.ungroup(tabId);
    }
    this._leave(tabId, UNSHARE_REASON.LEFT_GROUP);
    await this._persist();
  }

  /** Re-use a group restored after a browser restart as a resting KAIT workspace (all tabs "user"). */
  async adoptGroup(groupId) {
    if (!this.disconnected.has(groupId)) throw new Error('That group is not a disconnected KAIT group.');
    const group = await this._getGroup(groupId);
    this.disconnected.delete(groupId);
    if (!group) return;
    const ws = {
      wsId: `ws${this._nextId++}`,
      trustId: null,
      sessionKey: null,
      label: 'KAIT',
      windowId: group.windowId,
      groupId,
      state: WORKSPACE_STATE.RESTING,
      lastUsedAt: this.now(),
      expectGroupRemoval: false,
    };
    this.workspaces.set(ws.wsId, ws);
    await this._reconcileMembers(ws);
    await this._paint(ws);
    await this._persist();
  }

  // ------------------------------------------------------------ membership
  _join(ws, tab, origin, { popup = false, announce = true } = {}) {
    const existing = this.members.get(tab.id);
    if (existing && existing.wsId === ws.wsId && existing.popup === popup) return;
    if (existing) this._leave(tab.id, UNSHARE_REASON.LEFT_GROUP);
    const member = { wsId: ws.wsId, origin, popup, shared: false };
    this.members.set(tab.id, member);
    this.lineage.delete(tab.id);
    this.expectAgent.delete(tab.id);
    if (ws.sessionKey && ws.state === WORKSPACE_STATE.ACTIVE) {
      const url = tabUrl(tab) || (origin === TAB_ORIGIN.AGENT ? 'about:blank' : '');
      if (!announce) {
        member.shared = true;
      } else if (this.isShareableUrl(url)) {
        member.shared = true;
        this.onShare(ws.sessionKey, tab.id, origin, { groupId: popup ? null : ws.groupId, popup });
      }
      if (announce) this._keepAlive(tab.id);
    }
  }

  _leave(tabId, reason) {
    const member = this.members.get(tabId);
    if (!member) return;
    this.members.delete(tabId);
    const ws = this.workspaces.get(member.wsId);
    if (ws && ws.sessionKey && member.shared) {
      this.onUnshare(ws.sessionKey, tabId, reason);
    }
    if (reason !== UNSHARE_REASON.TAB_CLOSED) {
      this._restoreDiscardable(tabId);
    } else {
      this.discardable.delete(tabId);
    }
  }

  _joinOrigin(tabId) {
    if (this.expectAgent.has(tabId)) return TAB_ORIGIN.AGENT;
    return this.lineage.get(tabId) ?? TAB_ORIGIN.USER;
  }

  // ------------------------------------------------------------- browser events
  handleTabCreated(tab) {
    if (!tab || !Number.isInteger(tab.id)) return;
    const opener = Number.isInteger(tab.openerTabId) ? this.members.get(tab.openerTabId) : null;
    if (opener) {
      this.lineage.set(tab.id, opener.origin === TAB_ORIGIN.AGENT ? TAB_ORIGIN.AGENT : TAB_ORIGIN.OPENER);
    }
    const grouped = this._wsByGroup(tab.groupId);
    if (grouped) {
      this._join(grouped, tab, this._joinOrigin(tab.id));
      this._persist();
      return;
    }
    if (!opener) {
      if (!Number.isInteger(tab.openerTabId)) this._awaitLateOpener(tab.id);
      return;
    }
    const ws = this.workspaces.get(opener.wsId);
    if (!ws || !ws.sessionKey) return;
    if (tab.windowId === ws.windowId && ws.groupId !== null) {
      // Opened from a group tab in the KAIT window but outside the group: keep it with its opener.
      this.chrome.tabs.group({ tabIds: [tab.id], groupId: ws.groupId }).catch((error) => this.log('grouping a KAIT tab failed', error));
      return;
    }
    // A pop-up window cannot hold a group; it is shared through its opener's lineage. The opener is
    // looked up among ALL members, pop-ups included, so the lineage is transitive: a sign-in pop-up's
    // own pop-up (a second-factor window) is shared too. The store documents and consent texts say so
    // (kait_os_main/tests/test_browser_connector_store_package_contract.py pins that wording).
    this._join(ws, tab, this._joinOrigin(tab.id), { popup: true });
    this._persist();
  }

  /**
   * A pop-up window's tab created without an openerTabId: read it again, in case the browser fills
   * it in late. Only pop-up windows: an ordinary tab's late opener is not a sharing decision (Chrome
   * also sets one later for tabs other programs open in the KAIT window).
   */
  async _awaitLateOpener(tabId) {
    if (![...this.workspaces.values()].some((ws) => ws.sessionKey)) return;
    let windowType = null;
    try {
      const created = await this.chrome.tabs.get(tabId);
      windowType = (await this.chrome.windows.get(created.windowId)).type;
    } catch {
      return;
    }
    if (windowType !== 'popup') return;
    for (const delayMs of LATE_OPENER_DELAYS_MS) {
      await this.delay(delayMs);
      if (this.members.has(tabId)) return;
      let tab;
      try {
        tab = await this.chrome.tabs.get(tabId);
      } catch {
        return; // closed meanwhile
      }
      if (Number.isInteger(tab.openerTabId)) {
        this.handleTabCreated(tab);
        return;
      }
    }
  }

  handleTabUpdated(tabId, changeInfo, tab) {
    if (!changeInfo) return;
    if ('groupId' in changeInfo) {
      const member = this.members.get(tabId);
      const target = this._wsByGroup(changeInfo.groupId);
      if (member && !member.popup && (!target || target.wsId !== member.wsId)) {
        this._leave(tabId, UNSHARE_REASON.LEFT_GROUP);
      }
      if (target && (!this.members.has(tabId) || this.members.get(tabId).wsId !== target.wsId)) {
        this._join(target, { ...(tab || {}), id: tabId }, this._joinOrigin(tabId));
      }
      this._persist();
      return;
    }
    if ('url' in changeInfo || 'status' in changeInfo) {
      const member = this.members.get(tabId);
      const ws = member ? this.workspaces.get(member.wsId) : null;
      if (member && !member.shared && ws && ws.sessionKey && ws.state === WORKSPACE_STATE.ACTIVE && this.isShareableUrl(tabUrl(tab))) {
        member.shared = true;
        this.onShare(ws.sessionKey, tabId, member.origin, { groupId: member.popup ? null : ws.groupId, popup: member.popup });
      }
    }
  }

  handleTabRemoved(tabId) {
    this.lineage.delete(tabId);
    this.expectAgent.delete(tabId);
    if (this.members.has(tabId)) {
      this._leave(tabId, UNSHARE_REASON.TAB_CLOSED);
      this._persist();
    }
  }

  async handleTabReplaced(addedTabId, removedTabId) {
    const member = this.members.get(removedTabId);
    if (!member) return;
    const ws = this.workspaces.get(member.wsId);
    this._leave(removedTabId, UNSHARE_REASON.TAB_REPLACED);
    let added = null;
    try {
      added = await this.chrome.tabs.get(addedTabId);
    } catch {
      added = null;
    }
    if (ws && added && (member.popup || added.groupId === ws.groupId)) {
      this.lineage.set(addedTabId, member.origin);
      this._join(ws, added, member.origin, { popup: member.popup });
    }
    this._persist();
  }

  handleGroupUpdated(group) {
    const ws = group ? this._wsByGroup(group.id) : null;
    if (ws && Number.isInteger(group.windowId)) {
      ws.windowId = group.windowId;
      this._persist();
    }
  }

  handleGroupMoved(group) {
    this.handleGroupUpdated(group);
  }

  handleGroupRemoved(group) {
    if (!group) return;
    this.disconnected.delete(group.id);
    const ws = this._wsByGroup(group.id);
    if (!ws) return;
    this._groupGone(ws);
  }

  handleWindowRemoved(windowId) {
    for (const ws of [...this.workspaces.values()]) {
      if (ws.windowId === windowId && ws.groupId !== null) {
        this._groupGone(ws);
      }
    }
  }

  _groupGone(ws) {
    ws.groupId = null;
    ws.windowId = null;
    if (ws.expectGroupRemoval) {
      // KAIT closed its own last tab: the session goes on without a window.
      ws.expectGroupRemoval = false;
      if (ws.sessionKey) {
        ws.state = WORKSPACE_STATE.WINDOWLESS;
        for (const member of this._membersOf(ws)) {
          if (!member.popup) this.members.delete(member.tabId);
        }
      } else {
        this._drop(ws);
      }
      this._persist();
      return;
    }
    // The owner closed the KAIT window or group: only this session ends.
    for (const member of this._membersOf(ws)) {
      this._leave(member.tabId, UNSHARE_REASON.WORKSPACE_CLOSED);
    }
    const sessionKey = ws.sessionKey;
    this.workspaces.delete(ws.wsId);
    this._persist();
    if (sessionKey) this.onWorkspaceClosed(sessionKey);
  }
}

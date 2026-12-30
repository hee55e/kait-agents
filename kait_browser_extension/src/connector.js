// The extension's end of the always-on control plane: approve once, reconnect on its own.
//
//   * Pairing (connect.html, mode "pair"): the owner compares the code and presses Allow once.
//     ECDH + HKDF give both sides the key K; this side checks KAIT's key confirmation BEFORE it
//     stores K (a non-extractable key, trust_store.js) and answers with its own.
//   * Discovery: the native messaging helper (com.kait.browser_connector) reports where KAIT's
//     hub listens. Without the helper the owner can press "Reconnect" in KAIT, which opens
//     connect.html in mode "resume" (no approval, no secret). There is no hidden fallback.
//   * Reconnect: KAIT proves K first. A wrong proof gets no answer at all; "unknown_trust" (not
//     authenticated) only marks the pairing stale - the key is kept. After authentication every
//     frame is MAC-enveloped with a sequence number; one bad frame ends the connection.
//   * Sessions: KAIT offers, this side decides (paused? reload required? revoke pending? three
//     already running?), opens the session's KAIT window/group (agent_group.js) and joins the
//     relay with a token derived from this connection - never received. Stop or Disconnect pressed
//     while an offer is being set up cancels it: it is checked after every wait, last right before
//     and right after the acceptance, and a cancelled offer never joins its relay.
//   * Stop / resume / revoke: the popup's Stop and the debugging bar's Cancel pause KAIT here
//     until the owner allows it again here. Disconnect removes the pairing on both sides; KAIT is
//     told over the authenticated channel now or at the next connection.
//
// Logs never carry keys, tickets, nonces, MACs, tokens, page URLs or titles.

import {
  CLOSE,
  CONTROL_IDLE_TIMEOUT_MS,
  CONTROL_PING_INTERVAL_MS,
  CONTROL_PROTOCOL_VERSION,
  ControlProtocolError,
  HANDSHAKE_TIMEOUT_MS,
  MAX_SESSIONS_PER_TRUST,
  NATIVE_HOST_NAME,
  NATIVE_PROTOCOL_VERSION,
  NATIVE_RETRY_DELAYS_MS,
  OWNER_STOP_REASON,
  RATE_LIMIT_BACKOFF_MS,
  RECONNECT_DELAYS_MS,
  REFUSAL,
  REVOKE_DELIVERY_TIMEOUT_MS,
  REVOKE_FROM_BROWSER,
  isIdentifier,
  loopbackWsUrl,
  parsePlainHubFrame,
  sanitizeAiLabel,
  validateHubInner,
} from './connector_protocol.js';
import {
  ChannelCipher,
  EnvelopeError,
  KEY_GENERATION,
  deriveChannel,
  deriveRelayToken,
  deriveTrustKey,
  generateEcdhKeyPair,
  macB64u,
  messages,
  newNonce,
  verifyMac,
} from './connector_crypto.js';
import { STOP_REASON } from './protocol.js';
import { TRUST_STATUS, loadControl, loadPolicy, saveControl, savePolicy } from './trust_store.js';

const SOCKET_OPEN = 1;
const PAUSED_MESSAGE = 'The owner stopped KAIT in this browser.';
const REVOKE_PENDING_MESSAGE = 'This pairing is being disconnected.';

const defaultTimers = {
  setTimeout: (fn, ms) => setTimeout(fn, ms),
  clearTimeout: (handle) => clearTimeout(handle),
  setInterval: (fn, ms) => setInterval(fn, ms),
  clearInterval: (handle) => clearInterval(handle),
  now: () => Date.now(),
};

export class ChannelError extends Error {
  constructor(code, message, closeCode = null) {
    super(message);
    this.code = code;
    this.closeCode = closeCode;
  }
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  promise.catch(() => {
    // Rejections are observed by whoever awaits; an unobserved one is not an error.
  });
  return { promise, resolve, reject };
}

function closeMessage(code) {
  switch (code) {
    case CLOSE.GONE:
      return 'This connection request has expired or was already used. Start it again from KAIT.';
    case CLOSE.FORBIDDEN:
      return 'KAIT expects a different KAIT Browser Connector (unexpected extension ID).';
    case CLOSE.PROTOCOL:
      return 'KAIT and the extension versions do not match. Update KAIT, then reload the extension.';
    case CLOSE.AUTH:
      return 'KAIT and this browser could not confirm each other.';
    case CLOSE.RATE_LIMITED:
      return 'Too many failed attempts; KAIT will accept this browser again in a few minutes.';
    default:
      return 'Could not reach KAIT on this computer. Is KAIT running?';
  }
}

// ============================================================================ native host
/** Reasons that mean "no usable helper here": looked for again by the alarm, not in a quick loop. */
const NATIVE_NOT_THERE = new Set(['not_installed', 'forbidden', 'failed_to_start', 'unsupported']);

/** Why the helper is not answering, from the browser's own error text (display-safe codes). */
export function nativeErrorReason(message) {
  const text = String(message || '').toLowerCase();
  if (text.includes('not found')) return 'not_installed';
  if (text.includes('forbidden')) return 'forbidden';
  if (text.includes('failed to start')) return 'failed_to_start';
  if (text.includes('exited')) return 'exited';
  return 'disconnected';
}

/**
 * The native messaging helper: where KAIT's hub listens (discovery only, never a secret).
 *
 * While a pairing exists the port stays open: an open connectNative port keeps this service worker
 * alive (Chrome 105+), so KAIT is noticed within about a second of starting. A helper that stopped
 * answering (it exited or crashed) is started again after NATIVE_RETRY_DELAYS_MS; a helper that is
 * not installed (or whose manifest does not allow this extension) is looked for again only by the
 * once-a-minute alarm, and the owner's fallback is Reconnect in KAIT (connect.html, mode "resume").
 */
export class NativeHost {
  constructor({ connectNative, lastError, onEndpoints, onChange, timers, log }) {
    this.connectNative = connectNative;
    this.lastError = lastError ?? (() => null);
    this.onEndpoints = onEndpoints ?? (() => {});
    this.onChange = onChange ?? (() => {});
    this.timers = timers ?? defaultTimers;
    this.log = log ?? (() => {});
    this.port = null;
    this.state = { ok: null, version: null, error: null, reason: null };
    this.wanted = false;
    this._pings = [];
    this._retry = null;
    this._attempt = 0;
  }

  /**
   * Keep the helper connected (a pairing exists) or let it go (no pairing left). Only a change
   * connects or disconnects: a missing helper is not asked again on every call (the alarm does).
   */
  keepConnected(wanted) {
    const before = this.wanted;
    this.wanted = Boolean(wanted);
    if (this.wanted && !before) {
      this.connect();
    } else if (!this.wanted && before) {
      this._cancelRetry();
      this.disconnect();
    }
  }

  connect() {
    if (this.port || typeof this.connectNative !== 'function') {
      if (typeof this.connectNative !== 'function') this._set({ ok: false, version: null, error: 'unsupported', reason: 'unsupported' });
      return;
    }
    this._cancelRetry();
    let port;
    try {
      port = this.connectNative(NATIVE_HOST_NAME);
    } catch (error) {
      const text = String(error?.message || error).slice(0, 200);
      this._set({ ok: false, version: null, error: text, reason: nativeErrorReason(text) });
      return;
    }
    this.port = port;
    port.onMessage.addListener((message) => {
      if (this.port === port) this._onMessage(message);
    });
    port.onDisconnect.addListener(() => {
      if (this.port !== port) return;
      const error = this.lastError();
      this.port = null;
      const text = error ? String(error).slice(0, 200) : 'disconnected';
      const reason = nativeErrorReason(text);
      this._set({ ok: false, version: this.state.version, error: text, reason });
      for (const ping of this._pings.splice(0)) ping.resolve({ ok: false, error: this.state.error });
      this.onEndpoints([]);
      if (this.wanted && !NATIVE_NOT_THERE.has(reason)) this._scheduleRetry();
    });
    try {
      port.postMessage({ type: 'watch', protocol: NATIVE_PROTOCOL_VERSION });
    } catch (error) {
      this.log('the native helper did not take the watch request', error);
    }
  }

  _scheduleRetry() {
    this._cancelRetry();
    const delay = NATIVE_RETRY_DELAYS_MS[Math.min(this._attempt, NATIVE_RETRY_DELAYS_MS.length - 1)];
    this._attempt += 1;
    this._retry = this.timers.setTimeout(() => {
      this._retry = null;
      if (this.wanted) this.connect();
    }, delay);
  }

  _cancelRetry() {
    if (this._retry !== null) {
      this.timers.clearTimeout(this._retry);
      this._retry = null;
    }
  }

  _set(state) {
    this.state = state;
    this.onChange(state);
  }

  _answering(version) {
    this._attempt = 0;
    if (this.state.ok !== true || (version && version !== this.state.version)) {
      this._set({ ok: true, version: version || this.state.version, error: null, reason: null });
    }
  }

  _onMessage(message) {
    if (!message || typeof message !== 'object') return;
    if (message.type === 'hello' || message.type === 'pong') {
      this._answering(typeof message.host_version === 'string' ? message.host_version.slice(0, 32) : null);
      if (message.type === 'pong') {
        for (const ping of this._pings.splice(0)) ping.resolve({ ok: true, version: this.state.version });
      }
    } else if (message.type === 'endpoints' && Array.isArray(message.endpoints)) {
      this._answering(null);
      const endpoints = [];
      for (const entry of message.endpoints.slice(0, 8)) {
        const ws = entry && loopbackWsUrl(entry.ws, '/connector');
        if (ws && isIdentifier(entry.install_id) && isIdentifier(entry.boot_id)) {
          endpoints.push({ installId: entry.install_id, ws, bootId: entry.boot_id, clientName: typeof entry.client_name === 'string' ? entry.client_name.slice(0, 40) : 'KAIT' });
        }
      }
      this.onEndpoints(endpoints);
    } else if (message.type === 'error') {
      const code = String(message.code || 'error').slice(0, 64);
      this._set({ ok: false, version: this.state.version, error: code, reason: code === 'endpoints_dir_unreadable' ? 'unreadable' : 'error' });
    }
  }

  /** Is the helper installed and answering? (connect page and popup hints) */
  ping(timeoutMs = 2_000) {
    this.connect();
    if (!this.port) return Promise.resolve({ ok: false, error: this.state.error });
    const waiter = deferred();
    this._pings.push(waiter);
    const timer = this.timers.setTimeout(() => waiter.resolve({ ok: false, error: 'timeout' }), timeoutMs);
    try {
      this.port.postMessage({ type: 'ping', protocol: NATIVE_PROTOCOL_VERSION });
    } catch (error) {
      waiter.resolve({ ok: false, error: String(error?.message || error) });
    }
    return waiter.promise.finally(() => {
      this.timers.clearTimeout(timer);
      // Asked before any pairing exists (the approval page): do not keep the helper running.
      if (!this.wanted) this.disconnect();
    });
  }

  disconnect() {
    const port = this.port;
    this.port = null;
    if (port) {
      try {
        port.disconnect();
      } catch (error) {
        this.log('closing the native helper port failed', error);
      }
    }
  }
}

// ========================================================================= one connection
class ControlChannel {
  constructor({ connector, installId, wsUrl }) {
    this.connector = connector;
    this.installId = installId;
    this.wsUrl = wsUrl;
    this.trustId = null;
    this.clientName = 'KAIT';
    this.state = 'connecting';
    this.socket = null;
    this.cipher = null;
    this.baseKey = null;
    this.forgotten = false;
    this.wasEstablished = false;
    this.connectorState = null;
    this.closeCode = null;
    this._plain = [];
    this._plainWaiter = null;
    this._rawDuringBind = [];
    this._first = deferred();
    this._closed = deferred();
    this._ping = null;
    this._lastSeen = 0;
  }

  get established() {
    return this.state === 'established';
  }

  get timers() {
    return this.connector.timers;
  }

  _openSocket() {
    return new Promise((resolve, reject) => {
      let settled = false;
      const socket = new this.connector.WebSocketImpl(this.wsUrl);
      this.socket = socket;
      const timer = this.timers.setTimeout(() => {
        if (settled) return;
        settled = true;
        reject(new ChannelError('timeout', closeMessage(0)));
        try {
          socket.close();
        } catch {
          // Already closing.
        }
      }, HANDSHAKE_TIMEOUT_MS);
      socket.onopen = () => {
        if (settled) return;
        settled = true;
        this.timers.clearTimeout(timer);
        this._lastSeen = this.timers.now();
        resolve();
      };
      socket.onerror = () => {
        if (settled) return;
        settled = true;
        this.timers.clearTimeout(timer);
        reject(new ChannelError('unreachable', closeMessage(0)));
      };
      socket.onmessage = (event) => this._onRaw(event?.data);
      socket.onclose = (event) => {
        if (!settled) {
          settled = true;
          this.timers.clearTimeout(timer);
          reject(new ChannelError('closed', closeMessage(event?.code), event?.code ?? null));
        }
        this._onClose(event?.code ?? null);
      };
    });
  }

  _sendPlain(message) {
    if (!this.socket || this.socket.readyState !== SOCKET_OPEN) {
      throw new ChannelError('closed', closeMessage(0));
    }
    this.socket.send(JSON.stringify(message));
  }

  _onRaw(data) {
    this._lastSeen = this.timers.now();
    if (this.state === 'binding') {
      this._rawDuringBind.push(data);
      return;
    }
    if (this.cipher) {
      this.cipher.open(data).then(
        (inner) => this._onInner(inner),
        (error) => {
          this.connector.log('a control frame failed its integrity check; closing', error instanceof EnvelopeError ? error.message : 'error');
          this.close(CLOSE.AUTH, 'integrity check failed');
        },
      );
      return;
    }
    let frame;
    try {
      frame = parsePlainHubFrame(data);
    } catch (error) {
      this.connector.log('invalid frame before authentication', error.message);
      this.close(CLOSE.PROTOCOL, 'invalid frame');
      return;
    }
    if (this._plainWaiter) {
      const waiter = this._plainWaiter;
      this._plainWaiter = null;
      waiter.resolve(frame);
    } else {
      this._plain.push(frame);
    }
  }

  _nextPlain() {
    if (this._plain.length) return Promise.resolve(this._plain.shift());
    const waiter = deferred();
    this._plainWaiter = waiter;
    const timer = this.timers.setTimeout(() => waiter.reject(new ChannelError('timeout', closeMessage(0))), HANDSHAKE_TIMEOUT_MS);
    return waiter.promise.finally(() => this.timers.clearTimeout(timer));
  }

  async _bind(key, clientNonce, serverNonce) {
    this.state = 'binding';
    const channel = await deriveChannel(key, { trustId: this.trustId, generation: KEY_GENERATION, clientNonce, serverNonce });
    this.baseKey = channel.base;
    this.cipher = new ChannelCipher({ sendKey: channel.e2h, receiveKey: channel.h2e });
    this.state = 'authenticating';
    for (const data of this._rawDuringBind.splice(0)) {
      this._onRaw(data);
    }
  }

  _firstInner() {
    const timer = this.timers.setTimeout(() => this._first.reject(new ChannelError('timeout', closeMessage(0))), HANDSHAKE_TIMEOUT_MS);
    return this._first.promise.finally(() => this.timers.clearTimeout(timer));
  }

  _onInner(inner) {
    try {
      validateHubInner(inner);
    } catch (error) {
      this.connector.log('invalid control frame', error.message);
      this.close(CLOSE.PROTOCOL, 'invalid control frame');
      return;
    }
    if (this.state === 'authenticating') {
      if (inner.type !== 'welcome' && inner.type !== 'revoke') {
        this.close(CLOSE.PROTOCOL, 'expected welcome');
        return;
      }
      this.state = 'established';
      this.wasEstablished = true;
      this._startPing();
      this._first.resolve(inner);
      return;
    }
    this.connector._onHubFrame(this, inner);
  }

  _description() {
    return this.connector._description();
  }

  /** Reconnect with a stored pairing; resolves with the first authenticated frame (welcome or revoke). */
  async authenticate(meta, key) {
    this.trustId = meta.trust_id;
    this.clientName = meta.client_name || 'KAIT';
    await this._openSocket();
    const description = await this._description();
    const clientNonce = newNonce();
    this._sendPlain({
      type: 'hello',
      protocol: CONTROL_PROTOCOL_VERSION,
      trust_id: meta.trust_id,
      install_id: meta.install_id,
      client_nonce: clientNonce,
      ...description,
      paused: this.connector.control.paused,
      host: this.connector.native.state.ok ? { version: this.connector.native.state.version || '' } : null,
    });
    const challenge = await this._nextPlain();
    if (challenge.type === 'auth_failed') {
      throw new ChannelError('unknown_trust', 'KAIT has no record of this pairing.');
    }
    if (challenge.type !== 'challenge') {
      this.close(CLOSE.PROTOCOL, 'expected challenge');
      throw new ChannelError('protocol', closeMessage(CLOSE.PROTOCOL));
    }
    const serverOk = await verifyMac(key, messages.authServer(meta.trust_id, meta.install_id, KEY_GENERATION, clientNonce, challenge.server_nonce), challenge.server_proof);
    if (!serverOk) {
      // Whoever answered does not hold K: tell it nothing.
      this.close(CLOSE.AUTH, 'server proof failed');
      throw new ChannelError('server_proof_failed', 'The program answering on this port could not prove it is KAIT.');
    }
    const proof = await macB64u(key, messages.authExtension(meta.trust_id, meta.install_id, KEY_GENERATION, challenge.server_nonce, clientNonce));
    this._sendPlain({ type: 'auth', client_proof: proof });
    await this._bind(key, clientNonce, challenge.server_nonce);
    return this._firstInner();
  }

  /** First pairing; stores the key only after KAIT's key confirmation verified. */
  async pair(params, decision) {
    await this._openSocket();
    const description = await this._description();
    if (decision !== 'approved') {
      this._sendPlain({ type: 'pair', protocol: CONTROL_PROTOCOL_VERSION, ticket: params.ticket, decision: 'denied', ...description });
      await this._nextPlain().catch(() => null);
      this.close(CLOSE.NORMAL, 'declined');
      return { declined: true };
    }
    const own = await generateEcdhKeyPair();
    const clientNonce = newNonce();
    this._sendPlain({
      type: 'pair',
      protocol: CONTROL_PROTOCOL_VERSION,
      ticket: params.ticket,
      decision: 'approved',
      ecdh_public: own.publicB64u,
      client_nonce: clientNonce,
      ...description,
    });
    const paired = await this._nextPlain();
    if (paired.type !== 'paired') {
      this.close(CLOSE.PROTOCOL, 'expected paired');
      throw new ChannelError('protocol', closeMessage(CLOSE.PROTOCOL));
    }
    if (paired.install_id !== params.installId) {
      this.close(CLOSE.PROTOCOL, 'another installation answered');
      throw new ChannelError('protocol', 'A different KAIT installation answered this request.');
    }
    this.trustId = paired.trust_id;
    this.clientName = typeof paired.client_name === 'string' && paired.client_name ? paired.client_name.slice(0, 40) : 'KAIT';
    const key = await deriveTrustKey({
      privateKey: own.privateKey,
      peerPublic: paired.ecdh_public,
      ticket: params.ticket,
      trustId: paired.trust_id,
      installId: paired.install_id,
      extensionId: this.connector.extensionId,
      pairingCode: params.pairingCode,
    });
    const confirmed = await verifyMac(key, messages.pairServer(paired.trust_id, paired.install_id, clientNonce, paired.server_nonce), paired.key_confirm);
    if (!confirmed) {
      this.close(CLOSE.AUTH, 'key confirmation failed');
      throw new ChannelError('key_confirmation_failed', 'KAIT could not confirm the pairing (the request may be from somewhere else).');
    }
    const now = this.timers.now();
    const meta = {
      trust_id: paired.trust_id,
      install_id: paired.install_id,
      client_name: this.clientName,
      account_hint: typeof paired.account_hint === 'string' ? paired.account_hint.slice(0, 16) : '',
      family: description.browser.family || '',
      created_at: now,
      last_auth_at: now,
      status: TRUST_STATUS.ACTIVE,
      stale: false,
    };
    await this.connector.trustStore.add(meta, key);
    try {
      this._sendPlain({ type: 'paired_ack', key_confirm: await macB64u(key, messages.pairExtension(paired.trust_id, paired.install_id, paired.server_nonce, clientNonce)) });
      await this._bind(key, clientNonce, paired.server_nonce);
      const first = await this._firstInner();
      if (first.type !== 'welcome') throw new ChannelError('protocol', closeMessage(CLOSE.PROTOCOL));
      return { declined: false, meta, welcome: first };
    } catch (error) {
      // KAIT never confirmed our half: do not keep a pairing it does not have.
      await this.connector.trustStore.remove(paired.trust_id).catch(() => {});
      throw error;
    }
  }

  send(inner) {
    if (!this.cipher || this.state !== 'established') {
      return Promise.reject(new ChannelError('closed', 'not connected'));
    }
    return this.cipher.sealAndSend(inner, (text) => {
      if (!this.socket || this.socket.readyState !== SOCKET_OPEN) throw new ChannelError('closed', 'not connected');
      this.socket.send(text);
    });
  }

  _startPing() {
    this._ping = this.timers.setInterval(() => {
      if (this.state !== 'established') return;
      if (this.timers.now() - this._lastSeen > CONTROL_IDLE_TIMEOUT_MS) {
        this.close(CLOSE.TIMEOUT, 'KAIT stopped answering');
        return;
      }
      this.send({ type: 'ping', t: this.timers.now() }).catch(() => {});
    }, CONTROL_PING_INTERVAL_MS);
  }

  close(code, reason) {
    if (this.socket) {
      try {
        this.socket.close(code, reason);
      } catch {
        // Already closing.
      }
    }
    this._onClose(code);
  }

  _onClose(code) {
    if (this.state === 'closed') return;
    this.state = 'closed';
    this.closeCode = code;
    if (this._ping !== null) {
      this.timers.clearInterval(this._ping);
      this._ping = null;
    }
    const error = new ChannelError('closed', closeMessage(code), code);
    if (this._plainWaiter) {
      this._plainWaiter.reject(error);
      this._plainWaiter = null;
    }
    // Frames that arrived before the close (for example KAIT's "revoked" right before it closes)
    // are verified and handled first.
    const settle = () => {
      this._first.reject(error);
      this._closed.resolve(code);
      this.connector._onChannelClosed(this, code);
    };
    if (this.cipher) {
      this.cipher.drain().then(settle, settle);
    } else {
      settle();
    }
  }
}

// =============================================================================== connector
export class Connector {
  /**
   * @param {object} deps
   * @param {Function} deps.WebSocketImpl
   * @param {import('./trust_store.js').TrustStore} deps.trustStore
   * @param {{get: Function, set: Function}} deps.storage chrome.storage.local-like (control, policy)
   * @param {import('./agent_group.js').WorkspaceManager} deps.workspaces
   * @param {(options: object) => object} deps.createRelaySession
   * @param {NativeHost} deps.native
   * @param {string} deps.extensionId chrome.runtime.id
   * @param {{list: string[], reloadRequired: boolean, missing: string[]}} deps.capabilities
   */
  constructor({ WebSocketImpl, trustStore, storage, workspaces, createRelaySession, native, extensionId, extensionVersion, capabilities, browserInfo, fileAccess, onChange, timers, log }) {
    this.WebSocketImpl = WebSocketImpl;
    this.trustStore = trustStore;
    this.storage = storage;
    this.workspaces = workspaces;
    this.createRelaySession = createRelaySession;
    this.native = native;
    this.extensionId = extensionId;
    this.extensionVersion = extensionVersion ?? '';
    this.capabilities = capabilities;
    this.browserInfo = browserInfo ?? (async () => ({ userAgent: '', product: '', family: '' }));
    this.fileAccess = fileAccess ?? (async () => null);
    this.onChange = onChange ?? (() => {});
    this.timers = timers ?? defaultTimers;
    this.log = log ?? (() => {});
    this.control = { paused: false, paused_at: null, reason: null };
    this.policy = { allowCloseSharedTabs: false };
    /** trust_id -> ControlChannel */
    this.channels = new Map();
    /**
     * session_key -> {session, trustId, label}. A session belongs to its trust, not to the control
     * channel that offered it: it keeps running when that channel drops and the trust reconnects,
     * and it reports over whichever channel of the trust is live now (see _liveChannel).
     */
    this.sessions = new Map();
    /** session_key -> {trustId, cancelled: null | {code, message}} for offers still being set up. */
    this.pendingOffers = new Map();
    /** install_id -> {ws, bootId, source} */
    this.endpoints = new Map();
    /** install_id -> the last boot id the helper reported (kept while KAIT is gone: restart = new id). */
    this.bootIds = new Map();
    /**
     * trust_id -> {timer, attempt}: a reconnect waiting out its backoff (timer set) or in flight
     * (timer null, keeps the attempt count for the next backoff). An entry makes _reconcile skip the
     * pairing, so every path that ends an attempt without a next one must remove it (_dropRetry).
     */
    this.retries = new Map();
    /** trust_id -> token of the _connect running now (so two callers never connect the same pairing). */
    this.connecting = new Map();
    this.revokeWaiters = new Map();
    this.lastErrors = new Map();
    this._trusts = [];
    /** The helper state KAIT last heard about (nativeChanged). */
    this._reportedNativeOk = undefined;
  }

  // -------------------------------------------------------------------- startup
  async start() {
    this.control = await loadControl(this.storage);
    this.policy = await loadPolicy(this.storage);
    await this._reloadTrusts();
    this._changed();
  }

  /** The helper stays connected exactly while a pairing exists (it is how KAIT is found again). */
  async _reloadTrusts() {
    this._trusts = await this.trustStore.list();
    this.native.keepConnected(this._trusts.length > 0);
    return this._trusts;
  }

  /** The helper started or stopped answering: tell every connected KAIT (its auto-reconnect row). */
  nativeChanged() {
    const ok = this.native.state.ok;
    if (ok === this._reportedNativeOk) return;
    this._reportedNativeOk = ok;
    for (const channel of this.channels.values()) this._sendStatus(channel);
  }

  async _description() {
    const browser = await this.browserInfo();
    const fileAccess = await this.fileAccess();
    return {
      extension: { version: this.extensionVersion, capabilities: [...this.capabilities.list] },
      browser: { family: browser.family || '', product: browser.product || '', userAgent: browser.userAgent || '' },
      ...(typeof fileAccess === 'boolean' ? { fileAccess } : {}),
    };
  }

  // ------------------------------------------------------------------- discovery
  /** The native helper's current list of running KAIT hubs. */
  onEndpoints(endpoints) {
    const seen = new Set();
    for (const endpoint of endpoints) {
      seen.add(endpoint.installId);
      const previous = this.endpoints.get(endpoint.installId);
      const lastBoot = previous ? previous.bootId : this.bootIds.get(endpoint.installId);
      this.endpoints.set(endpoint.installId, { ws: endpoint.ws, bootId: endpoint.bootId, source: 'native' });
      this.bootIds.set(endpoint.installId, endpoint.bootId);
      if (lastBoot !== endpoint.bootId) {
        // KAIT (re)started - also when the helper reported it gone in between: earlier refusals and
        // any backoff were about the previous process, so connect now instead of waiting them out.
        // The same process listed again keeps its backoff (a rate limit is not cut short).
        for (const meta of this._trusts) {
          if (meta.install_id === endpoint.installId) this._dropRetry(meta.trust_id);
        }
      }
    }
    for (const [installId, endpoint] of [...this.endpoints]) {
      if (endpoint.source === 'native' && !seen.has(installId)) this.endpoints.delete(installId);
    }
    this._reconcile().catch((error) => this.log('reconnecting to KAIT failed', error));
  }

  /** Connect every stored pairing whose KAIT is known to be running and is not connected yet. */
  async _reconcile() {
    await this._reloadTrusts();
    for (const meta of this._trusts) {
      const endpoint = this.endpoints.get(meta.install_id);
      if (!endpoint || this.channels.has(meta.trust_id) || this.connecting.has(meta.trust_id) || this.retries.has(meta.trust_id)) continue;
      if (meta.stale && meta.stale_boot && meta.stale_boot === endpoint.bootId) continue;
      this._connect(meta, endpoint).catch(() => {
        // Recorded by _onConnectFailed.
      });
    }
  }

  async _connect(meta, endpoint) {
    // Marked before the first await: the channel is only registered once the key is loaded.
    const token = {};
    this.connecting.set(meta.trust_id, token);
    try {
      const key = await this.trustStore.key(meta.trust_id);
      if (!key) {
        await this.trustStore.update(meta.trust_id, { stale: true, stale_reason: 'key_missing' });
        throw new ChannelError('key_missing', 'The key of this pairing is missing in this browser.');
      }
      const channel = new ControlChannel({ connector: this, installId: meta.install_id, wsUrl: endpoint.ws });
      this.channels.set(meta.trust_id, channel);
      try {
        const first = await channel.authenticate(meta, key);
        await this._onEstablished(channel, meta, first);
        return channel;
      } catch (error) {
        if (this.channels.get(meta.trust_id) === channel) this.channels.delete(meta.trust_id);
        if (channel.state !== 'closed') channel.close(CLOSE.NORMAL, 'handshake failed');
        await this._onConnectFailed(meta, endpoint, error);
        throw error;
      }
    } finally {
      if (this.connecting.get(meta.trust_id) === token) this.connecting.delete(meta.trust_id);
    }
  }

  async _onConnectFailed(meta, endpoint, error) {
    const code = error instanceof ChannelError ? error.code : 'error';
    this.lastErrors.set(meta.trust_id, code);
    if (code === 'unknown_trust') {
      // Not authenticated: remember it for this KAIT process only, keep the key.
      await this.trustStore.update(meta.trust_id, { stale: true, stale_reason: 'unknown_trust', stale_boot: endpoint.bootId ?? null });
      this._changed();
      return;
    }
    if (error?.closeCode === CLOSE.REPLACED) return;
    this._scheduleRetry(meta, error?.closeCode === CLOSE.RATE_LIMITED ? RATE_LIMIT_BACKOFF_MS : null);
    this._changed();
  }

  _scheduleRetry(meta, fixedDelay) {
    const endpoint = this.endpoints.get(meta.install_id);
    if (!endpoint) {
      // KAIT is not listed (the helper reported it gone): nothing to retry. The helper's next report
      // or a Reconnect page starts over; a leftover entry would make every reconcile skip this pairing.
      this._dropRetry(meta.trust_id);
      return;
    }
    const previous = this.retries.get(meta.trust_id);
    const attempt = previous ? previous.attempt + 1 : 0;
    if (endpoint.source !== 'native' && attempt >= RECONNECT_DELAYS_MS.length) {
      // An address from a "Reconnect" page is not retried forever.
      this.endpoints.delete(meta.install_id);
      this._dropRetry(meta.trust_id);
      return;
    }
    const delay = fixedDelay ?? RECONNECT_DELAYS_MS[Math.min(attempt, RECONNECT_DELAYS_MS.length - 1)];
    if (previous) this.timers.clearTimeout(previous.timer);
    const entry = { timer: null, attempt };
    entry.timer = this.timers.setTimeout(() => {
      if (this.retries.get(meta.trust_id) !== entry) return; // dropped or replaced meanwhile
      this.retries.delete(meta.trust_id);
      const current = this.endpoints.get(meta.install_id);
      if (!current || this.channels.has(meta.trust_id) || this.connecting.has(meta.trust_id)) return;
      // In flight: the entry keeps the attempt count; a failure replaces it with the next retry
      // (_onConnectFailed), every other outcome removes it here.
      const inFlight = { timer: null, attempt };
      this.retries.set(meta.trust_id, inFlight);
      this._connect(meta, current)
        .catch(() => {
          // Recorded by _onConnectFailed.
        })
        .finally(() => {
          if (this.retries.get(meta.trust_id) === inFlight) this.retries.delete(meta.trust_id);
        });
    }, delay);
    this.retries.set(meta.trust_id, entry);
  }

  _dropRetry(trustId) {
    const retry = this.retries.get(trustId);
    if (!retry) return;
    this.timers.clearTimeout(retry.timer);
    this.retries.delete(trustId);
  }

  async _onEstablished(channel, meta, first) {
    this.lastErrors.delete(meta.trust_id);
    if (first.type === 'revoke') {
      await this._onHubRevoke(channel);
      return;
    }
    channel.connectorState = first.state && first.state.connector ? first.state.connector : null;
    const fresh = await this.trustStore.update(meta.trust_id, {
      last_auth_at: this.timers.now(),
      stale: false,
      stale_reason: null,
      stale_boot: null,
      client_name: typeof first.client_name === 'string' ? first.client_name.slice(0, 40) : meta.client_name,
      account_hint: typeof first.account_hint === 'string' ? first.account_hint.slice(0, 16) : meta.account_hint,
    });
    if (fresh && fresh.status === TRUST_STATUS.PENDING_REVOKE) {
      // The owner disconnected this browser while KAIT was away: tell KAIT now.
      await this._deliverBrowserRevoke(channel);
      return;
    }
    await this._reloadTrusts();
    // Answer the welcome at once: for a new pairing this is KAIT's proof that the welcome arrived
    // (KAIT keeps the pairing only then, as this side keeps the key only with the welcome).
    this._sendStatus(channel);
    this._changed();
  }

  _onChannelClosed(channel, code) {
    const trustId = channel.trustId;
    if (trustId && this.channels.get(trustId) === channel) {
      this.channels.delete(trustId);
    }
    const waiter = trustId ? this.revokeWaiters.get(trustId) : null;
    if (waiter) waiter.reject(new ChannelError('closed', 'closed before KAIT confirmed'));
    if (!trustId || channel.forgotten || !channel.wasEstablished) {
      // A handshake that failed is retried by _onConnectFailed; a forgotten pairing never is.
      this._changed();
      return;
    }
    const meta = this._trusts.find((trust) => trust.trust_id === trustId);
    if (meta && code !== CLOSE.REPLACED && code !== CLOSE.NORMAL) {
      this._scheduleRetry(meta, code === CLOSE.RATE_LIMITED ? RATE_LIMIT_BACKOFF_MS : null);
    }
    this._changed();
  }

  // ---------------------------------------------------------------- owner pages
  /** connect.html, mode "pair": the owner's one approval (or denial). */
  async pair(params, decision) {
    const channel = new ControlChannel({ connector: this, installId: params.installId, wsUrl: params.hubUrl });
    let result;
    try {
      result = await channel.pair(params, decision);
    } catch (error) {
      if (channel.state !== 'closed') channel.close(CLOSE.NORMAL, 'pairing failed');
      throw error instanceof ChannelError ? new Error(error.message) : error;
    }
    if (result.declined) {
      return { declined: true };
    }
    this.channels.set(result.meta.trust_id, channel);
    if (!this.endpoints.has(params.installId)) {
      this.endpoints.set(params.installId, { ws: params.hubUrl, bootId: null, source: 'pairing' });
    }
    // From now on the helper finds KAIT after restarts (_reloadTrusts keeps it connected).
    await this._onEstablished(channel, result.meta, result.welcome);
    return { declined: false, trustId: result.meta.trust_id, clientName: result.meta.client_name, accountHint: result.meta.account_hint };
  }

  /** connect.html, mode "resume": the owner's manual reconnect when the helper is missing. */
  async resume(params) {
    await this._reloadTrusts();
    const trusts = this._trusts.filter((meta) => meta.install_id === params.installId);
    if (!trusts.length) {
      throw new Error('This browser has no pairing with this KAIT. Connect it from KAIT first.');
    }
    this.endpoints.set(params.installId, { ws: params.hubUrl, bootId: null, source: 'resume' });
    const outcomes = await Promise.all(
      trusts.map(async (meta) => {
        const existing = this.channels.get(meta.trust_id);
        if (existing && existing.established) return { trustId: meta.trust_id, ok: true };
        if (existing) existing.close(CLOSE.NORMAL, 'resuming');
        this._dropRetry(meta.trust_id);
        try {
          await this._connect(meta, this.endpoints.get(params.installId));
          return { trustId: meta.trust_id, ok: true };
        } catch (error) {
          return { trustId: meta.trust_id, ok: false, error: error.message };
        }
      }),
    );
    return { connected: outcomes.filter((item) => item.ok).map((item) => item.trustId), failed: outcomes.filter((item) => !item.ok) };
  }

  /** The popup's Stop, or Cancel on the browser's debugging bar: pause until the owner allows again. */
  async stopAll(reason) {
    const already = this.control.paused;
    this.control = { paused: true, paused_at: this.timers.now(), reason };
    this._cancelOffers(null, REFUSAL.PAUSED_BY_OWNER, PAUSED_MESSAGE);
    await saveControl(this.storage, this.control);
    const bye = reason === OWNER_STOP_REASON.INFOBAR_CANCEL ? STOP_REASON.INFOBAR_CANCEL : STOP_REASON.OWNER_STOP;
    for (const entry of [...this.sessions.values()]) {
      entry.session.stop(bye, { notifyRelay: true });
    }
    if (!already || reason === OWNER_STOP_REASON.POPUP_STOP) {
      for (const channel of this.channels.values()) {
        if (channel.established) {
          channel.send({ type: 'owner_stop', scope: 'all', reason, paused: true }).catch(() => {});
        }
      }
    }
    this._changed();
  }

  /** The popup's "Allow again": the only way out of a pause. */
  async resumeOwner() {
    this.control = { paused: false, paused_at: null, reason: null };
    await saveControl(this.storage, this.control);
    for (const channel of this.channels.values()) {
      if (channel.established) channel.send({ type: 'owner_resume' }).catch(() => {});
    }
    this._changed();
  }

  async setPolicy(policy) {
    this.policy = { allowCloseSharedTabs: Boolean(policy.allowCloseSharedTabs) };
    await savePolicy(this.storage, this.policy);
    for (const entry of this.sessions.values()) {
      entry.session.setPolicy(this.policy);
    }
    this._changed();
  }

  /** The popup's "Disconnect this browser": effective here at once; KAIT is told now or later. */
  async revokeTrust(trustId) {
    this._cancelOffers(trustId, REFUSAL.REVOKE_PENDING, REVOKE_PENDING_MESSAGE);
    const meta = await this.trustStore.get(trustId);
    if (!meta) return { revoked: false, delivered: false };
    await this.trustStore.update(trustId, { status: TRUST_STATUS.PENDING_REVOKE });
    await this._reloadTrusts();
    this._endSessionsOf(trustId, STOP_REASON.REVOKED);
    const channel = this.channels.get(trustId);
    let delivered = false;
    if (channel && channel.established) {
      delivered = await this._deliverBrowserRevoke(channel);
    }
    this._changed();
    return { revoked: true, delivered };
  }

  async _deliverBrowserRevoke(channel) {
    const trustId = channel.trustId;
    const waiter = deferred();
    this.revokeWaiters.set(trustId, waiter);
    const timer = this.timers.setTimeout(() => waiter.reject(new ChannelError('timeout', 'KAIT did not confirm')), REVOKE_DELIVERY_TIMEOUT_MS);
    try {
      await channel.send({ type: 'revoke', reason: REVOKE_FROM_BROWSER });
      await waiter.promise;
    } catch {
      return false;
    } finally {
      this.timers.clearTimeout(timer);
      this.revokeWaiters.delete(trustId);
    }
    channel.forgotten = true;
    await this.trustStore.remove(trustId);
    await this._reloadTrusts();
    channel.close(CLOSE.NORMAL, 'revoked');
    return true;
  }

  /** Delete a pairing only here (for a stale one KAIT no longer knows). */
  async forgetTrust(trustId) {
    this._endSessionsOf(trustId, STOP_REASON.REVOKED);
    const channel = this.channels.get(trustId);
    if (channel) {
      channel.forgotten = true;
      channel.close(CLOSE.NORMAL, 'forgotten');
    }
    this._dropRetry(trustId);
    await this.trustStore.remove(trustId);
    await this._reloadTrusts();
    this._changed();
  }

  // -------------------------------------------------------------- hub frames
  _onHubFrame(channel, inner) {
    switch (inner.type) {
      case 'state':
        channel.connectorState = inner.connector && typeof inner.connector === 'object' ? inner.connector : null;
        this._changed();
        break;
      case 'session_offer':
        this._onOffer(channel, inner).catch((error) => this.log('handling a session offer failed', error));
        break;
      case 'session_end': {
        const entry = this.sessions.get(inner.session_key);
        if (entry && entry.trustId === channel.trustId) {
          const reason = ['session_ended', 'policy_disabled', 'revoked'].includes(inner.reason) ? inner.reason : STOP_REASON.SESSION_ENDED;
          entry.session.stop(reason, { notifyRelay: false });
        }
        break;
      }
      case 'revoke':
        this._onHubRevoke(channel).catch((error) => this.log('handling a revocation failed', error));
        break;
      case 'revoked': {
        const waiter = this.revokeWaiters.get(channel.trustId);
        if (waiter) waiter.resolve();
        break;
      }
      default:
        break;
    }
  }

  /** KAIT revoked this pairing (authenticated): end its sessions, acknowledge, forget the key. */
  async _onHubRevoke(channel) {
    const trustId = channel.trustId;
    channel.forgotten = true;
    this._endSessionsOf(trustId, STOP_REASON.REVOKED);
    await channel.send({ type: 'revoke_ack' }).catch(() => {});
    await this.trustStore.remove(trustId);
    await this._reloadTrusts();
    this._changed();
  }

  async _onOffer(channel, offer) {
    const sessionKey = offer.session_key;
    const trustId = channel.trustId;
    const refuse = (code, message) =>
      channel.send({ type: 'session_refused', session_key: sessionKey, code, message: message.slice(0, 200) }).catch(() => {});
    if (this.control.paused) return refuse(REFUSAL.PAUSED_BY_OWNER, PAUSED_MESSAGE);
    if (this.capabilities.reloadRequired) return refuse(REFUSAL.RELOAD_REQUIRED, 'The extension must be reloaded.');
    const running = [...this.sessions.values(), ...this.pendingOffers.values()].filter((entry) => entry.trustId === trustId).length;
    if (running >= MAX_SESSIONS_PER_TRUST) return refuse(REFUSAL.BUSY, 'This browser already runs the maximum number of KAIT sessions.');
    const pending = { trustId, cancelled: null };
    this.pendingOffers.set(sessionKey, pending);
    try {
      return await this._setUpOffer(channel, offer, pending, refuse);
    } finally {
      this.pendingOffers.delete(sessionKey);
    }
  }

  /** Why an offer still being set up must not go on (the owner's Stop or Disconnect came meanwhile), or null. */
  _offerBlocked(pending) {
    if (pending.cancelled) return pending.cancelled;
    if (this.control.paused) return { code: REFUSAL.PAUSED_BY_OWNER, message: PAUSED_MESSAGE };
    return null;
  }

  /** The owner's Stop (every pairing) or Disconnect (one pairing) cancels offers still being set up. */
  _cancelOffers(trustId, code, message) {
    for (const pending of this.pendingOffers.values()) {
      if (!pending.cancelled && (trustId === null || pending.trustId === trustId)) pending.cancelled = { code, message };
    }
  }

  async _setUpOffer(channel, offer, pending, refuse) {
    const sessionKey = offer.session_key;
    const trustId = pending.trustId;
    const meta = await this.trustStore.get(trustId);
    if (!meta || meta.status !== TRUST_STATUS.ACTIVE) return refuse(REFUSAL.REVOKE_PENDING, REVOKE_PENDING_MESSAGE);
    let blocked = this._offerBlocked(pending);
    if (blocked) return refuse(blocked.code, blocked.message);
    const relayUrl = loopbackWsUrl(offer.relay, '/extension');
    const label = sanitizeAiLabel(offer.ai_label);
    let workspace;
    try {
      workspace = await this.workspaces.startSession({ sessionKey, label, trustId });
    } catch (error) {
      this.log('opening the KAIT window failed', error);
      return refuse(REFUSAL.WINDOW_CREATE_FAILED, 'The browser did not open a KAIT window.');
    }
    const token = await deriveRelayToken(channel.baseKey, sessionKey);
    const description = await this._description();
    const current = await this.trustStore.get(trustId);
    blocked = this._offerBlocked(pending);
    if (!blocked && (!current || current.status !== TRUST_STATUS.ACTIVE)) {
      blocked = { code: REFUSAL.REVOKE_PENDING, message: REVOKE_PENDING_MESSAGE };
    }
    if (blocked) {
      await this._restWorkspace(sessionKey);
      return refuse(blocked.code, blocked.message);
    }
    try {
      await channel.send({ type: 'session_accepted', session_key: sessionKey });
    } catch (error) {
      await this._restWorkspace(sessionKey);
      throw error;
    }
    blocked = this._offerBlocked(pending);
    if (blocked) {
      // Stop or Disconnect came while the acceptance was on its way. KAIT hears the owner_stop or
      // revoke right behind it and closes the relay; this side never joins it.
      this.log('the owner cancelled a KAIT session before it started', blocked.code);
      await this._restWorkspace(sessionKey);
      this._sendStatus(this._liveChannel(trustId));
      return undefined;
    }
    const session = this.createRelaySession({
      relayUrl,
      token,
      sessionKey,
      clientName: channel.clientName,
      policy: this.policy,
      capabilities: [...this.capabilities.list],
      extensionVersion: this.extensionVersion,
      browserInfo: description.browser,
      fileAccess: typeof description.fileAccess === 'boolean' ? description.fileAccess : null,
      workspace: {
        createTab: (url, background) => this.workspaces.createTab(sessionKey, { url, background }),
        closeTab: (tabId) => this.workspaces.closeTab(sessionKey, tabId),
        groupIdOf: (tabId) => this.workspaces.groupIdOf(tabId),
      },
      onEnded: (reason) => this._onSessionEnded(sessionKey, reason),
      onInfobarCancel: () => {
        this.stopAll(OWNER_STOP_REASON.INFOBAR_CANCEL).catch((error) => this.log('pausing after Cancel failed', error));
      },
    });
    // No await since the last check: from here on Stop and Disconnect reach it as a running session.
    this.pendingOffers.delete(sessionKey);
    this.sessions.set(sessionKey, { session, trustId, label });
    this._changed();
    try {
      await session.start(workspace.tabs);
    } catch (error) {
      this.log('joining the KAIT session failed', error?.message || error);
      session.stop(STOP_REASON.SESSION_ENDED, { notifyRelay: false });
    }
    this._sendStatus(this._liveChannel(trustId));
    return undefined;
  }

  async _restWorkspace(sessionKey) {
    await this.workspaces.endSession(sessionKey).catch((error) => this.log('resting the KAIT workspace failed', error));
  }

  _onSessionEnded(sessionKey, reason) {
    const entry = this.sessions.get(sessionKey);
    if (!entry) return;
    this.sessions.delete(sessionKey);
    this.workspaces.endSession(sessionKey).catch((error) => this.log('resting the KAIT workspace failed', error));
    this._sendStatus(this._liveChannel(entry.trustId));
    this._changed();
    this.log('KAIT session ended', reason);
  }

  _endSessionsOf(trustId, reason) {
    this._cancelOffers(trustId, REFUSAL.REVOKE_PENDING, REVOKE_PENDING_MESSAGE);
    for (const entry of [...this.sessions.values()]) {
      if (entry.trustId === trustId) entry.session.stop(reason, { notifyRelay: true });
    }
  }

  /** The owner closed a session's KAIT window or group: that session only ends. */
  onWorkspaceClosed(sessionKey) {
    const entry = this.sessions.get(sessionKey);
    if (!entry) return;
    entry.session.stop(STOP_REASON.WORKSPACE_CLOSED_BY_OWNER, { notifyRelay: true });
    const channel = this._liveChannel(entry.trustId);
    if (channel) {
      channel
        .send({ type: 'owner_stop', scope: 'session', session_key: sessionKey, reason: OWNER_STOP_REASON.WORKSPACE_CLOSED, paused: false })
        .catch(() => {});
    }
  }

  /** The trust's control channel if it is established now (it may be newer than the one that offered a session). */
  _liveChannel(trustId) {
    const channel = this.channels.get(trustId);
    return channel && channel.established ? channel : null;
  }

  sessionForTab(tabId) {
    const sessionKey = this.workspaces.sessionOfTab(tabId);
    return sessionKey ? this.sessions.get(sessionKey)?.session ?? null : null;
  }

  sessionByKey(sessionKey) {
    return this.sessions.get(sessionKey)?.session ?? null;
  }

  _sendStatus(channel) {
    if (!channel || !channel.established) return;
    this.fileAccess()
      .then((fileAccess) =>
        channel.send({
          type: 'status',
          paused: this.control.paused,
          sessions: [...this.sessions.entries()]
            .filter(([, entry]) => entry.trustId === channel.trustId)
            .map(([sessionKey, entry]) => ({ session_key: sessionKey, tabs: entry.session.shared ? entry.session.shared.size : 0 })),
          ...(typeof fileAccess === 'boolean' ? { fileAccess } : {}),
          capabilities: [...this.capabilities.list],
          host_ok: this.native.state.ok,
          ...(this.native.state.ok === true && typeof this.native.state.version === 'string' ? { host_version: this.native.state.version } : {}),
        }),
      )
      .catch(() => {});
  }

  // -------------------------------------------------------------------- views
  status() {
    return {
      protocol: CONTROL_PROTOCOL_VERSION,
      reloadRequired: this.capabilities.reloadRequired,
      missing: [...this.capabilities.missing],
      paused: this.control.paused,
      pausedReason: this.control.reason,
      host: { ...this.native.state },
      policy: { ...this.policy },
      trusts: this._trusts.map((meta) => {
        const channel = this.channels.get(meta.trust_id);
        return {
          trustId: meta.trust_id,
          clientName: meta.client_name || 'KAIT',
          accountHint: meta.account_hint || '',
          family: meta.family || '',
          status: meta.status,
          stale: Boolean(meta.stale),
          connected: Boolean(channel && channel.established),
          connectorEnabled: channel && channel.connectorState ? channel.connectorState.enabled !== false : null,
          lastAuthAt: meta.last_auth_at ?? null,
          createdAt: meta.created_at ?? null,
          lastError: this.lastErrors.get(meta.trust_id) ?? null,
        };
      }),
      sessions: [...this.sessions.values()].map((entry) => ({
        trustId: entry.trustId,
        label: entry.label,
        tabs: entry.session.shared ? entry.session.shared.size : 0,
        state: entry.session.state,
      })),
      workspaces: this.workspaces.snapshot(),
    };
  }

  _changed() {
    try {
      this.onChange(this.status());
    } catch (error) {
      this.log('status listener failed', error);
    }
  }
}

export { ControlProtocolError };

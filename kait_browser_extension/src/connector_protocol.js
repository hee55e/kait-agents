// Control-plane wire protocol 2 between this extension and the KAIT hub
// (kait_os_main/services/browser/user_chrome_relay/hub_protocol.py is canonical).
//
// Before authentication (plain JSON):
//   extension -> hub  pair{protocol:2, ticket, decision, ecdh_public?, client_nonce?, extension, browser, fileAccess}
//   hub -> extension  paired{trust_id, install_id, client_name, account_hint, ecdh_public, server_nonce, key_confirm}
//   extension -> hub  paired_ack{key_confirm}
//   hub -> extension  pair_declined{}
//   extension -> hub  hello{protocol:2, trust_id, install_id, client_nonce, extension, browser, fileAccess, paused, host}
//   hub -> extension  challenge{generation, server_nonce, server_proof} | auth_failed{code:"unknown_trust"}
//   extension -> hub  auth{client_proof}
// After authentication every frame is an envelope {f, s, m} (connector_crypto.js ChannelCipher).
// The extension answers every welcome at once with status; for a new pairing that answer is KAIT's
// proof that the welcome arrived, and KAIT keeps the pairing only once it verifies.
// No control frame carries a page URL or title; session offers carry no token and no policy.

export const CONTROL_PROTOCOL_VERSION = 2;
export const NATIVE_HOST_NAME = 'com.kait.browser_connector';
export const NATIVE_PROTOCOL_VERSION = 1;
// When the helper stopped answering (it exited or crashed): try it again after these delays. A
// helper that is not installed is looked for by the once-a-minute alarm instead.
export const NATIVE_RETRY_DELAYS_MS = Object.freeze([1_000, 2_000, 5_000, 10_000, 30_000]);

export const CONTROL_PING_INTERVAL_MS = 20_000;
export const CONTROL_IDLE_TIMEOUT_MS = 60_000;
export const HANDSHAKE_TIMEOUT_MS = 15_000;
export const RECONNECT_DELAYS_MS = Object.freeze([1_000, 2_000, 4_000, 8_000, 16_000, 30_000]);
export const RATE_LIMIT_BACKOFF_MS = 10 * 60_000;
export const REVOKE_DELIVERY_TIMEOUT_MS = 5_000;
export const MAX_SESSIONS_PER_TRUST = 3;
export const MAX_AI_LABEL_CHARS = 24;

export const CLOSE = Object.freeze({
  NORMAL: 1000,
  GOING_AWAY: 1001,
  PROTOCOL: 4400,
  AUTH: 4401,
  FORBIDDEN: 4403,
  TIMEOUT: 4408,
  REPLACED: 4409,
  GONE: 4410,
  RATE_LIMITED: 4429,
});

export const HUB_INNER_TYPES = Object.freeze(new Set(['welcome', 'state', 'session_offer', 'session_end', 'revoke', 'revoked', 'pong']));

export const REFUSAL = Object.freeze({
  PAUSED_BY_OWNER: 'paused_by_owner',
  WINDOW_CREATE_FAILED: 'window_create_failed',
  DEBUGGER_UNAVAILABLE: 'debugger_unavailable',
  BUSY: 'busy',
  RELOAD_REQUIRED: 'reload_required',
  REVOKE_PENDING: 'revoke_pending',
});

export const OWNER_STOP_REASON = Object.freeze({
  POPUP_STOP: 'popup_stop',
  INFOBAR_CANCEL: 'infobar_cancel',
  WORKSPACE_CLOSED: 'workspace_closed_by_owner',
});

export const SESSION_END_REASONS = Object.freeze(new Set(['session_ended', 'policy_disabled', 'revoked']));
export const REVOKE_FROM_KAIT = 'revoked_in_kait';
export const REVOKE_FROM_BROWSER = 'owner_disconnected_in_browser';

const IDENTIFIER = /^[A-Za-z0-9_-]{22}$/;
const NONCE_OR_MAC = /^[A-Za-z0-9_-]{43}$/;
const ECDH_PUBLIC = /^[A-Za-z0-9_-]{87}$/;
const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost']);
const LABEL = /^[\p{L}\p{N} ._-]{1,24}$/u;

export class ControlProtocolError extends Error {}

export const isIdentifier = (value) => typeof value === 'string' && IDENTIFIER.test(value);
export const isNonceOrMac = (value) => typeof value === 'string' && NONCE_OR_MAC.test(value);

/**
 * A loopback ws:// URL on an explicit port at exactly `path` (the hub's /connector or a relay's
 * /extension); anything else is refused so no message can point the extension off this computer.
 */
export function loopbackWsUrl(raw, path) {
  let url;
  try {
    url = new URL(raw);
  } catch {
    return null;
  }
  const port = Number(url.port);
  if (
    url.protocol !== 'ws:' ||
    !LOOPBACK_HOSTS.has(url.hostname) ||
    !url.port ||
    !Number.isInteger(port) ||
    port < 1 ||
    port > 65535 ||
    url.pathname !== path ||
    url.search ||
    url.hash ||
    url.username ||
    url.password
  ) {
    return null;
  }
  return `ws://${url.hostname}:${port}${path}`;
}

/** The label on the KAIT tab group: short plain text, or just "KAIT". */
export function sanitizeAiLabel(raw) {
  if (typeof raw !== 'string') return 'KAIT';
  const text = raw.trim();
  return text && text.length <= MAX_AI_LABEL_CHARS && LABEL.test(text) ? text : 'KAIT';
}

function parseObject(text) {
  if (typeof text !== 'string') {
    throw new ControlProtocolError('control frames must be text');
  }
  let message;
  try {
    message = JSON.parse(text);
  } catch {
    throw new ControlProtocolError('control frame is not JSON');
  }
  if (!message || typeof message !== 'object' || Array.isArray(message)) {
    throw new ControlProtocolError('control frame must be an object');
  }
  return message;
}

/** A plain (pre-authentication) frame from the hub. */
export function parsePlainHubFrame(text) {
  const message = parseObject(text);
  switch (message.type) {
    case 'paired':
      if (message.protocol !== CONTROL_PROTOCOL_VERSION) throw new ControlProtocolError('unsupported control protocol');
      if (!isIdentifier(message.trust_id) || !isIdentifier(message.install_id)) throw new ControlProtocolError('invalid trust');
      if (typeof message.ecdh_public !== 'string' || !ECDH_PUBLIC.test(message.ecdh_public)) throw new ControlProtocolError('invalid key');
      if (!isNonceOrMac(message.server_nonce) || !isNonceOrMac(message.key_confirm)) throw new ControlProtocolError('invalid confirmation');
      return message;
    case 'challenge':
      if (message.generation !== 1) throw new ControlProtocolError('unsupported key generation');
      if (!isNonceOrMac(message.server_nonce) || !isNonceOrMac(message.server_proof)) throw new ControlProtocolError('invalid challenge');
      return message;
    case 'auth_failed':
    case 'pair_declined':
      return message;
    default:
      throw new ControlProtocolError('unexpected frame before authentication');
  }
}

/** An authenticated (already MAC-verified) inner frame from the hub. */
export function validateHubInner(message) {
  if (!message || !HUB_INNER_TYPES.has(message.type)) {
    throw new ControlProtocolError('unknown control frame type');
  }
  switch (message.type) {
    case 'welcome':
      if (message.protocol !== CONTROL_PROTOCOL_VERSION || !isIdentifier(message.trust_id) || !isIdentifier(message.install_id)) {
        throw new ControlProtocolError('invalid welcome');
      }
      break;
    case 'session_offer':
      if (!isIdentifier(message.session_key)) throw new ControlProtocolError('invalid session key');
      if (!loopbackWsUrl(message.relay, '/extension')) throw new ControlProtocolError('the relay must be on this computer');
      break;
    case 'session_end':
      if (!isIdentifier(message.session_key)) throw new ControlProtocolError('invalid session key');
      break;
    default:
      break;
  }
  return message;
}

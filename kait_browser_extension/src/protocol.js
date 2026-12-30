// Data-plane wire protocol shared with the KAIT relay, protocol 2
// (kait_os_main/services/browser/user_chrome_relay/protocol.py is canonical).
//
// One relay per AI session. The session is offered over the authenticated control channel
// (connector.js); the relay token is derived on both sides and never sent.
//
// Extension -> relay frames: hello, tab_shared, ready, tab_updated, tab_unshared,
//   debugger_detached, cdp_event, response, policy_changed, ping, bye.
// Relay -> extension frames: hello_ok, request{op: cdp|attach|detach|create_tab|
//   close_tab|activate_tab}, pong, shutdown.

export const PROTOCOL_VERSION = 2;
export const SESSION_MODE = 'group';
export const DEBUGGER_PROTOCOL_VERSION = '1.3';

export const HEARTBEAT_INTERVAL_MS = 20_000;
export const HEARTBEAT_TIMEOUT_MS = 60_000;
export const HELLO_TIMEOUT_MS = 10_000;
export const CONNECT_TIMEOUT_MS = 10_000;

export const CDP_SERVER_ERROR = -32000;
export const CDP_SESSION_NOT_FOUND = -32001;
export const CDP_INVALID_PARAMS = -32602;

export const TAB_ORIGIN = Object.freeze({
  // Opened by KAIT in its group, and everything those tabs open.
  AGENT: 'agent',
  // A tab the owner put into the KAIT group.
  USER: 'user',
  // Opened by a user/opener tab.
  OPENER: 'opener',
});

export const UNSHARE_REASON = Object.freeze({
  TAB_CLOSED: 'tab_closed',
  TAB_REPLACED: 'tab_replaced',
  ATTACH_LOST: 'attach_lost',
  LEFT_GROUP: 'left_group',
  WORKSPACE_CLOSED: 'workspace_closed',
  SESSION_ENDED: 'session_ended',
  PAUSED: 'paused',
});

// Why a session ended. The first seven are sent to the relay in `bye` and become its typed
// end_reason_code; the rest describe the relay's side and are never sent.
export const STOP_REASON = Object.freeze({
  OWNER_STOP: 'owner_stop',
  INFOBAR_CANCEL: 'infobar_cancel',
  WORKSPACE_CLOSED_BY_OWNER: 'workspace_closed_by_owner',
  REVOKED: 'revoked',
  SESSION_ENDED: 'session_ended',
  POLICY_DISABLED: 'policy_disabled',
  PAUSED: 'paused',
  RELAY_SHUTDOWN: 'relay_shutdown',
  RELAY_DISCONNECTED: 'relay_disconnected',
  HEARTBEAT_LOST: 'relay_heartbeat_lost',
  PROTOCOL_ERROR: 'protocol_error',
});

export const BYE_REASONS = Object.freeze(new Set([
  STOP_REASON.OWNER_STOP,
  STOP_REASON.INFOBAR_CANCEL,
  STOP_REASON.WORKSPACE_CLOSED_BY_OWNER,
  STOP_REASON.REVOKED,
  STOP_REASON.SESSION_ENDED,
  STOP_REASON.POLICY_DISABLED,
  STOP_REASON.PAUSED,
]));

export const TAB_PLACEMENT_KAIT_GROUP = 'kait_group';

export class ProtocolError extends Error {}

/** Parse a relay frame; throws ProtocolError when it is not a known object frame. */
export function parseRelayFrame(data) {
  if (typeof data !== 'string') {
    throw new ProtocolError('relay frames must be text');
  }
  let message;
  try {
    message = JSON.parse(data);
  } catch {
    throw new ProtocolError('relay frame is not JSON');
  }
  if (!message || typeof message !== 'object' || Array.isArray(message)) {
    throw new ProtocolError('relay frame must be an object');
  }
  if (!['hello_ok', 'request', 'pong', 'shutdown'].includes(message.type)) {
    throw new ProtocolError('unknown relay frame type');
  }
  if (message.type === 'request') {
    if (!Number.isInteger(message.id) || message.id < 1) {
      throw new ProtocolError('request id must be a positive integer');
    }
    if (!['cdp', 'attach', 'detach', 'create_tab', 'close_tab', 'activate_tab'].includes(message.op)) {
      throw new ProtocolError('unknown request op');
    }
  }
  return message;
}

/** Convert a chrome.* rejection into a CDP-style {code, message}. */
export function toProtocolError(error, fallbackCode = CDP_SERVER_ERROR) {
  if (error && Number.isInteger(error.code) && typeof error.message === 'string') {
    return { code: error.code, message: error.message.slice(0, 2000) };
  }
  const text = error && typeof error.message === 'string' ? error.message : String(error);
  // chrome.debugger.sendCommand rejects with the protocol error serialized as JSON.
  try {
    const parsed = JSON.parse(text);
    if (parsed && Number.isInteger(parsed.code) && typeof parsed.message === 'string') {
      return { code: parsed.code, message: parsed.message.slice(0, 2000) };
    }
  } catch {
    // Not a serialized protocol error; use the plain message below.
  }
  return { code: fallbackCode, message: text.slice(0, 2000) };
}

export class ConsentError extends Error {
  constructor(message, code = CDP_SERVER_ERROR) {
    super(message);
    this.code = code;
  }
}

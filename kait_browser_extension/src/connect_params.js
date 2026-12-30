import { CONTROL_PROTOCOL_VERSION, isIdentifier, loopbackWsUrl } from './connector_protocol.js';

// connect.html#v=2&mode=pair&hub=<ws>&ticket=<43>&install=<22>&client=KAIT&code=ABC123
// connect.html#v=2&mode=resume&hub=<ws>&install=<22>&client=KAIT   (no approval, no secret)
const TICKET_PATTERN = /^[A-Za-z0-9_-]{43}$/;
const CLIENT_PATTERN = /^[A-Za-z0-9 ._-]{1,40}$/;
const CODE_PATTERN = /^[A-Z0-9]{6}$/;
const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost']);

export class ConnectParamsError extends Error {}

/**
 * Validate a hub WebSocket URL. Only a loopback hub on an explicit port at the fixed /connector
 * path is accepted, so a crafted link cannot point the extension at a remote server.
 */
export function validateHubUrl(raw) {
  let url;
  try {
    url = new URL(raw);
  } catch {
    throw new ConnectParamsError('The KAIT address is not a valid URL.');
  }
  if (url.protocol !== 'ws:') {
    throw new ConnectParamsError('KAIT must be reached with ws:// on this computer.');
  }
  if (!LOOPBACK_HOSTS.has(url.hostname)) {
    throw new ConnectParamsError('KAIT must run on this computer (127.0.0.1).');
  }
  const normalized = loopbackWsUrl(raw, '/connector');
  if (!normalized) {
    throw new ConnectParamsError('The KAIT address has no valid port or an unexpected path.');
  }
  return { url: normalized, port: Number(url.port) };
}

/** Parse the connect page fragment written by the KAIT hub (pair or resume). */
export function parseConnectFragment(hash) {
  if (typeof hash !== 'string' || !hash.startsWith('#') || hash.length < 2) {
    throw new ConnectParamsError('This page was opened without a connection request.');
  }
  const params = new URLSearchParams(hash.slice(1));
  if (params.get('v') !== String(CONTROL_PROTOCOL_VERSION)) {
    throw new ConnectParamsError('This connection request is for a different extension version. Update KAIT or reload the extension.');
  }
  const mode = params.get('mode');
  if (mode !== 'pair' && mode !== 'resume') {
    throw new ConnectParamsError('This connection request has an unknown purpose.');
  }
  const hub = validateHubUrl(params.get('hub') ?? '');
  const installId = params.get('install') ?? '';
  if (!isIdentifier(installId)) {
    throw new ConnectParamsError('The connection request does not name the KAIT installation.');
  }
  const clientName = params.get('client') ?? 'KAIT';
  if (!CLIENT_PATTERN.test(clientName)) {
    throw new ConnectParamsError('The connection request has an invalid client name.');
  }
  const result = { mode, hubUrl: hub.url, hubPort: hub.port, installId, clientName };
  if (mode === 'resume') {
    return result;
  }
  const ticket = params.get('ticket') ?? '';
  if (!TICKET_PATTERN.test(ticket)) {
    throw new ConnectParamsError('The connection request is missing its security ticket.');
  }
  const pairingCode = params.get('code') ?? '';
  if (!CODE_PATTERN.test(pairingCode)) {
    throw new ConnectParamsError('The connection request has an invalid pairing code.');
  }
  return { ...result, ticket, pairingCode };
}

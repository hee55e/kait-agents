// Cryptography of the connector control plane (protocol 2), WebCrypto only.
// Mirrors kait_os_main/services/browser/user_chrome_relay/connector_crypto.py; the shared
// vectors in test/fixtures/connector_v2_vectors.json pin both implementations.
//
// Pairing: K = HKDF-SHA256(ECDH(P-256), salt = SHA-256(ticket),
//                          info = "kait-connector/2/trust-key\n{trust}\n{install}\n{extension id}\n{code}").
// K is a non-extractable HMAC key here; it is stored as that CryptoKey (trust_store.js) and
// never leaves this browser profile. Reconnects: the hub proves K first, the extension second,
// then both derive per-connection keys and every control frame is MAC-enveloped with a
// per-direction sequence number. Relay tokens are derived, never received.
//
// Nothing here logs. Callers never log keys, nonces, MACs, tickets or tokens.

export const KEY_GENERATION = 1;
export const LABEL_TRUST_KEY = 'kait-connector/2/trust-key';
const LABEL_PAIR_SERVER = 'kait-connector/2/pair/server';
const LABEL_PAIR_EXTENSION = 'kait-connector/2/pair/extension';
const LABEL_AUTH_SERVER = 'kait-connector/2/auth/server';
const LABEL_AUTH_EXTENSION = 'kait-connector/2/auth/extension';
const LABEL_CONNECTION = 'kait-connector/2/conn';
const LABEL_FRAME = 'kait-connector/2/frame';
const LABEL_RELAY_TOKEN = 'kait-connector/2/relay-token';

const B64U = /^[A-Za-z0-9_-]*$/;
const MAC_FORMAT = /^[A-Za-z0-9_-]{43}$/;
const encoder = new TextEncoder();
const subtle = () => globalThis.crypto.subtle;
const HMAC_PARAMS = Object.freeze({ name: 'HMAC', hash: 'SHA-256' });

export class ConnectorCryptoError extends Error {}
export class EnvelopeError extends ConnectorCryptoError {}

export function b64u(bytes) {
  const view = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let binary = '';
  for (let index = 0; index < view.length; index += 1) {
    binary += String.fromCharCode(view[index]);
  }
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

export function unb64u(text, length) {
  if (typeof text !== 'string' || !B64U.test(text) || text.length % 4 === 1) {
    throw new ConnectorCryptoError('value is not unpadded base64url');
  }
  const padded = text.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (text.length % 4)) % 4);
  let binary;
  try {
    binary = atob(padded);
  } catch {
    throw new ConnectorCryptoError('value is not unpadded base64url');
  }
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  if (b64u(bytes) !== text) {
    throw new ConnectorCryptoError('value is not canonical base64url');
  }
  if (length !== undefined && bytes.length !== length) {
    throw new ConnectorCryptoError(`value must decode to ${length} bytes`);
  }
  return bytes;
}

export function randomB64u(nbytes) {
  const bytes = new Uint8Array(nbytes);
  globalThis.crypto.getRandomValues(bytes);
  return b64u(bytes);
}

export const newNonce = () => randomB64u(32);

// ----------------------------------------------------------------------- messages
export const messages = Object.freeze({
  pairServer: (trustId, installId, clientNonce, serverNonce) =>
    [LABEL_PAIR_SERVER, trustId, installId, clientNonce, serverNonce].join('\n'),
  pairExtension: (trustId, installId, serverNonce, clientNonce) =>
    [LABEL_PAIR_EXTENSION, trustId, installId, serverNonce, clientNonce].join('\n'),
  authServer: (trustId, installId, generation, clientNonce, serverNonce) =>
    [LABEL_AUTH_SERVER, trustId, installId, String(generation), clientNonce, serverNonce].join('\n'),
  authExtension: (trustId, installId, generation, serverNonce, clientNonce) =>
    [LABEL_AUTH_EXTENSION, trustId, installId, String(generation), serverNonce, clientNonce].join('\n'),
  connection: (trustId, generation, clientNonce, serverNonce) =>
    [LABEL_CONNECTION, trustId, String(generation), clientNonce, serverNonce].join('\n'),
  frame: (sequence, inner) => `${LABEL_FRAME}\n${sequence}\n${inner}`,
  relayToken: (sessionKey) => `${LABEL_RELAY_TOKEN}\n${sessionKey}`,
});

// ------------------------------------------------------------------------- pairing
/** A fresh ECDH P-256 key pair; the private half cannot be exported. */
export async function generateEcdhKeyPair() {
  const pair = await subtle().generateKey({ name: 'ECDH', namedCurve: 'P-256' }, false, ['deriveBits']);
  const raw = await subtle().exportKey('raw', pair.publicKey);
  return { privateKey: pair.privateKey, publicB64u: b64u(raw) };
}

/** Test vectors only: a fixed private key from its JWK. */
export async function importEcdhPrivateJwk(jwk) {
  const privateKey = await subtle().importKey('jwk', { ...jwk, ext: false, key_ops: ['deriveBits'] }, { name: 'ECDH', namedCurve: 'P-256' }, false, ['deriveBits']);
  return { privateKey };
}

/**
 * K for a new pairing. `extractable` exists for the shared test vectors only; the extension
 * always derives a non-extractable key.
 */
export async function deriveTrustKey({ privateKey, peerPublic, ticket, trustId, installId, extensionId, pairingCode, extractable = false }) {
  const peerBytes = unb64u(peerPublic, 65);
  if (peerBytes[0] !== 0x04) {
    throw new ConnectorCryptoError('the hub key must be an uncompressed P-256 point');
  }
  let peer;
  try {
    peer = await subtle().importKey('raw', peerBytes, { name: 'ECDH', namedCurve: 'P-256' }, false, []);
  } catch {
    throw new ConnectorCryptoError('the hub key is not a valid P-256 point');
  }
  const shared = await subtle().deriveBits({ name: 'ECDH', public: peer }, privateKey, 256);
  const ikm = await subtle().importKey('raw', shared, 'HKDF', false, ['deriveKey']);
  const salt = await subtle().digest('SHA-256', encoder.encode(ticket));
  const info = encoder.encode([LABEL_TRUST_KEY, trustId, installId, extensionId, pairingCode].join('\n'));
  return subtle().deriveKey(
    { name: 'HKDF', hash: 'SHA-256', salt, info },
    ikm,
    { ...HMAC_PARAMS, length: 256 },
    extractable,
    ['sign', 'verify'],
  );
}

// ----------------------------------------------------------------------------- MACs
async function sign(key, message) {
  return new Uint8Array(await subtle().sign('HMAC', key, encoder.encode(message)));
}

export async function macB64u(key, message) {
  return b64u(await sign(key, message));
}

/** Constant-time verification (WebCrypto verify); malformed input is simply a mismatch. */
export async function verifyMac(key, message, mac) {
  if (typeof mac !== 'string' || !MAC_FORMAT.test(mac)) {
    return false;
  }
  try {
    return await subtle().verify('HMAC', key, unb64u(mac, 32), encoder.encode(message));
  } catch {
    return false;
  }
}

export function importHmacKey(bytes, { extractable = false } = {}) {
  return subtle().importKey('raw', bytes, HMAC_PARAMS, extractable, ['sign', 'verify']);
}

/**
 * Per-connection keys: base = HMAC(K, conn message), h2e = HMAC(base, "h2e"), e2h = HMAC(base, "e2h").
 * Memory only. `exposeBytes` is for the shared test vectors.
 */
export async function deriveChannel(trustKey, { trustId, generation = KEY_GENERATION, clientNonce, serverNonce, exposeBytes = false }) {
  const baseBytes = await sign(trustKey, messages.connection(trustId, generation, clientNonce, serverNonce));
  const base = await importHmacKey(baseBytes);
  const h2eBytes = await sign(base, 'h2e');
  const e2hBytes = await sign(base, 'e2h');
  const channel = { base, h2e: await importHmacKey(h2eBytes), e2h: await importHmacKey(e2hBytes) };
  if (exposeBytes) {
    channel.bytes = { base: b64u(baseBytes), h2e: b64u(h2eBytes), e2h: b64u(e2hBytes) };
  }
  baseBytes.fill(0);
  h2eBytes.fill(0);
  e2hBytes.fill(0);
  return channel;
}

/** The relay token of one session: derived here and in KAIT, never sent. */
export function deriveRelayToken(baseKey, sessionKey) {
  return macB64u(baseKey, messages.relayToken(sessionKey));
}

// ------------------------------------------------------------------------ envelopes
/**
 * Ordered sealing and opening of control frames on one connection. Sequence numbers are
 * assigned in call order and frames are handed to `send` in that order; frames are opened
 * strictly one after another. After one bad frame the cipher refuses everything.
 */
export class ChannelCipher {
  constructor({ sendKey, receiveKey }) {
    this.sendKey = sendKey;
    this.receiveKey = receiveKey;
    this.sendSequence = 0;
    this.receiveSequence = 0;
    this.broken = false;
    this._sendChain = Promise.resolve();
    this._receiveChain = Promise.resolve();
  }

  async seal(inner) {
    this.sendSequence += 1;
    const sequence = this.sendSequence;
    const text = JSON.stringify(inner);
    const mac = await macB64u(this.sendKey, messages.frame(sequence, text));
    return JSON.stringify({ f: text, s: sequence, m: mac });
  }

  /** Seal `inner` and pass it to `send` after every earlier frame. */
  sealAndSend(inner, send) {
    const sequence = this.sendSequence + 1;
    this.sendSequence = sequence;
    const text = JSON.stringify(inner);
    const sealed = macB64u(this.sendKey, messages.frame(sequence, text)).then((mac) => JSON.stringify({ f: text, s: sequence, m: mac }));
    const step = this._sendChain.then(() => sealed).then((envelope) => send(envelope));
    this._sendChain = step.catch(() => {
      // A failed send surfaces to its caller; later frames still go out in order.
    });
    return step;
  }

  /** Settles after every frame received so far was verified and handled. */
  drain() {
    return this._receiveChain;
  }

  /** Verify and parse one received envelope (in arrival order). */
  open(raw) {
    const step = this._receiveChain.then(() => this._openOne(raw));
    this._receiveChain = step.catch(() => {
      this.broken = true;
    });
    return step;
  }

  async _openOne(raw) {
    if (this.broken) {
      throw new EnvelopeError('the channel already failed an integrity check');
    }
    let envelope;
    try {
      envelope = JSON.parse(raw);
    } catch {
      throw new EnvelopeError('control frame is not JSON');
    }
    const keys = envelope && typeof envelope === 'object' && !Array.isArray(envelope) ? Object.keys(envelope).sort().join(',') : '';
    if (keys !== 'f,m,s') {
      throw new EnvelopeError('control frame is not an envelope');
    }
    const expected = this.receiveSequence + 1;
    if (envelope.s !== expected || !Number.isInteger(envelope.s)) {
      throw new EnvelopeError('control frame sequence is out of order');
    }
    if (typeof envelope.f !== 'string' || !(await verifyMac(this.receiveKey, messages.frame(envelope.s, envelope.f), envelope.m))) {
      throw new EnvelopeError('control frame MAC does not verify');
    }
    this.receiveSequence = expected;
    let inner;
    try {
      inner = JSON.parse(envelope.f);
    } catch {
      throw new EnvelopeError('control frame payload is not JSON');
    }
    if (!inner || typeof inner !== 'object' || Array.isArray(inner) || typeof inner.type !== 'string') {
      throw new EnvelopeError('control frame payload must be an object with a type');
    }
    return inner;
  }
}

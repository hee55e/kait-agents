/**
 * Seal one secret for one destination, in the browser, before it leaves this tab.
 *
 * The shape is the same envelope the login card already uses (RSA-OAEP wraps a fresh AES-GCM key,
 * AES-GCM seals the value), because that construction is already reviewed and the server side of it
 * is the only code that can open it. What differs is the additional authenticated data: it binds the
 * ciphertext to this offer id and this exact destination, so a sealed value cannot be replayed
 * against a different env key.
 *
 * The plaintext never reaches React state, the transcript, or a log line. It exists only inside this
 * function's local buffers, which are zeroed before returning.
 */
export interface SecretEnvelope {
  wrapped_key: string
  iv: string
  ciphertext: string
}

const base64 = (value: ArrayBuffer | Uint8Array) =>
  btoa(String.fromCharCode(...(value instanceof Uint8Array ? value : new Uint8Array(value))))

export const MAX_SECRET_VALUE_CHARS = 8192

export async function sealSecret(
  publicKeySpki: string,
  keyId: string,
  destination: { kind: string; key: string },
  value: string,
): Promise<SecretEnvelope> {
  if (
    !globalThis.crypto?.subtle ||
    typeof value !== 'string' ||
    value.length === 0 ||
    value.length > MAX_SECRET_VALUE_CHARS ||
    publicKeySpki.length > 4096 ||
    keyId.length > 64
  ) {
    throw new Error('Secure submission unavailable')
  }
  const subtle = globalThis.crypto.subtle
  const recipient = await subtle.importKey(
    'spki',
    Uint8Array.from(atob(publicKeySpki), (c) => c.charCodeAt(0)),
    { name: 'RSA-OAEP', hash: 'SHA-256' },
    false,
    ['encrypt'],
  )
  if ((recipient.algorithm as RsaHashedKeyAlgorithm).modulusLength < 2048) {
    throw new Error('Secure submission unavailable')
  }
  const iv = crypto.getRandomValues(new Uint8Array(12))
  const rawKey = crypto.getRandomValues(new Uint8Array(32))
  const encoder = new TextEncoder()
  const plaintext = encoder.encode(JSON.stringify({ value }))
  try {
    const key = await subtle.importKey('raw', rawKey, 'AES-GCM', false, ['encrypt'])
    const additionalData = encoder.encode(
      JSON.stringify(['kait-secret-v1', keyId, destination.kind, destination.key]),
    )
    const wrapped = await subtle.encrypt({ name: 'RSA-OAEP' }, recipient, rawKey)
    const encrypted = await subtle.encrypt({ name: 'AES-GCM', iv, additionalData }, key, plaintext)
    return { wrapped_key: base64(wrapped), iv: base64(iv), ciphertext: base64(encrypted) }
  } finally {
    rawKey.fill(0)
    plaintext.fill(0)
  }
}

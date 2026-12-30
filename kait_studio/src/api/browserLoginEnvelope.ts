export interface BrowserLoginEnvelope {
  wrapped_key: string
  iv: string
  ciphertext: string
}

const base64 = (value: ArrayBuffer | Uint8Array) =>
  btoa(String.fromCharCode(...(value instanceof Uint8Array ? value : new Uint8Array(value))))

export async function sealBrowserLogin(
  publicKeySpki: string, challengeId: string, origin: string, identifier: string, password: string,
): Promise<BrowserLoginEnvelope> {
  if (!globalThis.crypto?.subtle || publicKeySpki.length > 4096 || identifier.length > 512 || password.length > 1024) throw new Error('Secure submission unavailable')
  const subtle = globalThis.crypto.subtle
  const recipient = await subtle.importKey('spki', Uint8Array.from(atob(publicKeySpki), c => c.charCodeAt(0)),
    { name: 'RSA-OAEP', hash: 'SHA-256' }, false, ['encrypt'])
  if ((recipient.algorithm as RsaHashedKeyAlgorithm).modulusLength < 2048) throw new Error('Secure submission unavailable')
  const iv = crypto.getRandomValues(new Uint8Array(12))
  const rawKey = crypto.getRandomValues(new Uint8Array(32))
  const encoder = new TextEncoder()
  const plaintext = encoder.encode(JSON.stringify({ identifier, password }))
  try {
    const key = await subtle.importKey('raw', rawKey, 'AES-GCM', false, ['encrypt'])
    const additionalData = encoder.encode(JSON.stringify(['kait-browser-login-v1', challengeId, origin]))
    const wrapped = await subtle.encrypt({ name: 'RSA-OAEP' }, recipient, rawKey)
    const encrypted = await subtle.encrypt({ name: 'AES-GCM', iv, additionalData }, key, plaintext)
    return { wrapped_key: base64(wrapped), iv: base64(iv), ciphertext: base64(encrypted) }
  } finally { rawKey.fill(0); plaintext.fill(0) }
}

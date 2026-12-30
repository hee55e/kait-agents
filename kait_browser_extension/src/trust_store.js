// Where this browser profile keeps its pairings with KAIT, and the owner's own settings.
//
// A pairing ("trust") is two things:
//   * the key K - a non-extractable HMAC CryptoKey in IndexedDB `kait-connector`/`keys`,
//     under the trust id. Page scripts can never read it out; it is NOT protected from code
//     running as the same OS user, which can read the profile's files (see store/privacy-policy);
//   * its description in extension storage `kaitTrusts[trust_id]` = {trust_id, install_id,
//     client_name, account_hint, family, created_at, last_auth_at, status, stale}.
// status "active" | "pending_revoke" (the owner disconnected here; KAIT is told at its next
// authenticated connection, and until then every session offer is refused).
//
// Also here: `kaitControl` {paused, paused_at, reason} (the owner's Stop) and `kaitPolicy`
// {allowCloseSharedTabs}. Settings sync is never used: a pairing belongs to this profile.
// The storage area is injected (background.js passes chrome.storage.local).

export const TRUSTS_KEY = 'kaitTrusts';
export const CONTROL_KEY = 'kaitControl';
export const POLICY_KEY = 'kaitPolicy';
export const WINDOW_BOUNDS_KEY = 'kaitWindowBounds';
// v1 (connect-per-session) kept its two options here; v2 keeps only allowCloseSharedTabs.
export const LEGACY_PREFS_KEY = 'kaitConnectorPrefs';

export const TRUST_STATUS = Object.freeze({ ACTIVE: 'active', PENDING_REVOKE: 'pending_revoke' });

const KEY_DB_NAME = 'kait-connector';
const KEY_STORE_NAME = 'keys';

/** Keys in memory (tests, and a profile where IndexedDB is unavailable). */
export class MemoryKeyStore {
  constructor() {
    this.map = new Map();
  }

  async put(trustId, key) {
    this.map.set(trustId, key);
  }

  async get(trustId) {
    return this.map.get(trustId) ?? null;
  }

  async delete(trustId) {
    this.map.delete(trustId);
  }
}

function requestPromise(request) {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

/** Non-extractable CryptoKeys in IndexedDB (structured clone keeps them non-extractable). */
export class IndexedDbKeyStore {
  constructor(factory = globalThis.indexedDB) {
    this.factory = factory;
    this._db = null;
  }

  async _open() {
    if (this._db) return this._db;
    const request = this.factory.open(KEY_DB_NAME, 1);
    request.onupgradeneeded = () => {
      if (!request.result.objectStoreNames.contains(KEY_STORE_NAME)) {
        request.result.createObjectStore(KEY_STORE_NAME);
      }
    };
    this._db = await requestPromise(request);
    return this._db;
  }

  async _run(mode, action) {
    const db = await this._open();
    const transaction = db.transaction(KEY_STORE_NAME, mode);
    const result = await requestPromise(action(transaction.objectStore(KEY_STORE_NAME)));
    await new Promise((resolve, reject) => {
      transaction.oncomplete = () => resolve();
      transaction.onerror = () => reject(transaction.error);
      transaction.onabort = () => reject(transaction.error);
    });
    return result;
  }

  put(trustId, key) {
    return this._run('readwrite', (store) => store.put(key, trustId));
  }

  async get(trustId) {
    return (await this._run('readonly', (store) => store.get(trustId))) ?? null;
  }

  delete(trustId) {
    return this._run('readwrite', (store) => store.delete(trustId));
  }
}

/** IndexedDB where the browser offers it (always, in an extension service worker). */
export function defaultKeyStore() {
  return globalThis.indexedDB ? new IndexedDbKeyStore(globalThis.indexedDB) : new MemoryKeyStore();
}

/** The trust list: meta in extension storage, keys in the key store, changes serialized. */
export class TrustStore {
  constructor({ storage, keyStore }) {
    this.storage = storage;
    this.keyStore = keyStore;
    this._chain = Promise.resolve();
  }

  _serial(task) {
    const step = this._chain.then(task);
    this._chain = step.catch(() => {
      // The failure surfaces to this caller; later changes still run.
    });
    return step;
  }

  async _all() {
    const stored = await this.storage.get(TRUSTS_KEY);
    const trusts = stored && stored[TRUSTS_KEY];
    return trusts && typeof trusts === 'object' && !Array.isArray(trusts) ? { ...trusts } : {};
  }

  async list() {
    return Object.values(await this._all());
  }

  async get(trustId) {
    return (await this._all())[trustId] ?? null;
  }

  key(trustId) {
    return this.keyStore.get(trustId);
  }

  /** Store a new pairing: the key first, so a description never points at a missing key. */
  add(meta, key) {
    return this._serial(async () => {
      await this.keyStore.put(meta.trust_id, key);
      const all = await this._all();
      all[meta.trust_id] = { stale: false, status: TRUST_STATUS.ACTIVE, ...meta };
      await this.storage.set({ [TRUSTS_KEY]: all });
    });
  }

  update(trustId, patch) {
    return this._serial(async () => {
      const all = await this._all();
      if (!all[trustId]) return null;
      all[trustId] = { ...all[trustId], ...patch, trust_id: trustId };
      await this.storage.set({ [TRUSTS_KEY]: all });
      return all[trustId];
    });
  }

  /** Forget a pairing here: the description first (so nothing offers it), then the key. */
  remove(trustId) {
    return this._serial(async () => {
      const all = await this._all();
      delete all[trustId];
      await this.storage.set({ [TRUSTS_KEY]: all });
      await this.keyStore.delete(trustId);
    });
  }
}

export async function loadControl(storage) {
  const stored = (await storage.get(CONTROL_KEY))[CONTROL_KEY] || {};
  return {
    paused: stored.paused === true,
    paused_at: typeof stored.paused_at === 'number' ? stored.paused_at : null,
    reason: typeof stored.reason === 'string' ? stored.reason : null,
  };
}

export function saveControl(storage, control) {
  return storage.set({
    [CONTROL_KEY]: { paused: Boolean(control.paused), paused_at: control.paused_at ?? null, reason: control.reason ?? null },
  });
}

export async function loadPolicy(storage) {
  const stored = (await storage.get(POLICY_KEY))[POLICY_KEY] || {};
  return { allowCloseSharedTabs: stored.allowCloseSharedTabs === true };
}

export function savePolicy(storage, policy) {
  return storage.set({ [POLICY_KEY]: { allowCloseSharedTabs: Boolean(policy.allowCloseSharedTabs) } });
}

/**
 * v1 kept {allowNewTabs, allowCloseSharedTabs}. allowNewTabs is gone (KAIT always opens its tabs
 * inside its own group); allowCloseSharedTabs moves to kaitPolicy; the old entry is removed.
 */
export async function migrateLegacyPrefs(storage) {
  const legacy = (await storage.get(LEGACY_PREFS_KEY))[LEGACY_PREFS_KEY];
  if (!legacy) return false;
  const existing = (await storage.get(POLICY_KEY))[POLICY_KEY];
  if (!existing) {
    await savePolicy(storage, { allowCloseSharedTabs: legacy.allowCloseSharedTabs === true });
  }
  await storage.remove(LEGACY_PREFS_KEY);
  return true;
}

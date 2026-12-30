const vm = require("vm");
const { webcrypto } = require("crypto");
const fakeIndexedDb = require("fake-indexeddb");
const xhrModule = require("xhr2");

const TWP_VENDOR_FILES = Object.freeze([
  "languages.js",
  "config.js",
  "translationCache.js",
  "translationService.js",
]);

type TWPTranslationBackendOptions = {
  fs: any;
  path: any;
  logger?: any;
  targetLanguage?: string;
  vendorRootDir?: string;
  vmModule?: any;
  cryptoModule?: any;
  indexedDbModule?: any;
  xhrModule?: any;
};

function normalizeText(value: any) {
  return String(value ?? "").trim();
}

function normalizeLanguageCode(value: any, fallback = "en") {
  const normalized = normalizeText(value).toLowerCase().replace(/_/g, "-");
  if (!normalized) return fallback;
  const [primary] = normalized.split("-");
  return primary || fallback;
}

function resolveVendorRootDir(pathImpl: any, vendorRootDir: any) {
  if (vendorRootDir) {
    return vendorRootDir;
  }
  return pathImpl.join(__dirname, "..", "..", "assets", "vendor", "twp");
}

function buildTargetLanguages(targetLanguage = "ko") {
  const fallbackOrder = [targetLanguage, "en", "ja", "ko"];
  return Array.from(
    new Set(
      fallbackOrder
        .map((value) => normalizeLanguageCode(value, ""))
        .filter(Boolean)
    )
  ).slice(0, 3);
}

function buildInitialStorageState(targetLanguage = "ko") {
  const normalizedTargetLanguage = normalizeLanguageCode(targetLanguage, "ko");
  return {
    pageTranslatorService: "google",
    textTranslatorService: "google",
    enabledServices: ["google"],
    targetLanguage: normalizedTargetLanguage,
    targetLanguageTextTranslation: normalizedTargetLanguage,
    targetLanguages: buildTargetLanguages(normalizedTargetLanguage),
    translateTag_pre: "yes",
    translateDynamicallyCreatedContent: "yes",
    popupPanelSection: 1,
    useOldPopup: "yes",
    useAlternativeService: "no",
    enableDiskCache: "no",
    customDictionary: {},
    alwaysTranslateSites: [],
    neverTranslateSites: [],
    alwaysTranslateLangs: [],
    neverTranslateLangs: [],
    customServices: [],
  };
}

function resolveStorageSnapshot(storageData: any, keys: any) {
  if (keys == null) {
    return { ...storageData };
  }
  if (typeof keys === "string") {
    return { [keys]: storageData[keys] };
  }
  if (Array.isArray(keys)) {
    const result: Record<string, any> = {};
    for (const key of keys) {
      result[key] = storageData[key];
    }
    return result;
  }
  if (typeof keys === "object") {
    const result: Record<string, any> = {};
    for (const [key, fallback] of Object.entries(keys)) {
      result[key] = Object.prototype.hasOwnProperty.call(storageData, key)
        ? storageData[key]
        : fallback;
    }
    return result;
  }
  return {};
}

function createStorageFacade(initialState: any) {
  const storageData = Object.assign(Object.create(null), initialState || {});
  const listeners = new Set<any>();

  function notify(changes: any) {
    if (!changes || Object.keys(changes).length === 0) {
      return;
    }
    for (const listener of Array.from(listeners)) {
      try {
        listener(changes, "local");
      } catch (error) {
        console.warn("[KAIT Desktop] TWP storage listener failed.", error);
      }
    }
  }

  return {
    storageData,
    storageApi: {
      local: {
        get(keys: any, callback: any) {
          callback(resolveStorageSnapshot(storageData, keys));
        },
        set(patch = {}, callback: any) {
          const nextPatch =
            patch && typeof patch === "object" && !Array.isArray(patch) ? patch : {};
          const changes: Record<string, any> = {};
          for (const [key, value] of Object.entries(nextPatch)) {
            const oldValue = storageData[key];
            storageData[key] = value;
            changes[key] = { oldValue, newValue: value };
          }
          notify(changes);
          if (typeof callback === "function") {
            callback();
          }
        },
      },
      onChanged: {
        addListener(listener: any) {
          listeners.add(listener);
        },
        removeListener(listener: any) {
          listeners.delete(listener);
        },
      },
    },
    dispose() {
      listeners.clear();
    },
  };
}

function createRuntimeMessageBus(logger = console) {
  const listeners = new Set<any>();
  let dispatchImpl: ((request: any, sender: any) => Promise<unknown>) | null = null;

  function logWarn(message: any, error?: any) {
    if (!logger || typeof logger.warn !== "function") return;
    if (error) {
      logger.warn(message, error);
      return;
    }
    logger.warn(message);
  }

  const runtimeApi = {
      id: "kait-page-translation",
      lastError: null,
      getManifest: () => ({
        version: "9.9.0.2",
        commands: {},
      }),
      getURL: (value = "") => String(value || ""),
      reload: () => {},
      sendMessage(request: any, callback: any) {
        void dispatchImpl!(request, { tab: { incognito: false } })
          .then((response) => {
            if (typeof callback === "function") {
              callback(response);
            }
          })
          .catch((error) => {
            logWarn("[KAIT Desktop] TWP runtime message dispatch failed.", error);
            if (typeof callback === "function") {
              callback(undefined);
            }
          });
      },
      onMessage: {
        addListener(listener: any) {
          listeners.add(listener);
        },
        removeListener(listener: any) {
          listeners.delete(listener);
        },
      },
  };

  dispatchImpl = (request, sender) =>
    new Promise((resolve) => {
      let handled = false;
      let settled = false;
      const sendResponse = (payload: any) => {
        if (settled) return;
        settled = true;
        resolve(payload);
      };

      for (const listener of Array.from(listeners)) {
        try {
          const result = listener(request, sender, sendResponse);
          if (result === true || settled) {
            handled = true;
          }
        } catch (error) {
          logWarn("[KAIT Desktop] TWP runtime listener failed.", error);
        }
      }

      if (!handled && !settled) {
        resolve(undefined);
      }
    });

  return {
    runtimeApi: {
      ...runtimeApi,
      __dispatch: dispatchImpl,
    },
    dispose() {
      listeners.clear();
    },
  };
}

function createChromeFacade(targetLanguage = "ko", logger = console) {
  const normalizedTargetLanguage = normalizeLanguageCode(targetLanguage, "ko");
  const storage = createStorageFacade(buildInitialStorageState(normalizedTargetLanguage));
  const runtime = createRuntimeMessageBus(logger);

  const chrome = {
    runtime: runtime.runtimeApi,
    storage: storage.storageApi,
    i18n: {
      getAcceptLanguages(callback: any) {
        callback(buildTargetLanguages(normalizedTargetLanguage));
      },
      getUILanguage() {
        return normalizedTargetLanguage;
      },
      getMessage(name: any) {
        return String(name || "");
      },
    },
    extension: {
      inIncognitoContext: false,
    },
    tabs: {
      get(_tabId: any, callback: any) {
        callback(null);
      },
      sendMessage(_tabId: any, _message: any, options: any, callback: any) {
        const normalizedCallback =
          typeof options === "function" ? options : callback;
        if (typeof normalizedCallback === "function") {
          normalizedCallback(undefined);
        }
      },
    },
  };

  return {
    chrome,
    dispatch: runtime.runtimeApi.__dispatch!.bind(runtime.runtimeApi),
    dispose() {
      runtime.dispose();
      storage.dispose();
    },
  };
}

function createVmConsole(logger = console) {
  return {
    debug: () => {},
    info: () => {},
    log: () => {},
    warn: (...args: any[]) => {
      if (logger && typeof logger.warn === "function") {
        logger.warn(...args);
      }
    },
    error: (...args: any[]) => {
      if (logger && typeof logger.error === "function") {
        logger.error(...args);
        return;
      }
      if (logger && typeof logger.warn === "function") {
        logger.warn(...args);
      }
    },
  };
}

function createVmContext({
  chrome,
  targetLanguage = "ko",
  indexedDbModule = fakeIndexedDb,
  xhrImpl = xhrModule,
  cryptoModule = webcrypto,
  logger = console,
}: { chrome: any; targetLanguage?: string; indexedDbModule?: any; xhrImpl?: any; cryptoModule?: any; logger?: any }) {
  const normalizedTargetLanguage = normalizeLanguageCode(targetLanguage, "ko");
  const xhrCtor = xhrImpl?.XMLHttpRequest || xhrImpl;
  const indexedDBFactory =
    indexedDbModule?.indexedDB ||
    indexedDbModule?.default ||
    indexedDbModule;

  const context: any = {
    Array,
    Boolean,
    Date,
    Error,
    JSON,
    Map,
    Math,
    Number,
    Object,
    Promise,
    RegExp,
    Set,
    String,
    TextDecoder,
    TextEncoder,
    TypeError,
    URL,
    URLSearchParams,
    WeakMap,
    WeakSet,
    clearInterval,
    clearTimeout,
    console: createVmConsole(logger),
    crypto: cryptoModule || globalThis.crypto,
    decodeURIComponent,
    encodeURIComponent,
    indexedDB: indexedDBFactory,
    parseFloat,
    parseInt,
    setInterval,
    setTimeout,
    structuredClone,
    XMLHttpRequest: xhrCtor,
    chrome,
    browser: chrome,
    navigator: {
      language: normalizedTargetLanguage,
      languages: buildTargetLanguages(normalizedTargetLanguage),
    },
    location: {
      href: "https://kait.desktop.invalid/",
    },
  };

  context.global = context;
  context.globalThis = context;
  context.self = context;
  context.window = context;

  if (indexedDbModule) {
    for (const key of [
      "IDBCursor",
      "IDBCursorWithValue",
      "IDBDatabase",
      "IDBFactory",
      "IDBIndex",
      "IDBKeyRange",
      "IDBObjectStore",
      "IDBOpenDBRequest",
      "IDBRequest",
      "IDBTransaction",
      "IDBVersionChangeEvent",
    ]) {
      if (indexedDbModule[key]) {
        context[key] = indexedDbModule[key];
      }
    }
  }

  return context;
}

async function loadVendorSources(fsImpl: any, pathImpl: any, vendorRootDir: any) {
  const loaded: Array<{ fileName: string; filePath: string; source: string }> = [];
  for (const fileName of TWP_VENDOR_FILES) {
    const filePath = pathImpl.join(vendorRootDir, fileName);
    let source = await fsImpl.promises.readFile(filePath, "utf8");
    if (fileName === "translationCache.js") {
      source = source.replace("console.info(request.result);", "void request.result;");
    }
    loaded.push({ fileName, filePath, source });
  }
  return loaded;
}

function createTWPTranslationBackend({
  fs,
  path,
  logger = console,
  targetLanguage = "ko",
  vendorRootDir,
  vmModule = vm,
  cryptoModule = webcrypto,
  indexedDbModule = fakeIndexedDb,
  xhrModule: xhrImpl = xhrModule,
}: TWPTranslationBackendOptions = {} as TWPTranslationBackendOptions) {
  if (!fs || !fs.promises || !path) {
    throw new Error("createTWPTranslationBackend requires fs/path dependencies");
  }

  const resolvedVendorRootDir = resolveVendorRootDir(path, vendorRootDir);
  const chromeFacade = createChromeFacade(targetLanguage, logger);
  let context: any = null;
  let readyPromise: Promise<boolean> | null = null;

  async function ensureReady() {
    if (readyPromise) {
      return readyPromise;
    }

    readyPromise = (async () => {
      const vmContext = createVmContext({
        chrome: chromeFacade.chrome,
        targetLanguage,
        indexedDbModule,
        xhrImpl,
        cryptoModule,
        logger,
      });
      context = vmModule.createContext(vmContext);
      const loadedSources = await loadVendorSources(fs, path, resolvedVendorRootDir);
      for (const { filePath, source } of loadedSources) {
        vmModule.runInContext(source, context, { filename: filePath });
      }
      await vmModule.runInContext("twpConfig.onReady()", context, {
        filename: "twpConfig.onReady()",
      });
      return true;
    })().catch((error) => {
      readyPromise = null;
      context = null;
      throw error;
    });

    return readyPromise;
  }

  async function dispatch(request: any, sender = { tab: { incognito: false } }) {
    await ensureReady();
    return chromeFacade.dispatch(request, sender);
  }

  function dispose() {
    chromeFacade.dispose();
    context = null;
    readyPromise = null;
  }

  return {
    dispatch,
    dispose,
    ensureReady,
    getVendorRootDir() {
      return resolvedVendorRootDir;
    },
  };
}

module.exports = {
  TWP_VENDOR_FILES,
  buildInitialStorageState,
  createTWPTranslationBackend,
  resolveVendorRootDir,
};

import checkedLastErrorSource from '../../../../../../kait_desktop/assets/vendor/twp/checkedLastError.js?raw'
import configSource from '../../../../../../kait_desktop/assets/vendor/twp/config.js?raw'
import languagesSource from '../../../../../../kait_desktop/assets/vendor/twp/languages.js?raw'
import pageTranslatorSource from '../../../../../../kait_desktop/assets/vendor/twp/pageTranslator.js?raw'

type ExecuteFn = (viewportId?: string, script?: string) => Promise<{
  success: boolean
  result?: unknown
  error?: string
}>

type InjectedRuntimeState = {
  translated: boolean
  pageLanguageState: string
  targetLanguage: string
  detectedLanguage?: string
  sourceLanguage?: string
  currentPageLanguage?: string
}

const TWP_BOOTSTRAP_SOURCE = [
  checkedLastErrorSource,
  languagesSource,
  configSource,
  pageTranslatorSource,
  'globalThis.__KAIT_TWP_RUNTIME_BINDINGS__ = { twpConfig, twpLang, pageTranslator: typeof pageTranslator === "undefined" ? null : pageTranslator };',
].join('\n;\n')

function buildTargetLanguages(targetLanguage: string): string[] {
  const fallbacks = [targetLanguage, 'en', 'ja', 'ko']
  return Array.from(new Set(fallbacks.map((value) => String(value || '').trim().toLowerCase()).filter(Boolean))).slice(0, 3)
}

function buildBootstrapScript(action: 'state' | 'translate' | 'restore', targetLanguage = 'ko'): string {
  const normalizedTargetLanguage = String(targetLanguage || 'ko').trim().toLowerCase() || 'ko'
  const targetLanguages = buildTargetLanguages(normalizedTargetLanguage)

  return `(() => {
    const runtimeKey = '__KAIT_TWP_RUNTIME__';
    const bindingsKey = '__KAIT_TWP_RUNTIME_BINDINGS__';
    const stateKey = '__KAIT_TWP_PAGE_STATE__';
    const bridge = globalThis.__KAIT_TWP_HOST__;

    if (!globalThis[runtimeKey]) {
      const storageData = Object.create(null);
      const storageListeners = [];
      const runtimeMessageListeners = [];
      const pageState = {
        pageLanguageState: 'original',
      };

      const notifyStorageChanged = (changes) => {
        for (const listener of storageListeners.slice()) {
          try {
            listener(changes, 'local');
          } catch (error) {
            console.warn('[KAIT TWP] storage listener failed', error);
          }
        }
      };

      const getStorageSnapshot = (keys) => {
        if (keys == null) {
          return { ...storageData };
        }
        if (typeof keys === 'string') {
          return { [keys]: storageData[keys] };
        }
        if (Array.isArray(keys)) {
          const result = {};
          for (const key of keys) {
            result[key] = storageData[key];
          }
          return result;
        }
        if (typeof keys === 'object') {
          const result = {};
          for (const [key, fallback] of Object.entries(keys)) {
            result[key] = Object.prototype.hasOwnProperty.call(storageData, key) ? storageData[key] : fallback;
          }
          return result;
        }
        return {};
      };

      const setStorageEntries = (patch = {}) => {
        const changes = {};
        for (const [key, value] of Object.entries(patch)) {
          const oldValue = storageData[key];
          storageData[key] = value;
          changes[key] = { oldValue, newValue: value };
        }
        if (Object.keys(changes).length > 0) {
          notifyStorageChanged(changes);
        }
      };

      const normalizeLanguage = (value, fallback = '') => {
        const normalized = String(value || '').trim().toLowerCase().replace(/_/g, '-');
        if (!normalized) return fallback;
        return normalized.split('-')[0] || fallback;
      };

      const detectLanguage = () => {
        const metadataCandidates = [
          String(document.documentElement?.lang || '').trim(),
          String(document.querySelector('meta[http-equiv="content-language"]')?.content || '').trim(),
          String(document.querySelector('meta[property="og:locale"]')?.content || '').trim(),
        ];
        for (const candidate of metadataCandidates) {
          const normalized = normalizeLanguage(candidate, '');
          if (normalized) return normalized;
        }
        const sample = String(document.body?.innerText || '').slice(0, 4000);
        if (/[\\uac00-\\ud7af]/.test(sample)) return 'ko';
        if (/[\\u3040-\\u30ff]/.test(sample)) return 'ja';
        if (/[\\u4e00-\\u9fff]/.test(sample)) return 'zh';
        if (/[а-яё]/i.test(sample)) return 'ru';
        if (/[a-z]/i.test(sample)) return 'en';
        return normalizeLanguage(navigator.language, 'und');
      };

      const dispatchRuntimeMessage = (request, callback) => {
        let handled = false;
        for (const listener of runtimeMessageListeners.slice()) {
          try {
            const result = listener(
              request,
              {
                tab: {
                  id: 1,
                  url: String(location.href || ''),
                  incognito: false,
                },
              },
              (response) => {
                handled = true;
                if (typeof callback === 'function') callback(response);
              }
            );
            if (result === true) {
              handled = true;
            }
          } catch (error) {
            console.warn('[KAIT TWP] runtime listener failed', error);
          }
        }
        if (!handled && typeof callback === 'function') {
          callback(undefined);
        }
      };

      const chrome = {
        runtime: {
          id: 'kait-page-translation',
          lastError: null,
          getManifest: () => ({ version: '9.9.0.2' }),
          getURL: (value = '') => String(value || ''),
          reload: () => {},
          sendMessage: (request, callback) => {
            const action = String(request?.action || '');
            if (action === 'translateHTML' || action === 'translateText' || action === 'translateSingleText' || action === 'removeTranslationsWithError') {
              if (!bridge || typeof bridge.invoke !== 'function') {
                if (typeof callback === 'function') callback();
                return;
              }
              Promise.resolve(bridge.invoke(request))
                .then((response) => {
                  if (typeof callback === 'function') callback(response);
                })
                .catch((error) => {
                  console.warn('[KAIT TWP] translation bridge failed', error);
                  if (typeof callback === 'function') callback();
                });
              return;
            }
            if (action === 'getTabHostName') {
              if (typeof callback === 'function') callback(String(location.hostname || ''));
              return;
            }
            if (action === 'detectTabLanguage') {
              if (typeof callback === 'function') callback(detectLanguage());
              return;
            }
            if (action === 'setPageLanguageState') {
              pageState.pageLanguageState = String(request?.pageLanguageState || 'original');
              if (typeof callback === 'function') callback(true);
              return;
            }
            dispatchRuntimeMessage(request, callback);
          },
          onMessage: {
            addListener: (listener) => {
              runtimeMessageListeners.push(listener);
            },
            removeListener: (listener) => {
              const index = runtimeMessageListeners.indexOf(listener);
              if (index >= 0) runtimeMessageListeners.splice(index, 1);
            },
          },
        },
        storage: {
          local: {
            get: (keys, callback) => {
              callback(getStorageSnapshot(keys));
            },
            set: (patch, callback) => {
              setStorageEntries(patch);
              if (typeof callback === 'function') callback();
            },
          },
          onChanged: {
            addListener: (listener) => {
              storageListeners.push(listener);
            },
            removeListener: (listener) => {
              const index = storageListeners.indexOf(listener);
              if (index >= 0) storageListeners.splice(index, 1);
            },
          },
        },
        i18n: {
          getAcceptLanguages: (callback) => callback([String(navigator.language || 'en'), 'en']),
          getUILanguage: () => String(navigator.language || 'en'),
          getMessage: (name) => String(name || ''),
        },
        extension: {
          inIncognitoContext: false,
        },
      };

      globalThis.chrome = chrome;
      globalThis.browser = chrome;
      globalThis.showOriginal = {
        isEnabled: false,
        add() {},
        enable() {},
        disable() {},
        enabledObserverSubscribe() {},
      };
      globalThis.platformInfo = {
        isMobile: { any: false },
        isDesktop: { any: true },
      };
      globalThis[stateKey] = pageState;
      globalThis[runtimeKey] = {
        setConfig: (patch) => chrome.storage.local.set(patch),
        waitForReady: () => new Promise((resolve, reject) => {
          const startedAt = Date.now();
          const checkReady = () => {
            if (runtimeMessageListeners.length > 0 && globalThis[bindingsKey]?.twpConfig) {
              resolve(true);
              return;
            }
            if (Date.now() - startedAt > 4000) {
              reject(new Error('TWP page runtime did not initialize in time.'));
              return;
            }
            window.setTimeout(checkReady, 25);
          };
          checkReady();
        }),
        dispatch: (request) => new Promise((resolve) => {
          dispatchRuntimeMessage(request, resolve);
        }),
        requestRuntimeValue: (request, fallback = '') => new Promise((resolve) => {
          let settled = false;
          const finish = (value) => {
            if (settled) return;
            settled = true;
            window.clearTimeout(timeoutId);
            resolve(value == null || value === '' ? fallback : value);
          };
          const timeoutId = window.setTimeout(() => finish(fallback), 1200);
          try {
            dispatchRuntimeMessage(request, finish);
          } catch (error) {
            finish(fallback);
          }
        }),
        getState: () => {
          const fallbackDetectedLanguage = detectLanguage();
          const targetLanguage = normalizeLanguage(storageData.targetLanguage, '${normalizedTargetLanguage}');
          return Promise.all([
            globalThis[runtimeKey].requestRuntimeValue({ action: 'getOriginalTabLanguage' }, fallbackDetectedLanguage),
            globalThis[runtimeKey].requestRuntimeValue({ action: 'getCurrentSourceLanguage' }, fallbackDetectedLanguage),
            globalThis[runtimeKey].requestRuntimeValue({ action: 'getCurrentPageLanguage' }, ''),
            globalThis[runtimeKey].requestRuntimeValue({ action: 'getCurrentPageLanguageState' }, pageState.pageLanguageState),
          ]).then(([detectedLanguageValue, sourceLanguageValue, currentPageLanguageValue, pageLanguageStateValue]) => {
            const normalizedPageLanguageState = String(pageLanguageStateValue || pageState.pageLanguageState || 'original');
            pageState.pageLanguageState = normalizedPageLanguageState;
            const detectedLanguage = normalizeLanguage(detectedLanguageValue, fallbackDetectedLanguage);
            const sourceLanguage = normalizeLanguage(sourceLanguageValue, detectedLanguage || fallbackDetectedLanguage);
            const currentPageLanguage = normalizeLanguage(
              currentPageLanguageValue,
              normalizedPageLanguageState === 'translated' ? targetLanguage : (detectedLanguage || fallbackDetectedLanguage)
            );
            return {
              translated: normalizedPageLanguageState === 'translated',
              pageLanguageState: normalizedPageLanguageState,
              targetLanguage,
              detectedLanguage,
              sourceLanguage,
              currentPageLanguage,
            };
          });
        },
      };

      globalThis.eval(${JSON.stringify(TWP_BOOTSTRAP_SOURCE)});
    }

    const runtime = globalThis[runtimeKey];
    runtime.setConfig({
      targetLanguage: ${JSON.stringify(normalizedTargetLanguage)},
      targetLanguages: ${JSON.stringify(targetLanguages)},
      pageTranslatorService: 'google',
      enabledServices: ['google'],
      useAlternativeService: 'no',
      translateTag_pre: 'yes',
      translateDynamicallyCreatedContent: 'yes',
      popupPanelSection: 1,
      useOldPopup: 'yes',
      customDictionary: {},
      alwaysTranslateSites: [],
      neverTranslateSites: [],
      alwaysTranslateLangs: [],
      neverTranslateLangs: [],
    });

    return runtime.waitForReady().then(() => {
      if (${JSON.stringify(action)} === 'translate') {
        return runtime.dispatch({ action: 'translatePage', targetLanguage: ${JSON.stringify(normalizedTargetLanguage)} }).then(() => runtime.getState());
      }
      if (${JSON.stringify(action)} === 'restore') {
        return runtime.dispatch({ action: 'restorePage' }).then(() => runtime.getState());
      }
      return runtime.getState();
    });
  })();`
}

async function executeTranslationScript(execute: ExecuteFn, viewportId: string, script: string) {
  const result = await execute(viewportId, script)
  if (!result?.success) {
    throw new Error(result?.error || 'Webview translation script execution failed.')
  }
  return (result.result || null) as InjectedRuntimeState | null
}

export async function getInjectedPageTranslationState(
  execute: ExecuteFn,
  viewportId: string,
  targetLanguage = 'ko'
): Promise<InjectedRuntimeState | null> {
  if (!viewportId) return null
  return executeTranslationScript(execute, viewportId, buildBootstrapScript('state', targetLanguage))
}

export async function translatePageInWebview(
  execute: ExecuteFn,
  viewportId: string,
  targetLanguage: string
): Promise<InjectedRuntimeState | null> {
  if (!viewportId) return null
  return executeTranslationScript(execute, viewportId, buildBootstrapScript('translate', targetLanguage))
}

export async function restoreTranslatedPageInWebview(
  execute: ExecuteFn,
  viewportId: string,
  targetLanguage: string
): Promise<InjectedRuntimeState | null> {
  if (!viewportId) return null
  return executeTranslationScript(execute, viewportId, buildBootstrapScript('restore', targetLanguage))
}

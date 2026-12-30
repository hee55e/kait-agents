const { BROWSER_IPC_CHANNELS } = require("./ipcChannels");
const { DEFAULT_PROFILE_NAME, normalizeProfileName } = require("./profileService");

/**
 * Browser secure network (VPN-style) runtime.
 *
 * Edge Secure Network is a tunnel operated by Microsoft; we have no such tunnel.
 * What we *do* own is the browser's proxy control, and that is the whole surface
 * the owner asked for: on/off, always-on, and "only on this site".
 *
 * Verified on Electron 44.4.3 (probe12/probe13):
 *   - session.setProxy({ mode: "fixed_servers" }) routes webview guest traffic
 *     (guest body came back "VIA-PROXY" through a local recording proxy).
 *   - session.resolveProxy() reports the applied rule ("PROXY 127.0.0.1:PORT").
 *   - PAC site-splitting works: example.com -> PROXY, other.com -> DIRECT.
 *
 * The endpoint is the owner's tunnel (a local VPN client such as WARP, a
 * corporate proxy, or a commercial VPN's local agent). We never invent one:
 * with no endpoint configured the surface reports `needs-endpoint` and the
 * session stays DIRECT, so the UI can never show a "protected" state that is
 * not actually protecting anything.
 */

const SECURE_NETWORK_PREFERENCES_VERSION = 1;
const SECURE_NETWORK_PREFERENCES_FILE = "secure_network.json";

const MODE_ALWAYS = "always";
const MODE_SITE = "site";

const RUNTIME_OFF = "off";
const RUNTIME_ACTIVE = "active";
const RUNTIME_NEEDS_ENDPOINT = "needs-endpoint";

type SecureNetworkPreferences = {
  version: number;
  enabled: boolean;
  mode: string;
  endpoint: string;
  siteAllowlist: string[];
  updatedAt: string;
};

type SecureNetworkRuntimeServiceOptions = {
  browserProfileService: any;
  fs: any;
  path: any;
  logger?: any;
  now?: () => number;
};

function normalizeText(value: any) {
  return typeof value === "string" ? value.trim() : "";
}

function normalizeHostname(rawValue: any) {
  const text = normalizeText(rawValue).toLowerCase();
  if (!text) return "";
  try {
    const withScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(text) ? text : `https://${text}`;
    return new URL(withScheme).hostname.toLowerCase();
  } catch {
    return "";
  }
}

/**
 * Accepts "host:port", "http://host:port", "socks5://host:port".
 * Returns null for anything we cannot actually dial, so a typo can never be
 * saved as a working endpoint.
 */
function parseEndpoint(rawValue: any) {
  const text = normalizeText(rawValue);
  if (!text) return null;
  let scheme = "http";
  let rest = text;
  const schemeMatch = /^([a-z0-9]+):\/\/(.+)$/i.exec(text);
  if (schemeMatch && schemeMatch[1] && schemeMatch[2]) {
    scheme = schemeMatch[1].toLowerCase();
    rest = schemeMatch[2];
  }
  rest = rest.replace(/\/+$/, "");
  const hostPort = /^(\[[0-9a-fA-F:]+\]|[^\s:/]+):(\d{1,5})$/.exec(rest);
  if (!hostPort) return null;
  const port = Number(hostPort[2]);
  if (!Number.isInteger(port) || port < 1 || port > 65535) return null;
  const normalizedScheme = scheme === "socks5" || scheme === "socks4" ? scheme : "http";
  const host = hostPort[1];
  return {
    scheme: normalizedScheme,
    host,
    port,
    authority: `${host}:${port}`,
  };
}

function buildProxyRules(parsed: any) {
  if (parsed.scheme === "socks5" || parsed.scheme === "socks4") {
    return `socks=${parsed.scheme}://${parsed.authority}`;
  }
  return `http=${parsed.authority};https=${parsed.authority}`;
}

function buildPacScript(parsed: any, allowlist: string[]) {
  const directive =
    parsed.scheme === "socks5" || parsed.scheme === "socks4"
      ? `SOCKS5 ${parsed.authority}`
      : `PROXY ${parsed.authority}`;
  const hosts = allowlist
    .map((host) => `  if (host === ${JSON.stringify(host)} || dnsDomainIs(host, ${JSON.stringify(
      `.${host}`
    )})) return ${JSON.stringify(directive)};`)
    .join("\n");
  return [
    "function FindProxyForURL(url, host) {",
    "  host = host.toLowerCase();",
    hosts || "  // no sites allowed yet",
    "  return 'DIRECT';",
    "}",
  ].join("\n");
}

function toPacDataUrl(pacScript: string) {
  return `data:application/x-ns-proxy-autoconfig;base64,${Buffer.from(
    pacScript,
    "utf8"
  ).toString("base64")}`;
}

function createSecureNetworkRuntimeService({
  browserProfileService,
  fs,
  path,
  logger = console,
  now = Date.now,
}: SecureNetworkRuntimeServiceOptions = {} as SecureNetworkRuntimeServiceOptions) {
  if (
    !browserProfileService ||
    typeof browserProfileService.registerSessionBootstrapHandler !== "function"
  ) {
    throw new Error(
      "createSecureNetworkRuntimeService requires browserProfileService.registerSessionBootstrapHandler"
    );
  }
  if (!fs || !fs.promises || !path) {
    throw new Error("createSecureNetworkRuntimeService requires fs/path dependencies");
  }

  const preferencesCache = new Map<string, SecureNetworkPreferences>();
  const sessionsByProfile = new Map<string, any>();
  const appliedState = new Map<string, { appliedMode: string; reason: string }>();
  let removeBootstrapHandler: (() => void) | null = null;

  function logWarn(message: any, error?: any) {
    if (!logger || typeof logger.warn !== "function") return;
    if (error) {
      logger.warn(message, error);
      return;
    }
    logger.warn(message);
  }

  function normalizeProfile(profileName: any) {
    const requested = profileName || DEFAULT_PROFILE_NAME;
    if (browserProfileService && typeof browserProfileService.resolveProfileName === "function") {
      return browserProfileService.resolveProfileName(requested);
    }
    return normalizeProfileName(requested, DEFAULT_PROFILE_NAME);
  }

  function getPreferencesFilePath(profileName = DEFAULT_PROFILE_NAME) {
    return path.join(
      browserProfileService.getProfileDir(profileName),
      SECURE_NETWORK_PREFERENCES_FILE
    );
  }

  function createDefaultPreferences(): SecureNetworkPreferences {
    return {
      version: SECURE_NETWORK_PREFERENCES_VERSION,
      enabled: false,
      mode: MODE_ALWAYS,
      endpoint: "",
      siteAllowlist: [],
      updatedAt: new Date(now()).toISOString(),
    };
  }

  function normalizePreferences(rawPreferences: any): SecureNetworkPreferences {
    const source = rawPreferences && typeof rawPreferences === "object" ? rawPreferences : {};
    const allowlist = Array.isArray(source.siteAllowlist) ? source.siteAllowlist : [];
    const seen = new Set<string>();
    const siteAllowlist: string[] = [];
    for (const entry of allowlist) {
      const hostname = normalizeHostname(entry);
      if (!hostname || seen.has(hostname)) continue;
      seen.add(hostname);
      siteAllowlist.push(hostname);
    }
    return {
      version: SECURE_NETWORK_PREFERENCES_VERSION,
      enabled: source.enabled === true,
      mode: normalizeText(source.mode).toLowerCase() === MODE_SITE ? MODE_SITE : MODE_ALWAYS,
      endpoint: normalizeText(source.endpoint),
      siteAllowlist,
      updatedAt: normalizeText(source.updatedAt) || new Date(now()).toISOString(),
    };
  }

  async function writeJsonAtomic(filePath: any, payload: any) {
    const tempPath = `${filePath}.${process.pid}.${Date.now()}.tmp`;
    await fs.promises.writeFile(tempPath, payload, "utf8");
    try {
      await fs.promises.rename(tempPath, filePath);
    } catch {
      await fs.promises.copyFile(tempPath, filePath);
      await fs.promises.unlink(tempPath).catch(() => {});
    }
  }

  async function loadPreferences(profileName = DEFAULT_PROFILE_NAME) {
    const normalizedProfile = normalizeProfile(profileName);
    if (preferencesCache.has(normalizedProfile)) {
      return preferencesCache.get(normalizedProfile) as SecureNetworkPreferences;
    }
    const filePath = getPreferencesFilePath(normalizedProfile);
    await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
    try {
      const raw = await fs.promises.readFile(filePath, "utf8");
      const preferences = normalizePreferences(JSON.parse(raw));
      preferencesCache.set(normalizedProfile, preferences);
      return preferences;
    } catch (error) {
      if (!error || (error as NodeJS.ErrnoException).code !== "ENOENT") {
        logWarn(
          `[KAIT Desktop] Failed to load secure network preferences for ${normalizedProfile}.`,
          error
        );
      }
    }
    const fallback = createDefaultPreferences();
    await writeJsonAtomic(filePath, `${JSON.stringify(fallback, null, 2)}\n`);
    preferencesCache.set(normalizedProfile, fallback);
    return fallback;
  }

  async function persistPreferences(profileName: any, nextPreferences: any) {
    const normalizedProfile = normalizeProfile(profileName);
    const normalized = normalizePreferences(nextPreferences);
    normalized.updatedAt = new Date(now()).toISOString();
    const filePath = getPreferencesFilePath(normalizedProfile);
    await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
    await writeJsonAtomic(filePath, `${JSON.stringify(normalized, null, 2)}\n`);
    preferencesCache.set(normalizedProfile, normalized);
    return normalized;
  }

  /**
   * The single place that touches Chromium's proxy. Everything else only edits
   * preferences and asks this to re-apply, so the stored state and the live
   * session can never drift apart.
   */
  async function applyProxy(profileName: any, sessionHandle: any) {
    const normalizedProfile = normalizeProfile(profileName);
    const preferences = await loadPreferences(normalizedProfile);
    const parsed = parseEndpoint(preferences.endpoint);

    const finish = async (appliedMode: string, reason: string) => {
      appliedState.set(normalizedProfile, { appliedMode, reason });
      if (typeof sessionHandle.forceReloadProxyConfig === "function") {
        await sessionHandle.forceReloadProxyConfig().catch(() => {});
      }
      if (typeof sessionHandle.closeAllConnections === "function") {
        await sessionHandle.closeAllConnections().catch(() => {});
      }
      return { appliedMode, reason };
    };

    if (typeof sessionHandle.setProxy !== "function") {
      appliedState.set(normalizedProfile, { appliedMode: "unavailable", reason: "setProxy missing" });
      return { appliedMode: "unavailable", reason: "setProxy missing" };
    }

    if (!preferences.enabled) {
      await sessionHandle.setProxy({ mode: "direct" });
      return finish("direct", "disabled");
    }
    if (!parsed) {
      // Enabled but unusable: stay DIRECT and say so. Never claim protection.
      await sessionHandle.setProxy({ mode: "direct" });
      return finish("direct", "needs-endpoint");
    }
    if (preferences.mode === MODE_SITE) {
      const pacScript = buildPacScript(parsed, preferences.siteAllowlist);
      await sessionHandle.setProxy({
        mode: "pac_script",
        pacScript: toPacDataUrl(pacScript),
      });
      return finish("pac_script", "site-list");
    }
    await sessionHandle.setProxy({
      mode: "fixed_servers",
      proxyRules: buildProxyRules(parsed),
    });
    return finish("fixed_servers", "always-on");
  }

  async function applyToSession(profileName: any, sessionHandle: any) {
    if (!sessionHandle) return null;
    const normalizedProfile = normalizeProfile(profileName);
    sessionsByProfile.set(normalizedProfile, sessionHandle);
    return applyProxy(normalizedProfile, sessionHandle);
  }

  async function reapply(profileName = DEFAULT_PROFILE_NAME) {
    const normalizedProfile = normalizeProfile(profileName);
    const sessionHandle = sessionsByProfile.get(normalizedProfile);
    if (!sessionHandle) return { success: true, applied: false };
    const result = await applyProxy(normalizedProfile, sessionHandle);
    return { success: true, applied: true, ...result };
  }

  async function getSecureNetworkState(
    profileName = DEFAULT_PROFILE_NAME,
    currentUrl = ""
  ) {
    const normalizedProfile = normalizeProfile(profileName);
    const preferences = await loadPreferences(normalizedProfile);
    const parsed = parseEndpoint(preferences.endpoint);
    const currentHostname = normalizeHostname(currentUrl);
    const applied = appliedState.get(normalizedProfile) || { appliedMode: "unknown", reason: "" };

    let runtimeStatus = RUNTIME_OFF;
    if (preferences.enabled && !parsed) runtimeStatus = RUNTIME_NEEDS_ENDPOINT;
    else if (preferences.enabled) runtimeStatus = RUNTIME_ACTIVE;

    const activeForCurrentSite =
      runtimeStatus === RUNTIME_ACTIVE &&
      (preferences.mode === MODE_ALWAYS ||
        (currentHostname ? preferences.siteAllowlist.includes(currentHostname) : false));

    return {
      success: true,
      profileName: normalizedProfile,
      preferences,
      configured: Boolean(parsed),
      endpointHost: parsed ? parsed.host : "",
      endpointPort: parsed ? parsed.port : 0,
      endpointScheme: parsed ? parsed.scheme : "",
      runtimeStatus,
      appliedMode: applied.appliedMode,
      appliedReason: applied.reason,
      currentHostname,
      activeForCurrentSite,
    };
  }

  async function setEnabled(profileName: any, enabled: any) {
    const preferences = await loadPreferences(profileName);
    const next = await persistPreferences(profileName, {
      ...preferences,
      enabled: enabled === true,
    });
    const applied = await reapply(profileName);
    return { ...applied, success: true, preferences: next };
  }

  async function setMode(profileName: any, mode: any) {
    const preferences = await loadPreferences(profileName);
    const normalizedMode = normalizeText(mode).toLowerCase() === MODE_SITE ? MODE_SITE : MODE_ALWAYS;
    const next = await persistPreferences(profileName, { ...preferences, mode: normalizedMode });
    const applied = await reapply(profileName);
    return { ...applied, success: true, preferences: next };
  }

  async function setEndpoint(profileName: any, endpoint: any) {
    const rawEndpoint = normalizeText(endpoint);
    if (rawEndpoint && !parseEndpoint(rawEndpoint)) {
      return {
        success: false,
        error: "invalid-endpoint",
        message: "Enter a proxy endpoint as host:port (for example 127.0.0.1:40000).",
      };
    }
    const preferences = await loadPreferences(profileName);
    const next = await persistPreferences(profileName, { ...preferences, endpoint: rawEndpoint });
    const applied = await reapply(profileName);
    return { ...applied, success: true, preferences: next };
  }

  async function setSitePreference(profileName: any, hostname: any, allowed: any) {
    const normalizedHostname = normalizeHostname(hostname);
    if (!normalizedHostname) {
      return { success: false, error: "invalid-hostname" };
    }
    const preferences = await loadPreferences(profileName);
    const nextAllowlist = new Set(preferences.siteAllowlist);
    if (allowed === true) nextAllowlist.add(normalizedHostname);
    else nextAllowlist.delete(normalizedHostname);
    const next = await persistPreferences(profileName, {
      ...preferences,
      siteAllowlist: Array.from(nextAllowlist),
    });
    const applied = await reapply(profileName);
    return { ...applied, success: true, preferences: next };
  }

  function registerIpcHandlers(ipcMain: any, channels = BROWSER_IPC_CHANNELS) {
    ipcMain.handle(
      channels.getSecureNetworkState,
      async (_event: any, profileName = DEFAULT_PROFILE_NAME, currentUrl = "") =>
        getSecureNetworkState(profileName, currentUrl)
    );
    ipcMain.handle(
      channels.setSecureNetworkEnabled,
      async (_event: any, profileName = DEFAULT_PROFILE_NAME, enabled = false) =>
        setEnabled(profileName, enabled)
    );
    ipcMain.handle(
      channels.setSecureNetworkMode,
      async (_event: any, profileName = DEFAULT_PROFILE_NAME, mode = MODE_ALWAYS) =>
        setMode(profileName, mode)
    );
    ipcMain.handle(
      channels.setSecureNetworkEndpoint,
      async (_event: any, profileName = DEFAULT_PROFILE_NAME, endpoint = "") =>
        setEndpoint(profileName, endpoint)
    );
    ipcMain.handle(
      channels.setSecureNetworkSitePreference,
      async (
        _event: any,
        profileName = DEFAULT_PROFILE_NAME,
        hostname = "",
        allowed = false
      ) => setSitePreference(profileName, hostname, allowed)
    );
  }

  async function start() {
    removeBootstrapHandler = browserProfileService.registerSessionBootstrapHandler(
      async ({ profileName, session }: { profileName: any; session: any }) => {
        await applyToSession(profileName, session);
      }
    );
  }

  function dispose() {
    removeBootstrapHandler?.();
    removeBootstrapHandler = null;
    preferencesCache.clear();
    sessionsByProfile.clear();
    appliedState.clear();
  }

  return {
    MODE_ALWAYS,
    MODE_SITE,
    RUNTIME_ACTIVE,
    RUNTIME_NEEDS_ENDPOINT,
    RUNTIME_OFF,
    SECURE_NETWORK_PREFERENCES_VERSION,
    applyToSession,
    dispose,
    getPreferencesFilePath,
    getSecureNetworkState,
    parseEndpoint,
    registerIpcHandlers,
    reapply,
    setEnabled,
    setEndpoint,
    setMode,
    setSitePreference,
    start,
  };
}

module.exports = {
  MODE_ALWAYS,
  MODE_SITE,
  RUNTIME_ACTIVE,
  RUNTIME_NEEDS_ENDPOINT,
  RUNTIME_OFF,
  SECURE_NETWORK_PREFERENCES_VERSION,
  createSecureNetworkRuntimeService,
  parseEndpoint,
};

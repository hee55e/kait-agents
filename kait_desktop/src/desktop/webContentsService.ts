const { Menu } = require("electron");
const { capturePageWhenReady } = require("../browser/captureReadiness");
const { buildPageQrCodeDataUrl, buildPageSourceUrl, isReadablePageUrl } = require("./pageContextActions");
const {
  DESKTOP_WINDOW_ROLES,
  getAuthPopupOverrideOptions: getDefaultAuthPopupOverrideOptions,
  resolveDesktopWindowOpenPolicy,
  setDesktopWindowRole,
} = require("./windowRoles");

function sanitizeFilename(filename: any, fallback = "download") {
  const sanitized = String(filename || "")
    .replace(/[<>:"/\\|?*\x00-\x1F]/g, "_")
    .replace(/\s+/g, " ")
    .trim();
  return sanitized || fallback;
}

function getExtensionFromMimeType(mimeType: any) {
  const normalized = String(mimeType || "").toLowerCase();
  const byType = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/bmp": "bmp",
    "image/svg+xml": "svg",
    "image/x-icon": "ico",
    "video/mp4": "mp4",
    "video/webm": "webm",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/wav": "wav",
    "audio/webm": "webm",
    "application/pdf": "pdf",
  };
  return (byType as Record<string, string>)[normalized] || "";
}

function parseDataUrl(dataUrl: any) {
  const match = /^data:([^;,]+)?(?:;charset=[^;,]+)?(;base64)?,([\s\S]*)$/i.exec(String(dataUrl || ""));
  if (!match) return null;

  const mimeType = String(match[1] || "").toLowerCase();
  const isBase64 = Boolean(match[2]);
  const rawPayload = match[3] || "";
  const compactPayload = rawPayload.replace(/\s/g, "");
  let decodedPayload = compactPayload;
  try {
    decodedPayload = decodeURIComponent(compactPayload);
  } catch {}

  try {
    const buffer = isBase64
      ? Buffer.from(decodedPayload, "base64")
      : Buffer.from(decodedPayload, "utf8");
    return { mimeType, buffer };
  } catch {
    return null;
  }
}

function inferDownloadFilename(pathLib: any, resourceUrl: any, fallbackBase = "download", fallbackExtension = "bin") {
  let candidate = "";
  let extensionFromMime = "";

  if (String(resourceUrl || "").startsWith("data:")) {
    const parsed = parseDataUrl(resourceUrl);
    extensionFromMime = getExtensionFromMimeType(parsed?.mimeType || "");
  } else {
    try {
      const parsedUrl = new URL(resourceUrl);
      const hintedName =
        parsedUrl.searchParams.get("filename") ||
        parsedUrl.searchParams.get("file") ||
        parsedUrl.searchParams.get("name") ||
        "";
      const pathName = pathLib.basename(parsedUrl.pathname || "");
      candidate = decodeURIComponent(hintedName || pathName || "");
    } catch {}
  }

  candidate = sanitizeFilename(candidate, fallbackBase);
  const ext = pathLib.extname(candidate);
  if (ext) return candidate;

  const normalizedExt = sanitizeFilename(extensionFromMime || fallbackExtension, "").replace(/^\.+/, "");
  if (!normalizedExt) return candidate;
  return `${candidate}.${normalizedExt}`;
}

function buildReactScanWorkbenchUrl(rawUrl: any) {
  try {
    const parsed = new URL(String(rawUrl || ""));
    if (parsed.searchParams.get("mode") === "mini") return null;
    if (parsed.searchParams.get("app") !== "desktop") return null;
    parsed.searchParams.delete("safeMode");
    parsed.searchParams.delete("safe");
    parsed.searchParams.delete("scan");
    parsed.searchParams.set("reactScan", "1");
    return parsed.toString();
  } catch {
    return null;
  }
}

function isNavigationAbortError(error: any) {
  const code = String(error?.code || "").trim().toUpperCase();
  const message = String(error?.message || error || "").trim();
  const errno = Number(error?.errno);
  return errno === -3 || code === "ERR_ABORTED" || /ERR_ABORTED|\(-3\)/i.test(message);
}

function loadUrlIgnoringNavigationAbort(contents: any, url: any, logger: any = console) {
  const loadResult = contents.loadURL(url);
  if (!loadResult || typeof loadResult.catch !== "function") {
    return loadResult;
  }
  return loadResult.catch((error: any) => {
    if (!isNavigationAbortError(error)) {
      throw error;
    }
    logger?.log?.(`[Webview] Ignored non-fatal navigation abort while loading: ${url}`);
    return null;
  });
}


const PAGE_SAVE_EXTENSION_BY_TYPE: Record<string, string> = {
  HTMLComplete: "html",
  HTMLOnly: "html",
  MHTML: "mhtml",
};

function getPageUrl(contents: any) {
  try {
    return String(contents?.getURL?.() || "").trim();
  } catch {
    return "";
  }
}

function getPageTitle(contents: any) {
  try {
    return String(contents?.getTitle?.() || "").trim();
  } catch {
    return "";
  }
}

function inferPageFilename(pathLib: any, pageUrl: any, pageTitle: any, extension = "html") {
  const safeExtension = sanitizeFilename(extension, "html").replace(/^\.+/, "") || "html";
  const safeTitle = sanitizeFilename(pageTitle, "");
  if (safeTitle) return `${safeTitle}.${safeExtension}`;

  try {
    const parsed = new URL(String(pageUrl || ""));
    const host = sanitizeFilename(parsed.hostname || "page", "page");
    const pathnameBase = sanitizeFilename(pathLib.basename(parsed.pathname || ""), "");
    const baseWithoutExtension = pathnameBase
      ? sanitizeFilename(pathnameBase.replace(new RegExp(`${pathLib.extname(pathnameBase).replace(/\./g, "\\.")}$`), ""), "page")
      : host;
    return `${baseWithoutExtension || host || "page"}.${safeExtension}`;
  } catch {
    return `page.${safeExtension}`;
  }
}

function ensureFileExtension(pathLib: any, filePath: any, extension: any) {
  const normalized = String(filePath || "");
  if (!normalized) return normalized;
  if (pathLib.extname(normalized)) return normalized;
  const safeExtension = sanitizeFilename(extension, "").replace(/^\.+/, "");
  return safeExtension ? `${normalized}.${safeExtension}` : normalized;
}

function isAuthPopupUrl(rawUrl: any) {
  try {
    const parsed = new URL(String(rawUrl || ""));
    const hostname = String(parsed.hostname || "").toLowerCase();
    const pathname = String(parsed.pathname || "").toLowerCase();
    const fullUrl = `${hostname}${pathname}${parsed.search}`.toLowerCase();

    const knownAuthHosts = [
      "accounts.google.com",
      "login.microsoftonline.com",
      "login.live.com",
      "appleid.apple.com",
      "github.com",
      "auth.openai.com",
      "oauth.telegram.org",
      "slack.com",
      "zoom.us",
      "discord.com",
      "www.facebook.com",
    ];
    const hostMatches = knownAuthHosts.some((candidate) => hostname === candidate || hostname.endsWith(`.${candidate}`));
    if (hostMatches) return true;

    const authMarkers = [
      "/oauth",
      "/oauth2",
      "/o/oauth2",
      "/authorize",
      "/authorization",
      "/auth",
      "/login",
      "/signin",
      "/sso",
      "/saml",
      "/oidc",
      "/gsi/select",
      "response_type=code",
      "grant_type=authorization_code",
      "client_id=",
      "redirect_uri=",
      "scope=openid",
      "prompt=consent",
    ];
    return authMarkers.some((marker) => fullUrl.includes(marker));
  } catch {
    return false;
  }
}

function createDesktopWebContentsService({
  app,
  BrowserWindow,
  clipboard,
  capturePageWhenReadyImpl = capturePageWhenReady,
  dialog,
  fs,
  getAuthPopupOverrideOptions = getDefaultAuthPopupOverrideOptions,
  getMiniPopupOverrideOptions,
  getAppPopupOverrideOptions = null,
  isAppOriginUrl = null,
  prepareAppPopupWindow = null,
  isMiniModeUrl,
  isDev,
  logger = console,
  menuFactory = Menu,
  openDesktopTab = null,
  openRetainedBrowserTab = null,
  claimAiContextMenu = null,
  path,
  shell,
}: any = {}) {
  let registered = false;

  async function resolveBlobUrlToDataUrl(contents: any, blobUrl: any) {
    const script = `
      (async () => {
        const response = await fetch(${JSON.stringify(blobUrl)});
        const blob = await response.blob();
        return await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onloadend = () => resolve(reader.result);
          reader.onerror = () => reject(new Error("Failed to read blob data"));
          reader.readAsDataURL(blob);
        });
      })();
    `;
    const result = await contents.executeJavaScript(script, true);
    if (typeof result !== "string" || !result.startsWith("data:")) {
      throw new Error("Blob URL conversion failed");
    }
    return result;
  }

  async function saveResourceAs(contents: any, resourceUrl: any, options: any = {}) {
    if (!resourceUrl || typeof resourceUrl !== "string") return;
    if (!contents || contents.isDestroyed()) return;

    let resolvedResourceUrl = resourceUrl;
    if (resolvedResourceUrl.startsWith("blob:")) {
      resolvedResourceUrl = await resolveBlobUrlToDataUrl(contents, resolvedResourceUrl);
    }

    const fallbackBase = options.fallbackBase || "download";
    const fallbackExtension = options.fallbackExtension || "bin";
    const suggestedName = inferDownloadFilename(path, resolvedResourceUrl, fallbackBase, fallbackExtension);
    const { canceled, filePath } = await dialog.showSaveDialog({
      title: "다른 이름으로 저장",
      defaultPath: path.join(app.getPath("downloads"), suggestedName),
      buttonLabel: "저장",
    });

    if (canceled || !filePath) return;

    if (resolvedResourceUrl.startsWith("data:")) {
      const parsed = parseDataUrl(resolvedResourceUrl);
      if (!parsed) throw new Error("Invalid data URL");
      await fs.promises.writeFile(filePath, parsed.buffer);
      return;
    }

    await new Promise<void>((resolve, reject) => {
      const targetSession = contents.session;
      const timeout = setTimeout(() => {
        targetSession.removeListener("will-download", onWillDownload);
        reject(new Error("Download did not start in time"));
      }, 15000);

      const onWillDownload = (_event: any, item: any, downloadSource: any) => {
        if (!downloadSource || downloadSource.id !== contents.id) return;

        clearTimeout(timeout);
        targetSession.removeListener("will-download", onWillDownload);
        item.setSavePath(filePath);
        item.once("done", (_doneEvent: any, state: any) => {
          if (state === "completed") {
            resolve();
            return;
          }
          reject(new Error(`Download failed: ${state}`));
        });
      };

      targetSession.on("will-download", onWillDownload);
      try {
        contents.downloadURL(resolvedResourceUrl);
      } catch (error) {
        clearTimeout(timeout);
        targetSession.removeListener("will-download", onWillDownload);
        reject(error);
      }
    });
  }


  function openBrowserContextUrl(contents: any, url: string, target: "new_tab" | "new_viewport" = "new_tab") {
    const hostContents = contents.hostWebContents;
    if (hostContents) {
      hostContents.send("browser-open-link", {
        url,
        target,
        pageURL: getPageUrl(contents),
        pageTitle: getPageTitle(contents),
      });
      return;
    }

    if (target === "new_tab" && typeof openDesktopTab === "function") {
      openDesktopTab({ url }).catch?.((error: any) => {
        logger.error("[Context Menu] Failed to open desktop tab:", error);
      });
      return;
    }

    loadUrlIgnoringNavigationAbort(contents, url, logger);
  }

  async function savePageAs(contents: any, saveType: "HTMLComplete" | "HTMLOnly" | "MHTML" = "HTMLComplete") {
    if (!contents || contents.isDestroyed()) return;
    const pageUrl = getPageUrl(contents);
    const pageTitle = getPageTitle(contents);
    const extension = PAGE_SAVE_EXTENSION_BY_TYPE[saveType] || "html";
    const suggestedName = inferPageFilename(path, pageUrl, pageTitle, extension);
    const { canceled, filePath } = await dialog.showSaveDialog({
      title: "페이지 다른 이름으로 저장",
      defaultPath: path.join(app.getPath("downloads"), suggestedName),
      buttonLabel: "저장",
      filters: [
        { name: "Web Page, complete", extensions: ["html", "htm"] },
        { name: "Web Page, HTML only", extensions: ["html", "htm"] },
        { name: "Web Archive", extensions: ["mhtml", "mht"] },
      ],
    });

    if (canceled || !filePath) return;
    const normalizedPath = ensureFileExtension(path, filePath, extension);
    const requestedExtension = path.extname(normalizedPath).toLowerCase();
    const resolvedSaveType = requestedExtension === ".mhtml" || requestedExtension === ".mht" ? "MHTML" : saveType;
    await contents.savePage(normalizedPath, resolvedSaveType);
  }

  async function savePagePdf(contents: any) {
    if (!contents || contents.isDestroyed()) return;
    const pageUrl = getPageUrl(contents);
    const pageTitle = getPageTitle(contents);
    const suggestedName = inferPageFilename(path, pageUrl, pageTitle, "pdf");
    const { canceled, filePath } = await dialog.showSaveDialog({
      title: "PDF로 저장",
      defaultPath: path.join(app.getPath("downloads"), suggestedName),
      buttonLabel: "저장",
      filters: [{ name: "PDF Document", extensions: ["pdf"] }],
    });

    if (canceled || !filePath) return;
    const normalizedPath = ensureFileExtension(path, filePath, "pdf");
    const pdfBuffer = await contents.printToPDF({ printBackground: true });
    await fs.promises.writeFile(normalizedPath, pdfBuffer);
  }

  async function printPage(contents: any) {
    if (!contents || contents.isDestroyed()) return;
    await new Promise<void>((resolve, reject) => {
      contents.print({ silent: false, printBackground: true }, (success: boolean, failureReason: string) => {
        if (success) {
          resolve();
          return;
        }
        reject(new Error(failureReason || "Print failed"));
      });
    });
  }

  async function copyTextToClipboard(text: string) {
    try {
      await clipboard.writeText(text);
    } catch (error) {
      logger.error("[Context Menu] Failed to copy text:", error);
      dialog.showErrorBox("복사 실패", error instanceof Error ? error.message : "클립보드에 복사하지 못했습니다.");
    }
  }

  function buildPageShareSubmenu(contents: any): Electron.MenuItemConstructorOptions[] {
    const pageUrl = getPageUrl(contents);
    const pageTitle = getPageTitle(contents);
    const submenu: Electron.MenuItemConstructorOptions[] = [
      {
        label: "Copy Page Address",
        enabled: Boolean(pageUrl),
        click: () => copyTextToClipboard(pageUrl),
      },
      {
        label: "Copy Page as Markdown",
        enabled: Boolean(pageUrl),
        click: () => copyTextToClipboard(`[${pageTitle || pageUrl}](${pageUrl})`),
      },
    ];

    if (isReadablePageUrl(pageUrl)) {
      submenu.push({ type: "separator" });
      submenu.push({
        label: "Create QR Code for Page",
        click: () => {
          try {
            openBrowserContextUrl(contents, buildPageQrCodeDataUrl(pageUrl, pageTitle), "new_tab");
          } catch (error) {
            logger.error("[Context Menu] Failed to create page QR code:", error);
            dialog.showErrorBox(
              "QR 코드 생성 실패",
              error instanceof Error ? error.message : "페이지 QR 코드를 만들지 못했습니다."
            );
          }
        },
      });
    }

    if (process.platform === "darwin" && isReadablePageUrl(pageUrl)) {
      submenu.push({ type: "separator" });
      submenu.push({
        label: "Share Page...",
        role: "shareMenu",
        sharingItem: {
          texts: [pageTitle || pageUrl],
          urls: [pageUrl],
        },
      });
    }

    return submenu;
  }

  function registerAppHandlers() {
    if (registered) return;
    registered = true;

    app.on("web-contents-created", (_event: any, contents: any) => {
      const contentsType = contents.getType();
      const isWebviewGuest = contentsType === "webview";
      const supportsBrowserContextMenu =
        contentsType === "window" || contentsType === "webview" || contentsType === "browserView";

      if (!supportsBrowserContextMenu) return;

      contents.on("did-create-window", (childWindow: any, details: any = {}) => {
        const policy = resolveDesktopWindowOpenPolicy({
          contentsType,
          url: details?.url,
          isAuthPopupUrl,
          isMiniModeUrl,
        });
        setDesktopWindowRole(childWindow, policy.role || DESKTOP_WINDOW_ROLES.POPUP);

        // A same-origin child is a real Studio window, so it needs the same navigation guard and
        // bridge diagnostics as every managed window; otherwise a popup that loses its preload
        // fails silently. Third-party children are left alone so OAuth redirect chains keep working.
        if (prepareAppPopupWindow && isAppOriginUrl?.(details?.url)) {
          prepareAppPopupWindow(childWindow);
        }
      });

      if (isWebviewGuest) {
        contents.setWindowOpenHandler(({ url, disposition }: { url: string; disposition?: string }) => {
          const policy = resolveDesktopWindowOpenPolicy({
            contentsType: "webview",
            url,
            isAuthPopupUrl,
            isMiniModeUrl,
          });

          if (policy.role === DESKTOP_WINDOW_ROLES.AUTH_POPUP) {
            logger.log(`[Webview] Allowing auth popup window: ${url}`);
            return {
              action: "allow",
              overrideBrowserWindowOptions: getAuthPopupOverrideOptions(),
            };
          }

          // A tab of an AI-controllable browser session opens the page as a new tab there, like a browser;
          // other guests keep loading it in place.
          if (openRetainedBrowserTab?.(contents, url, disposition || "default")) return { action: "deny" };
          logger.log(`[Webview] Intercepted new window request: ${url}`);
          loadUrlIgnoringNavigationAbort(contents, url, logger);
          return { action: "deny" };
        });
      } else if (contentsType === "window") {
        contents.setWindowOpenHandler(({ url }: { url: string }) => {
          const policy = resolveDesktopWindowOpenPolicy({
            contentsType: "window",
            url,
            isAuthPopupUrl,
            isMiniModeUrl,
          });

          if (policy.role === DESKTOP_WINDOW_ROLES.MINI_POPUP) {
            const sourceWindow = BrowserWindow.fromWebContents(contents);
            return {
              action: "allow",
              overrideBrowserWindowOptions: getMiniPopupOverrideOptions(sourceWindow),
            };
          }

          // A window.open() child does not inherit `preload` from its opener. Without an explicit
          // override a same-origin popup came up with window.kaitDesktop undefined, so the whole
          // app shell rendered inside it and every persistent viewport fell back to the
          // "Desktop Bridge Required" gate. Only our own origin may inherit the bridge: a
          // third-party popup (OAuth consent, provider login) must never receive the KAIT IPC
          // surface.
          if (getAppPopupOverrideOptions && isAppOriginUrl?.(url)) {
            return {
              action: "allow",
              overrideBrowserWindowOptions: getAppPopupOverrideOptions(),
            };
          }

          return { action: "allow" };
        });
      }

      contents.on("context-menu", (_e: any, params: any = {}) => {
        // AI input on a browser guest asked for this menu (a right click or Shift+F10): the page's own
        // contextmenu handler already ran, and the native menu would pop at the owner's cursor. Owner of
        // the claims: browser/aiContextMenuClaims.ts. Studio's own windows never ask.
        if (isWebviewGuest && typeof claimAiContextMenu === "function" && claimAiContextMenu(contents, params)) {
          logger.log("[Webview] AI-requested context menu not shown", { guestId: contents.id, source: params.menuSourceType });
          return;
        }
        const { x = 0, y = 0, linkURL, srcURL, selectionText, isEditable, mediaType } = params;
        const menuItems: Electron.MenuItemConstructorOptions[] = [];
        const pushSeparator = () => {
          if (menuItems.length === 0) return;
          const lastMenuItem = menuItems.at(-1);
          if (lastMenuItem?.type === "separator") return;
          menuItems.push({ type: "separator" });
        };

        if (isWebviewGuest && isEditable) {
          menuItems.push({
            label: "✨ Ask AI to Fill",
            accelerator: "CmdOrCtrl+K",
            click: () => {
              const hostContents = contents.hostWebContents;
              if (!hostContents) return;
              hostContents.send("binding-ai-fill", {
                x,
                y,
                selectionText,
                isEditable,
                pageURL: contents.getURL(),
                pageTitle: contents.getTitle(),
              });
            },
          });
          pushSeparator();
        }

        if (isWebviewGuest && selectionText) {
          menuItems.push({
            label: `🤖 Ask AI about "${selectionText.substring(0, 15)}${selectionText.length > 15 ? "..." : ""}"`,
            click: () => {
              const hostContents = contents.hostWebContents;
              if (!hostContents) return;
              hostContents.send("binding-ai-ask", {
                selectionText,
                pageURL: contents.getURL(),
                pageTitle: contents.getTitle(),
              });
            },
          });
          pushSeparator();
        }

        if (isWebviewGuest && !isEditable && !selectionText && !linkURL && (!mediaType || mediaType === "none")) {
          menuItems.push({
            label: "✨ Ask AI about this Page",
            click: async () => {
              const hostContents = contents.hostWebContents;
              if (!hostContents) return;
              try {
                const image = await capturePageWhenReadyImpl(contents);
                const screenshot = image.toDataURL();
                hostContents.send("binding-ai-ask", {
                  screenshot,
                  mediaType: "page",
                  pageURL: contents.getURL(),
                  pageTitle: contents.getTitle(),
                  x,
                  y,
                });
              } catch (error) {
                logger.error("[Binding AI] Failed to capture page:", error);
              }
            },
          });
          pushSeparator();
        }

        if (linkURL) {
          if (isWebviewGuest) {
            menuItems.push({
              label: "Open Link in New Tab",
              click: () => {
                const hostContents = contents.hostWebContents;
                if (hostContents) {
                  hostContents.send("browser-open-link", {
                    url: linkURL,
                    target: "new_tab",
                    pageURL: contents.getURL(),
                    pageTitle: contents.getTitle(),
                  });
                } else {
                  loadUrlIgnoringNavigationAbort(contents, linkURL, logger);
                }
              },
            });
            menuItems.push({
              label: "Open Link in New Viewport",
              click: () => {
                const hostContents = contents.hostWebContents;
                if (hostContents) {
                  hostContents.send("browser-open-link", {
                    url: linkURL,
                    target: "new_viewport",
                    pageURL: contents.getURL(),
                    pageTitle: contents.getTitle(),
                  });
                } else {
                  loadUrlIgnoringNavigationAbort(contents, linkURL, logger);
                }
              },
            });
            pushSeparator();
          }

          menuItems.push({
            label: "Open Link in System Browser",
            click: () => shell.openExternal(linkURL),
          });
          menuItems.push({
            label: "Save Link As...",
            click: async () => {
              try {
                await saveResourceAs(contents, linkURL, {
                  fallbackBase: "download",
                  fallbackExtension: "bin",
                });
              } catch (error) {
                logger.error("[Context Menu] Failed to save link:", error);
                dialog.showErrorBox(
                  "링크 저장 실패",
                  error instanceof Error ? error.message : "링크 리소스를 저장하지 못했습니다."
                );
              }
            },
          });
          menuItems.push({
            label: "Copy Link Address",
            click: () => copyTextToClipboard(linkURL),
          });
          pushSeparator();
        }

        if (!isWebviewGuest) {
          const reactScanUrl = buildReactScanWorkbenchUrl(contents.getURL());
          if (reactScanUrl && typeof openDesktopTab === "function") {
            menuItems.push({
              label: "Open React Scan Workbench Tab",
              click: async () => {
                try {
                  const result = await openDesktopTab({ url: reactScanUrl });
                  if (!result?.success) {
                    throw new Error(result?.error || "Failed to open React Scan workbench");
                  }
                } catch (error) {
                  logger.error("[Context Menu] Failed to open React Scan workbench:", error);
                  dialog.showErrorBox(
                    "React Scan 열기 실패",
                    error instanceof Error ? error.message : "React Scan 워크벤치 탭을 열지 못했습니다."
                  );
                }
              },
            });
            pushSeparator();
          }
        }

        if (mediaType === "image" && srcURL) {
          if (isWebviewGuest) {
            menuItems.push({
              label: "✨ Ask AI about Image",
              click: () => {
                const hostContents = contents.hostWebContents;
                if (!hostContents) return;
                hostContents.send("binding-ai-ask", {
                  srcURL,
                  mediaType: "image",
                  pageURL: contents.getURL(),
                  pageTitle: contents.getTitle(),
                });
              },
            });
            pushSeparator();
          }

          menuItems.push({
            label: "Save Image As...",
            click: async () => {
              try {
                await saveResourceAs(contents, srcURL, {
                  fallbackBase: "image",
                  fallbackExtension: "png",
                });
              } catch (error) {
                logger.error("[Context Menu] Failed to save image:", error);
                dialog.showErrorBox(
                  "이미지 저장 실패",
                  error instanceof Error ? error.message : "이미지를 저장하지 못했습니다."
                );
              }
            },
          });
          menuItems.push({
            label: "Copy Image",
            click: () => {
              try {
                contents.copyImageAt(x, y);
              } catch {
                void copyTextToClipboard(srcURL);
              }
            },
          });
          menuItems.push({
            label: "Copy Image Address",
            click: () => copyTextToClipboard(srcURL),
          });
          if (!srcURL.startsWith("data:") && !srcURL.startsWith("blob:")) {
            menuItems.push({
              label: "Open Image in System Browser",
              click: () => shell.openExternal(srcURL),
            });
          }
          pushSeparator();
        } else if (srcURL && mediaType && mediaType !== "none") {
          menuItems.push({
            label: "Save Media As...",
            click: async () => {
              try {
                await saveResourceAs(contents, srcURL, {
                  fallbackBase: "media",
                  fallbackExtension: "bin",
                });
              } catch (error) {
                logger.error("[Context Menu] Failed to save media:", error);
                dialog.showErrorBox(
                  "미디어 저장 실패",
                  error instanceof Error ? error.message : "미디어를 저장하지 못했습니다."
                );
              }
            },
          });
          pushSeparator();
        }

        if (selectionText) {
          menuItems.push({ label: "Copy", role: "copy" });
          menuItems.push({
            label: `Search "${selectionText.substring(0, 20)}${selectionText.length > 20 ? "..." : ""}"`,
            click: () => shell.openExternal(`https://www.google.com/search?q=${encodeURIComponent(selectionText)}`),
          });
          pushSeparator();
        }

        if (isEditable) {
          menuItems.push({ label: "Undo", role: "undo" });
          menuItems.push({ label: "Redo", role: "redo" });
          pushSeparator();
          menuItems.push({ label: "Cut", role: "cut" });
          menuItems.push({ label: "Copy", role: "copy" });
          menuItems.push({ label: "Paste", role: "paste" });
          menuItems.push({ label: "Paste and Match Style", role: "pasteAndMatchStyle" });
          pushSeparator();
          menuItems.push({ label: "Select All", role: "selectAll" });
          pushSeparator();
        }

        menuItems.push({
          label: "Back",
          enabled: (contents.navigationHistory ?? contents).canGoBack(),
          click: () => (contents.navigationHistory ?? contents).goBack(),
        });
        menuItems.push({
          label: "Forward",
          enabled: (contents.navigationHistory ?? contents).canGoForward(),
          click: () => (contents.navigationHistory ?? contents).goForward(),
        });
        menuItems.push({
          label: "Reload",
          click: () => contents.reload(),
        });
        pushSeparator();

        if (isWebviewGuest || contentsType === "browserView") {
          menuItems.push({
            label: "Save Page As...",
            enabled: typeof contents.savePage === "function" && isReadablePageUrl(getPageUrl(contents)),
            click: async () => {
              try {
                await savePageAs(contents, "HTMLComplete");
              } catch (error) {
                logger.error("[Context Menu] Failed to save page:", error);
                dialog.showErrorBox(
                  "페이지 저장 실패",
                  error instanceof Error ? error.message : "페이지를 저장하지 못했습니다."
                );
              }
            },
          });
          menuItems.push({
            label: "Save Page as PDF...",
            enabled: typeof contents.printToPDF === "function" && isReadablePageUrl(getPageUrl(contents)),
            click: async () => {
              try {
                await savePagePdf(contents);
              } catch (error) {
                logger.error("[Context Menu] Failed to save page as PDF:", error);
                dialog.showErrorBox(
                  "PDF 저장 실패",
                  error instanceof Error ? error.message : "페이지 PDF를 저장하지 못했습니다."
                );
              }
            },
          });
          menuItems.push({
            label: "Print...",
            enabled: typeof contents.print === "function" && isReadablePageUrl(getPageUrl(contents)),
            click: async () => {
              try {
                await printPage(contents);
              } catch (error) {
                logger.error("[Context Menu] Failed to print page:", error);
                dialog.showErrorBox(
                  "인쇄 실패",
                  error instanceof Error ? error.message : "페이지를 인쇄하지 못했습니다."
                );
              }
            },
          });
          const pageSourceUrl = buildPageSourceUrl(getPageUrl(contents));
          menuItems.push({
            label: "View Page Source",
            enabled: Boolean(pageSourceUrl),
            click: () => {
              if (pageSourceUrl) openBrowserContextUrl(contents, pageSourceUrl, "new_tab");
            },
          });
          menuItems.push({
            label: "Share Page",
            enabled: Boolean(getPageUrl(contents)),
            submenu: buildPageShareSubmenu(contents),
          });
          pushSeparator();
        }

        if (isWebviewGuest || isDev) {
          menuItems.push({
            label: "Inspect Element",
            click: () => contents.inspectElement(x, y),
          });
        }

        const lastMenuItem = menuItems.at(-1);
        if (menuItems.length > 0 && lastMenuItem?.type === "separator") {
          menuItems.pop();
        }
        if (menuItems.length === 0) return;

        const menu = menuFactory.buildFromTemplate(menuItems);
        menu.popup();
      });
    });
  }

  return {
    registerAppHandlers,
    saveResourceAs,
  };
}

module.exports = {
  buildPageQrCodeDataUrl,
  buildPageSourceUrl,
  buildReactScanWorkbenchUrl,
  createDesktopWebContentsService,
  inferDownloadFilename,
  isAuthPopupUrl,
  isNavigationAbortError,
  loadUrlIgnoringNavigationAbort,
  parseDataUrl,
  sanitizeFilename,
};

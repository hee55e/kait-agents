/**
 * Global type declarations to resolve type conflicts
 * during JS to TS migration
 */

// Allow any index signatures on objects
declare global {
  interface ObjectConstructor {
    [key: string]: any;
  }

  interface Performance {
    memory?: {
      usedJSHeapSize: number
      totalJSHeapSize: number
      jsHeapSizeLimit: number
    }
  }

  type KaitDesktopWindowRole = 'main' | 'mini' | 'chatFull' | 'miniPopup' | 'motionAvatarOverlay' | 'authPopup' | 'devtools' | 'popup' | 'unknown'

  interface KaitDisplayRect {
    x: number
    y: number
    width: number
    height: number
  }

  interface KaitDisplaySize {
    width: number
    height: number
  }

  interface KaitDisplayInfo {
    id: number | string | null
    label: string
    bounds: KaitDisplayRect
    workArea: KaitDisplayRect
    size: KaitDisplaySize | null
    scaleFactor: number
    rotation: number
    colorDepth: number | null
    colorSpace: string | null
    depthPerComponent: number | null
    monochrome: boolean
    internal: boolean
    touchSupport: string | null
    accelerometerSupport: string | null
    isPrimary: boolean
  }

  interface KaitDisplayHostWindowInfo {
    role: KaitDesktopWindowRole
    windowId: number | null
    isDestroyed: boolean
    isMain: boolean
    isMini: boolean
    isChatFull: boolean
    isMotionAvatarOverlay?: boolean
  }

  interface KaitDisplayPersistedWindowState {
    role: KaitDesktopWindowRole
    bounds: KaitDisplayRect | null
    zoomFactor: number | null
    updatedAt: string | null
  }

  interface KaitDisplayWindowState {
    role: KaitDesktopWindowRole
    windowId: number | null
    bounds: KaitDisplayRect | null
    contentBounds: KaitDisplayRect | null
    normalBounds: KaitDisplayRect | null
    position: { x: number; y: number } | null
    size: KaitDisplaySize | null
    isFullScreen: boolean
    isMaximized: boolean
    isMinimized: boolean
    isVisible: boolean
    zoomFactor: number
    display: KaitDisplayInfo | null
    persisted: KaitDisplayPersistedWindowState | null
  }

  interface KaitDisplayPolicyOperation {
    supported: boolean
    operation: string
    owner: string
    reason: string
  }

  interface KaitDisplayPolicy {
    orientationChange: KaitDisplayPolicyOperation
    resolutionChange: KaitDisplayPolicyOperation
  }

  interface KaitDisplayEnvironmentResult {
    success: boolean
    updatedAt?: string
    hostWindow?: KaitDisplayHostWindowInfo | null
    displays?: KaitDisplayInfo[]
    primaryDisplay?: KaitDisplayInfo | null
    currentDisplay?: KaitDisplayInfo | null
    window?: KaitDisplayWindowState | null
    policy?: KaitDisplayPolicy
    error?: string
  }

  interface KaitDisplayWindowStateResult {
    success: boolean
    hostWindow?: KaitDisplayHostWindowInfo | null
    window?: KaitDisplayWindowState | null
    policy?: KaitDisplayPolicy
    error?: string
  }

  interface KaitDisplayListResult {
    success: boolean
    displays?: KaitDisplayInfo[]
    primaryDisplay?: KaitDisplayInfo | null
    policy?: KaitDisplayPolicy
    error?: string
  }

  interface KaitDisplayPrimaryResult {
    success: boolean
    primaryDisplay?: KaitDisplayInfo | null
    error?: string
  }

  interface KaitDisplayFullScreenResult {
    success: boolean
    isFullScreen?: boolean
    window?: KaitDisplayWindowState | null
    error?: string
  }

  interface KaitDisplayWindowBoundsResult {
    success: boolean
    bounds?: KaitDisplayRect | null
    window?: KaitDisplayWindowState | null
    error?: string
  }

  interface KaitDisplayWindowMutationResult {
    success: boolean
    bounds?: KaitDisplayRect | null
    window?: KaitDisplayWindowState | null
    presentationMode?: boolean
    zoomFactor?: number
    error?: string
  }

  interface KaitDisplayPolicyResult {
    success: boolean
    policy?: KaitDisplayPolicy
    error?: string
  }

  interface KaitDisplayUnsupportedMutationResult extends KaitDisplayPolicyOperation {
    success: boolean
    error?: string
  }

  interface KaitDisplayMetricsChangedEvent {
    reason: string
    detail?: Record<string, unknown>
    environment?: KaitDisplayEnvironmentResult
  }

  interface KaitDisplayPlacementOptions {
    placement?: 'center' | 'top-left' | 'top-right' | 'bottom-left' | 'bottom-right' | 'fill-work-area'
    size?: Partial<KaitDisplaySize>
    margin?: number
    persist?: boolean
    animate?: boolean
  }

  interface KaitDisplayHostAPI {
    getEnvironment: () => Promise<KaitDisplayEnvironmentResult>
    getWindowState: () => Promise<KaitDisplayWindowStateResult>
    listDisplays: () => Promise<KaitDisplayListResult>
    getPrimaryDisplay: () => Promise<KaitDisplayPrimaryResult>
    isFullScreen: () => Promise<{ success: boolean; isFullScreen?: boolean; error?: string }>
    setFullScreen: (enabled: boolean) => Promise<KaitDisplayFullScreenResult>
    getWindowBounds: () => Promise<KaitDisplayWindowBoundsResult>
    setWindowBounds: (
      bounds: Partial<KaitDisplayRect>,
      options?: { persist?: boolean; animate?: boolean }
    ) => Promise<KaitDisplayWindowMutationResult>
    moveToDisplay: (
      displayId: number | string,
      options?: KaitDisplayPlacementOptions
    ) => Promise<KaitDisplayWindowMutationResult>
    setPresentationMode: (
      enabled: boolean,
      options?: KaitDisplayPlacementOptions & { displayId?: number | string }
    ) => Promise<KaitDisplayWindowMutationResult>
    setZoomFactor: (zoomFactor: number) => Promise<KaitDisplayWindowMutationResult>
    getPolicy: () => Promise<KaitDisplayPolicyResult>
    requestOrientationChange: (payload?: Record<string, unknown>) => Promise<KaitDisplayUnsupportedMutationResult>
    requestResolutionChange: (payload?: Record<string, unknown>) => Promise<KaitDisplayUnsupportedMutationResult>
    onMetricsChanged: (callback: (data: KaitDisplayMetricsChangedEvent) => void) => () => void
  }

  interface KaitMotionAvatarOverlayBounds {
    x: number
    y: number
    width: number
    height: number
  }

  interface KaitMotionAvatarOverlayResult {
    success: boolean
    windowId?: number | null
    bounds?: KaitMotionAvatarOverlayBounds | null
    error?: string
  }

  interface KaitMotionAvatarOverlayAPI {
    open: (bounds?: Partial<KaitMotionAvatarOverlayBounds>) => Promise<KaitMotionAvatarOverlayResult>
    close: () => Promise<KaitMotionAvatarOverlayResult>
    setBounds: (bounds: Partial<KaitMotionAvatarOverlayBounds>) => Promise<KaitMotionAvatarOverlayResult>
    pushState: (payload: Record<string, unknown>) => Promise<KaitMotionAvatarOverlayResult>
    control: (payload: Record<string, unknown>) => Promise<KaitMotionAvatarOverlayResult>
    getCursorPoint?: () => Promise<{ x: number; y: number }>
    setIgnoreMouse?: (ignore: boolean, options?: { forward?: boolean }) => Promise<KaitMotionAvatarOverlayResult>
    setFocusable?: (focusable: boolean) => Promise<KaitMotionAvatarOverlayResult>
    onState: <T = Record<string, unknown>>(callback: (payload: T) => void) => () => void
    onControl?: <T = Record<string, unknown>>(callback: (payload: T) => void) => () => void
  }
  // Electron Desktop API (exposed via preload.js)
  interface KaitShellPathAPI {
    revealPath: (path: string) => Promise<{
      success: boolean
      action?: 'reveal_file' | 'open_directory'
      resolvedPath?: string
      reason?: string
      error?: string
    }>
  }

  interface KaitInstalledAppRecord {
    appId: string
    title: string
    installedAt: string
    desktopShortcutPath: string | null
    startMenuShortcutPath: string | null
  }

  interface KaitInstalledAppsAPI {
    list: () => Promise<{ success: boolean; apps?: KaitInstalledAppRecord[]; count?: number; reason?: string }>
    isInstalled: (appId: string) => Promise<{ success: boolean; appId?: string; installed?: boolean; reason?: string }>
    install: (payload: { appId: string; title?: string }) => Promise<{
      success: boolean
      app?: KaitInstalledAppRecord
      shortcutsSupported?: boolean
      reason?: string
      error?: string
    }>
    uninstall: (appId: string) => Promise<{ success: boolean; appId?: string; removed?: boolean; reason?: string }>
    open: (appId: string) => Promise<{ success: boolean; appId?: string; reason?: string }>
  }

  interface KaitFileOpenRequest {
    id: string
    path: string
    fileName: string
    fileSize: number
  }

  interface KaitFileOpenAPI {
    setReady: (ready: boolean) => Promise<{ success: boolean; reason?: string }>
    getPending: () => Promise<{ success: boolean; files: KaitFileOpenRequest[] }>
    acknowledge: (ids: string[]) => Promise<{ success: boolean }>
    onAvailable: (callback: () => void) => () => void
  }

  interface KaitDesktopAPI {
    isElectron: boolean
    platform: string
    getAppInfo: () => Promise<{
      isDev: boolean
      version: string
      engineUrl: string
      viteUrl: string | null
    }>
    hostWindow?: {
      role?: KaitDesktopWindowRole
    }
    getHostWindowInfo?: () => Promise<{
      role: KaitDesktopWindowRole
      windowId: number | null
      isDestroyed: boolean
      isMain: boolean
      isMini: boolean
      isChatFull: boolean
      isMotionAvatarOverlay?: boolean
    }>
    performanceTrace?: {
      start: () => Promise<{ success: boolean; error?: string }>
      stop: () => Promise<{ success: boolean; error?: string }>
      toggle: () => Promise<{ success: boolean; error?: string }>
      status: () => Promise<{
        success: boolean
        active: boolean
        startedAt?: number | null
        startedBy?: string
        lastTracePath?: string | null
        traceOutputDir?: string
        error?: string
      }>
      openTraceDir: () => Promise<{ success: boolean; path?: string; error?: string }>
      openLastTrace: () => Promise<{ success: boolean; path?: string; error?: string }>
      profilerStart: () => Promise<Record<string, unknown>>
      profilerStop: () => Promise<Record<string, unknown>>
      profilerStatus: () => Promise<Record<string, unknown>>
      profilerSnapshot: () => Promise<Record<string, unknown>>
      openProfilerDir: () => Promise<Record<string, unknown>>
      captureHeapSnapshot: (target?: string) => Promise<Record<string, unknown>>
      optimizeRuntime: () => Promise<Record<string, unknown>>
      onStatus: (callback: (data: Record<string, unknown>) => void) => () => void
      onProfilerStatus: (callback: (data: Record<string, unknown>) => void) => () => void
    }
    versions: {
      node: string
      chrome: string
      electron: string
    }
    windowControls: {
      minimize: () => void
      maximize: () => void
      close: () => void
      isMaximized: () => Promise<boolean>
      toggleDevTools: (target?: { role?: 'main' | 'mini' | 'chatFull' | 'miniPopup'; windowId?: number }) => Promise<{ success: boolean; error?: string }>
      getHostWindowInfo?: () => Promise<{
        role: KaitDesktopWindowRole
        windowId: number | null
        isDestroyed: boolean
        isMain: boolean
        isMini: boolean
        isChatFull: boolean
        isMotionAvatarOverlay?: boolean
      }>
      resize: (width: number, height: number) => void
      getSize: () => Promise<{ width: number; height: number } | null>
    }
    shellPath?: KaitShellPathAPI
    installedApps?: KaitInstalledAppsAPI
    fileOpen?: KaitFileOpenAPI
    displayHost?: KaitDisplayHostAPI
    motionAvatarOverlay?: KaitMotionAvatarOverlayAPI
    systemDialog?: {
      confirmSync: (options?: {
        title?: string
        message?: string
        detail?: string
        confirmText?: string
        cancelText?: string
        noLink?: boolean
      }) => { success: boolean; confirmed: boolean; response?: number; error?: string }
      alertSync: (options?: {
        title?: string
        message?: string
        detail?: string
        buttonText?: string
        noLink?: boolean
      }) => { success: boolean; acknowledged: boolean; response?: number; error?: string }
    }
    chat?: {
      openTab: (url: string) => Promise<{ success: boolean; windowId?: number; error?: string }>
      focusWindow: (windowId: number) => Promise<{ success: boolean; error?: string }>
    }
    browser: {
      getPartition: (profileName?: string) => Promise<string>
      // Display-only identity of the signed-in KAIT account. The partition key is separate.
      getAccountProfile?: () => Promise<{
        accountId: string | null
        profileName: string
        displayName: string | null
        avatarUrl: string | null
      }>
      clearSession: (profileName?: string) => Promise<{ success: boolean; error?: string }>
      flushSession?: (profileName?: string) => Promise<{
        success: boolean
        profileName?: string
        storageFlushed?: boolean
        cookiesFlushed?: boolean
        error?: string
      }>
      getCookies: (profileName?: string, url?: string | null) => Promise<{ success: boolean; cookies?: unknown[]; error?: string }>
      setUserAgent: (profileName?: string, userAgent?: string) => Promise<{ success: boolean }>
      extensions: {
        list: (profileName?: string) => Promise<{
          success: boolean
          profileName?: string
          state?: {
            version: number
            updatedAt: string
            profileName: string
            profileCategory: 'authenticated' | 'research'
            policy: {
              managedExtensionsAllowed: boolean
              defaultDisabled: boolean
              summary: string
            }
            items: Array<{
              id: string
              title: string
              description: string
              capability: string
              runtimeStatus: string
              requestedEnabled: boolean
              effectiveEnabled: boolean
              policyLocked: boolean
              policyReason?: string | null
              runtimeReason?: string | null
              updatedAt?: string
            }>
          }
          error?: string
        }>
        setProfileCategory: (
          profileName?: string,
          nextCategory?: 'authenticated' | 'research'
        ) => Promise<{ success: boolean; error?: string; state?: unknown; profileCategory?: string }>
        update: (
          profileName?: string,
          extensionId?: string,
          patch?: { requestedEnabled?: boolean }
        ) => Promise<{ success: boolean; error?: string; state?: unknown; item?: unknown }>
      }
      translation: {
        guestPreloadPath?: string
        getState: (profileName?: string, currentUrl?: string) => Promise<{
          success: boolean
          profileName?: string
          effectiveEnabled?: boolean
          translated?: boolean
          targetLanguage?: string
          detectedLanguage?: string
          sourceLanguage?: string
          currentPageLanguage?: string
          currentUrl?: string
          originalUrl?: string | null
          translatedUrl?: string | null
          hostname?: string
          alwaysTranslate?: boolean
          neverTranslate?: boolean
          canTranslate?: boolean
          canRestore?: boolean
          reason?: string
          error?: string
        }>
        translatePage: (profileName?: string, currentUrl?: string) => Promise<{
          success: boolean
          url?: string
          originalUrl?: string
          targetLanguage?: string
          error?: string
        }>
        restorePage: (profileName?: string, currentUrl?: string) => Promise<{
          success: boolean
          url?: string
          translated?: boolean
          error?: string
        }>
        setSitePreference: (
          profileName?: string,
          hostname?: string,
          mode?: 'always' | 'never' | 'default'
        ) => Promise<{
          success: boolean
          profileName?: string
          preferences?: unknown
          error?: string
        }>
      }
      contentBlocking: {
        getState: (profileName?: string, currentUrl?: string) => Promise<{
          success: boolean
          profileName?: string
          hostname?: string
          effectiveEnabled?: boolean
          pausedForSite?: boolean
          activeOnSite?: boolean
          siteBlockedRequestCount?: number
          reason?: string
          error?: string
        }>
        setSitePreference: (
          profileName?: string,
          hostname?: string,
          mode?: 'pause' | 'resume'
        ) => Promise<{
          success: boolean
          profileName?: string
          preferences?: unknown
          error?: string
        }>
      }
      secureNetwork: {
        getState: (profileName?: string, currentUrl?: string) => Promise<{
          success: boolean
          profileName?: string
          preferences?: {
            version: number
            enabled: boolean
            mode: 'always' | 'site'
            endpoint: string
            siteAllowlist: string[]
            updatedAt: string
          }
          configured?: boolean
          endpointHost?: string
          endpointPort?: number
          endpointScheme?: string
          runtimeStatus?: 'off' | 'active' | 'needs-endpoint'
          appliedMode?: string
          appliedReason?: string
          currentHostname?: string
          activeForCurrentSite?: boolean
          error?: string
        }>
        setEnabled: (profileName?: string, enabled?: boolean) => Promise<{
          success: boolean
          preferences?: unknown
          applied?: boolean
          appliedMode?: string
          appliedReason?: string
          error?: string
        }>
        setMode: (profileName?: string, mode?: 'always' | 'site') => Promise<{
          success: boolean
          preferences?: unknown
          applied?: boolean
          error?: string
        }>
        setEndpoint: (profileName?: string, endpoint?: string) => Promise<{
          success: boolean
          preferences?: unknown
          applied?: boolean
          error?: string
          message?: string
        }>
        setSitePreference: (
          profileName?: string,
          hostname?: string,
          allowed?: boolean
        ) => Promise<{
          success: boolean
          preferences?: unknown
          applied?: boolean
          error?: string
        }>
      }
      listBookmarks: (profileName?: string) => Promise<{
        success: boolean
        profileName?: string
        state?: {
          version: number
          updatedAt: string
          root: {
            id: string
            type: 'folder'
            title: string
            createdAt?: string
            updatedAt?: string
            children: Array<{
              id: string
              type: 'folder' | 'bookmark'
              title: string
              url?: string
              faviconUrl?: string | null
              createdAt?: string
              updatedAt?: string
              children?: any[]
            }>
          }
        }
        error?: string
      }>
      createBookmark: (profileName?: string, payload?: Record<string, unknown>) => Promise<{ success: boolean; error?: string; state?: unknown }>
      createFolder: (profileName?: string, payload?: Record<string, unknown>) => Promise<{ success: boolean; error?: string; state?: unknown }>
      updateBookmark: (profileName?: string, payload?: Record<string, unknown>) => Promise<{ success: boolean; error?: string; state?: unknown }>
      deleteBookmark: (profileName?: string, payload?: Record<string, unknown>) => Promise<{ success: boolean; error?: string; state?: unknown }>
      moveBookmark: (profileName?: string, payload?: Record<string, unknown>) => Promise<{ success: boolean; error?: string; state?: unknown }>
      // Browsing history. KAIT owns the visit timestamps, so a period filter is real.
      history: {
        list: (profileName?: string, options?: { query?: string; limit?: number; offset?: number }) => Promise<{
          success: boolean
          profileName?: string
          total?: number
          entries?: Array<{
            id: string
            url: string
            title: string
            visitedAt: string
            visitCount: number
          }>
          error?: string
        }>
        deleteEntry: (profileName?: string, entryId?: string) => Promise<{ success: boolean; removed?: number; error?: string }>
        deleteRange: (profileName?: string, options?: { sinceIso?: string; untilIso?: string }) => Promise<{
          success: boolean
          removed?: number
          error?: string
        }>
        clear: (profileName?: string) => Promise<{ success: boolean; removed?: number; error?: string }>
      }
      // Selective clearing. Cache and cookies have no time range in Electron; history does.
      data: {
        clear: (profileName?: string, options?: { dataTypes?: string[]; sinceIso?: string }) => Promise<{
          success: boolean
          profileName?: string
          rangeLimitedToHistory?: boolean
          results?: Record<string, { success: boolean; error?: string; removed?: number }>
          error?: string
        }>
      }
      downloads: {
        list: (profileName?: string) => Promise<{
          success: boolean
          profileName?: string
          entries?: Array<{
            id: string
            filename: string
            url: string
            savePath: string
            state: 'progressing' | 'completed' | 'cancelled' | 'interrupted'
            receivedBytes: number
            totalBytes: number
            startedAt: string
          }>
          error?: string
        }>
        clear: (profileName?: string) => Promise<{ success: boolean; removed?: number; error?: string }>
        open: (profileName?: string, downloadId?: string) => Promise<{ success: boolean; error?: string }>
        reveal: (profileName?: string, downloadId?: string) => Promise<{ success: boolean; error?: string }>
      }
      permissions: {
        getState: (profileName?: string) => Promise<{
          success: boolean
          profileName?: string
          catalog?: Array<{
            id: string
            label: string
            description: string
            electronPermissions: string[]
            mediaType?: string
          }>
          defaults?: Record<string, 'ask' | 'allow' | 'block'>
          sites?: Record<string, Record<string, 'ask' | 'allow' | 'block'>>
          error?: string
        }>
        setDefault: (profileName?: string, permissionId?: string, decision?: string) => Promise<{
          success: boolean
          defaults?: Record<string, string>
          error?: string
        }>
        setSite: (profileName?: string, origin?: string, permissionId?: string, decision?: string) => Promise<{
          success: boolean
          sites?: Record<string, Record<string, string>>
          error?: string
        }>
        clearSite: (profileName?: string, origin?: string) => Promise<{
          success: boolean
          removed?: number
          sites?: Record<string, Record<string, string>>
          error?: string
        }>
        clearAll: (profileName?: string) => Promise<{ success: boolean; removed?: number; error?: string }>
      }
      storeExtensions: {
        list: (profileName?: string) => Promise<{
          success: boolean
          profileName?: string
          runtimeReady?: boolean
          extensionsPath?: string
          items?: Array<{
            id: string
            name: string
            description: string
            version: string
            iconDataUrl: string | null
            manifestVersion: number | null
            enabled: boolean
            pinned: boolean
            optionsUrl: string | null
          }>
          error?: string
        }>
        setEnabled: (profileName?: string, extensionId?: string, enabled?: boolean) => Promise<{
          success: boolean
          enabled?: boolean
          error?: string
        }>
        setPinned: (profileName?: string, extensionId?: string, pinned?: boolean) => Promise<{
          success: boolean
          pinned?: string[]
          error?: string
        }>
        uninstall: (profileName?: string, extensionId?: string) => Promise<{ success: boolean; error?: string }>
        openPopup: (
          profileName?: string,
          extensionId?: string,
          anchorRect?: { x: number; y: number; width: number; height: number }
        ) => Promise<{ success: boolean; error?: string }>
      }
    }
    // Target descriptors are runtime-owned; Studio slot IDs are never action selectors.
    // AI Browser Control API
    aiBrowser: {
      registerTarget?: (viewportId: string, guestId: number, slotId: string) => Promise<Record<string, any>>
      unregisterTarget?: (viewportId: string, target: Record<string, unknown>) => Promise<Record<string, any>>
      selectTarget?: (viewportId: string, target: Record<string, unknown>) => Promise<Record<string, any>>
      targetCommand?: (viewportId: string, command: string, params?: Record<string, unknown>) => Promise<Record<string, any>>
      onOpenTarget?: (callback: (request: { viewport_id: string; url: string; foreground: boolean }) => void) => () => void
      register: (viewportId: string, guestContentsId?: number) => Promise<{ success: boolean; viewportId?: string; error?: string }>
      unregister: (viewportId: string, expectedGuestContentsId?: number) => Promise<{ success: boolean; error?: string; skipped?: boolean; reason?: string }>
      list: () => Promise<{ success: boolean; viewports: string[] }>
      screenshot: (viewportId: string, options?: Record<string, unknown>) => Promise<{
        success: boolean
        screenshot?: string
        mimeType?: string
        width?: number
        height?: number
        // The pixel size the image was actually captured at. A live frame reports this so a
        // tap on the image maps back to the frame pixel the owner touched; `width`/`height`
        // are the AI action viewport, which can differ from the captured pixels.
        capturedWidth?: number
        capturedHeight?: number
        url?: string
        title?: string
        error?: string
      }>

      overview: (viewportId: string, options?: Record<string, unknown>) => Promise<{
        success: boolean
        screenshot?: string
        screenshot_b64?: string
        mimeType?: string
        width?: number
        height?: number
        documentWidth?: number
        documentHeight?: number
        capturedDocumentWidth?: number
        capturedDocumentHeight?: number
        captureMethod?: string
        tileCount?: number
        stabilization?: Record<string, unknown> | null
        captureSource?: Record<string, unknown> | null
        diagnostics?: Record<string, unknown> | null
        url?: string
        title?: string
        error?: string
        error_code?: string
      }>
      copyScreenshotToClipboard: (viewportId: string) => Promise<{
        success: boolean
        copied?: boolean
        kind?: 'screenshot'
        mimeType?: string
        width?: number
        height?: number
        url?: string
        title?: string
        error?: string
      }>
      captureRegionToClipboard: (
        viewportId: string,
        region: { x: number; y: number; width: number; height: number },
        options?: Record<string, unknown>
      ) => Promise<{
        success: boolean
        copied?: boolean
        kind?: 'region'
        mimeType?: string
        width?: number
        height?: number
        region?: { x: number; y: number; width: number; height: number }
        imageRegion?: { x: number; y: number; width: number; height: number }
        url?: string
        title?: string
        error?: string
      }>
      execute: (viewportId: string, script: string) => Promise<{ success: boolean; result?: unknown; error?: string }>
      /** Contract C1: via 'input' (default) fills target.element_token; 'file_chooser' clicks point/target with
       * chooser interception on and fills the chooser; 'drop' drops the files at point. Results echo upload_via. */
      upload?: (viewportId: string, params: {
        files: string[]
        via?: 'input' | 'file_chooser' | 'drop'
        target?: Record<string, unknown> & { element_token?: string }
        point?: { x: number; y: number }
        frame?: Record<string, unknown>
        coordinate_space?: 'dom_client' | 'ai_browser_viewport_css_px'
        timeout_ms?: number
      }) => Promise<Record<string, unknown> & { success: boolean; error?: string; upload_via?: 'input' | 'file_chooser' | 'drop' }>
      rawInput: (viewportId: string, commandType: string, params?: Record<string, unknown>) => Promise<Record<string, unknown> & { success: boolean; error?: string }>
      dialogAccept?: (viewportId: string, options?: Record<string, unknown>) => Promise<Record<string, unknown> & { success: boolean; error?: string }>
      dialogDismiss?: (viewportId: string, options?: Record<string, unknown>) => Promise<Record<string, unknown> & { success: boolean; error?: string }>
      click: (viewportId: string, x: number, y: number, options?: { button?: string; clickCount?: number; coordinate_space?: string; coordinateSpace?: string; basis_frame_id?: string; basisFrameId?: string; target?: Record<string, unknown>; expectedTarget?: Record<string, unknown> }) => Promise<{ success: boolean; error?: string }>
      doubleClick: (viewportId: string, x: number, y: number, options?: { button?: string; coordinate_space?: string; coordinateSpace?: string; basis_frame_id?: string; basisFrameId?: string; target?: Record<string, unknown>; expectedTarget?: Record<string, unknown> }) => Promise<{ success: boolean; error?: string }>
      type: (viewportId: string, text: string) => Promise<{ success: boolean; error?: string }>
      key: (viewportId: string, key: string, modifiers?: string[], repeat?: number) => Promise<{ success: boolean; error?: string }>
      scroll: (viewportId: string, deltaX: number, deltaY: number) => Promise<{ success: boolean; error?: string }>
      navigate: (viewportId: string, url: string) => Promise<{ success: boolean; error?: string }>
      goBack: (viewportId: string) => Promise<{ success: boolean; error?: string }>
      goForward: (viewportId: string) => Promise<{ success: boolean; error?: string }>
      reload: (viewportId: string) => Promise<{ success: boolean; error?: string }>
      getState: (viewportId: string) => Promise<{
        success: boolean
        targetId?: string
        url?: string
        title?: string
        canGoBack?: boolean
        canGoForward?: boolean
        isLoading?: boolean
        error?: string
      } & Record<string, unknown>>
      setViewportProfile?: (viewportId: string, profile?: Record<string, unknown>) => Promise<Record<string, unknown> & { success: boolean; error?: string }>
      clickAndCollectDownload: (viewportId: string, x: number, y: number, options?: Record<string, unknown>) => Promise<Record<string, unknown> & { success: boolean; error?: string }>
      listTargets: (viewportId: string) => Promise<{
        success: boolean
        targets?: Array<{
          targetId: string
          active: boolean
          url?: string
          title?: string
        }>
        error?: string
      }>
    }
    bindingAI: {
      onFill: (callback: (data: {
        selectionText?: string
        isEditable?: boolean
        pageURL?: string
        pageTitle?: string
        x?: number
        y?: number
        viewportId?: string
      }) => void) => () => void
      onAsk: (callback: (data: {
        selectionText?: string
        pageURL?: string
        pageTitle?: string
        srcURL?: string
        mediaType?: string
        screenshot?: string
        viewportId?: string
      }) => void) => () => void
      onOpenLink: (callback: (data: {
        url?: string
        target?: 'new_tab' | 'new_viewport'
        pageURL?: string
        pageTitle?: string
      }) => void) => () => void
    }
  }

  interface Window {
    kaitDesktop?: KaitDesktopAPI
  }
}

// Electron webview element type declarations
declare namespace Electron {
  interface DidNavigateEvent extends Event {
    url: string
  }
  interface DidNavigateInPageEvent extends Event {
    url: string
    isMainFrame: boolean
  }
  interface PageTitleUpdatedEvent extends Event {
    title: string
    explicitSet: boolean
  }
  interface DidFailLoadEvent extends Event {
    errorCode: number
    errorDescription: string
    validatedURL: string
    isMainFrame: boolean
  }
  interface ContextMenuEvent extends Event {
    params: {
      x: number
      y: number
      linkURL: string
      linkText: string
      pageURL: string
      frameURL: string
      srcURL: string
      mediaType: string
      hasImageContents: boolean
      isEditable: boolean
      selectionText: string
      titleText: string
      misspelledWord: string
      frameCharset: string
      inputFieldType: string
      menuSourceType: string
      [key: string]: any
    }
  }
}

declare namespace JSX {
  interface IntrinsicElements {
    webview: React.DetailedHTMLProps<
      React.HTMLAttributes<HTMLWebViewElement> & {
        src?: string
        partition?: string
        allowpopups?: string
        webpreferences?: string
        preload?: string
        httpreferrer?: string
        useragent?: string
        disablewebsecurity?: string
        nodeintegration?: string
        nodeintegrationinsubframes?: string
        plugins?: string
        enableremotemodule?: string
      },
      HTMLWebViewElement
    >
    'spline-viewer': React.DetailedHTMLProps<
      React.HTMLAttributes<HTMLElement> & {
        url?: string
      },
      HTMLElement
    >
  }
}

interface HTMLWebViewElement extends HTMLElement {
  src: string
  partition: string
  canGoBack: () => boolean
  canGoForward: () => boolean
  goBack: () => void
  goForward: () => void
  reload: () => void
  stop: () => void
  getURL: () => string
  getTitle: () => string
  isLoading: () => boolean
  executeJavaScript: (code: string) => Promise<unknown>
  openDevTools: () => void
  closeDevTools: () => void
  isDevToolsOpened: () => boolean
}

// Extend common interfaces to be more flexible
declare module '*.tsx' {
  const component: React.ComponentType<any>;
  export default component;
}

declare module '*.ts' {
  const content: any;
  export default content;
}

export { };

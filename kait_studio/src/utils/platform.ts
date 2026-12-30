/**
 * Platform Detection Utilities
 *
 * Electron 데스크탑 환경과 웹 브라우저 환경을 구분합니다.
 */

/**
 * Electron versions info structure
 */
export interface ElectronVersions {
  node?: string;
  chrome?: string;
  electron?: string;
  [key: string]: string | undefined;
}

/**
 * App info structure returned by Electron
 */
export interface AppInfo {
  name?: string;
  version?: string;
  [key: string]: unknown;
}

/**
 * KaitDesktop interface injected by preload.js
 */
export interface KaitDesktop {
  isElectron: boolean;
  platform?: string;
  versions?: ElectronVersions;
  getAppInfo: () => Promise<AppInfo>;
  performanceTrace?: {
    start?: () => Promise<Record<string, unknown>>;
    stop?: () => Promise<Record<string, unknown>>;
    toggle?: () => Promise<Record<string, unknown>>;
    status?: () => Promise<Record<string, unknown>>;
    openTraceDir?: () => Promise<Record<string, unknown>>;
    openLastTrace?: () => Promise<Record<string, unknown>>;
    profilerStart?: () => Promise<Record<string, unknown>>;
    profilerStop?: () => Promise<Record<string, unknown>>;
    profilerStatus?: () => Promise<Record<string, unknown>>;
    profilerSnapshot?: () => Promise<Record<string, unknown>>;
    openProfilerDir?: () => Promise<Record<string, unknown>>;
    captureHeapSnapshot?: (target?: string) => Promise<Record<string, unknown>>;
    optimizeRuntime?: () => Promise<Record<string, unknown>>;
    onStatus?: (callback: (data: Record<string, unknown>) => void) => () => void;
    onProfilerStatus?: (callback: (data: Record<string, unknown>) => void) => () => void;
  };
  windowControls?: {
    close?: () => void;
    minimize?: () => void;
    maximize?: () => void;
    isMaximized?: () => Promise<boolean>;
    toggleDevTools?: () => Promise<{ success: boolean; error?: string }>;
    resize?: (w: number, h: number) => void;
    [key: string]: unknown;
  };
  chat?: {
    openTab?: (url: string) => Promise<{ success: boolean; windowId?: number; error?: string }>;
    focusWindow?: (windowId: number) => Promise<{ success: boolean; error?: string }>;
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

/**
 * Environment type
 */
export type Environment = 'desktop' | 'browser';

const DESKTOP_QUERY_KEY = 'app';
const DESKTOP_QUERY_VALUE = 'desktop';

/**
 * preload.js bridge가 실제로 연결되어 있는지 확인
 */
export const hasKaitDesktopBridge = (): boolean => {
  return (
    typeof window !== 'undefined' && window.kaitDesktop?.isElectron === true
  );
};

const hasDesktopRuntimeQuery = (): boolean => {
  if (typeof window === 'undefined') return false;
  try {
    const params = new URLSearchParams(window.location.search);
    return params.get(DESKTOP_QUERY_KEY) === DESKTOP_QUERY_VALUE;
  } catch {
    return false;
  }
};

/**
 * Electron 런타임 자체인지 확인
 * bridge 주입이 늦어도 desktop query/UA fallback으로 frameless chrome을 안정적으로 유지한다.
 */
export const isElectronRuntime = (): boolean => {
  if (hasKaitDesktopBridge()) return true;
  if (hasDesktopRuntimeQuery()) return true;
  return typeof navigator !== 'undefined' && /electron/i.test(navigator.userAgent || '');
};

/**
 * Electron 환경인지 Confirm
 * bridge 의존 기능은 이 값을 사용한다.
 */
export const isElectron = (): boolean => {
  return hasKaitDesktopBridge();
};

/**
 * 데스크탑 앱 Info 가져오기
 * Electron 환경에서만 사용 가능
 */
export const getAppInfo = async (): Promise<AppInfo | null> => {
  if (!hasKaitDesktopBridge()) {
    return null;
  }
  try {
    return await window.kaitDesktop!.getAppInfo();
  } catch (e) {
    console.error('[Platform] Failed to get app info:', e);
    return null;
  }
};

/**
 * 현재 플랫폼 Info
 */
export const getPlatform = (): string => {
  if (hasKaitDesktopBridge()) {
    return window.kaitDesktop?.platform || 'unknown';
  }
  // 브라우저에서는 navigator.platform 사용
  return typeof navigator !== 'undefined' ? navigator.platform : 'unknown';
};

/**
 * Electron 버전 Info
 */
export const getElectronVersions = (): ElectronVersions | null => {
  if (!hasKaitDesktopBridge()) {
    return null;
  }
  return window.kaitDesktop?.versions || null;
};

/**
 * 현재 실행 환경 문자열
 */
export const getEnvironment = (): Environment => {
  if (isElectronRuntime()) {
    return 'desktop';
  }
  return 'browser';
};

export default {
  hasKaitDesktopBridge,
  isElectron,
  isElectronRuntime,
  getAppInfo,
  getPlatform,
  getElectronVersions,
  getEnvironment,
};

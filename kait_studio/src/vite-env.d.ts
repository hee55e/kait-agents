/// <reference types="vite/client" />

declare module '*.css?raw' {
  const content: string
  export default content
}

interface ImportMetaEnv {
  readonly VITE_API_URL?: string
  readonly VITE_WS_URL?: string
  readonly VITE_APP_TITLE?: string
  readonly VITE_SPLINE_LANDING_URL?: string
  readonly VITE_SPLINE_VIEWER_SRC?: string
  readonly VITE_SPLINE_LANDING_POSTER_URL?: string
  readonly VITE_REACT_SCAN?: string

  readonly VITE_KAIT_DEV_AUTO_LOGIN_ENABLED?: string
  readonly VITE_KAIT_DEV_AUTO_LOGIN_EMAIL?: string
  readonly VITE_KAIT_DEV_AUTO_LOGIN_PASSWORD?: string
  readonly MODE: string
  readonly DEV: boolean
  readonly PROD: boolean
  readonly SSR: boolean
  readonly BASE_URL: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
  readonly glob: <T = unknown>(
    pattern: string | string[],
    options?: {
      eager?: boolean
      import?: string
      query?: string | Record<string, string>
    }
  ) => Record<string, () => Promise<T>>
}

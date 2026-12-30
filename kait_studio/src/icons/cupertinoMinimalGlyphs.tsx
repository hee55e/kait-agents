import { forwardRef, type ReactElement, type SVGProps } from 'react'
import type { LucideIcon } from 'lucide-react'

type CupertinoIconProps = SVGProps<SVGSVGElement> & {
  size?: number | string
  strokeWidth?: number
  absoluteStrokeWidth?: boolean
}

type DrawFactory = () => ReactElement

function createCupertinoIcon(displayName: string, draw: DrawFactory): LucideIcon {
  const Icon = forwardRef<SVGSVGElement, CupertinoIconProps>(function CupertinoMinimalIcon(
    {
      size = 24,
      strokeWidth = 1.9,
      className,
      color = 'currentColor',
      absoluteStrokeWidth: _absoluteStrokeWidth,
      ...rest
    },
    ref
  ) {
    return (
      <svg
        ref={ref}
        xmlns="http://www.w3.org/2000/svg"
        width={size}
        height={size}
        viewBox="0 0 24 24"
        fill="none"
        stroke={color as string}
        strokeWidth={strokeWidth}
        strokeLinecap="round"
        strokeLinejoin="round"
        className={className}
        {...rest}
      >
        {draw()}
      </svg>
    )
  })
  Icon.displayName = displayName
  return Icon as unknown as LucideIcon
}

const CupertinoDashboardIcon = createCupertinoIcon('CupertinoDashboardIcon', () => (
  <>
    <rect x="3.5" y="3.5" width="17" height="17" rx="5" />
    <rect x="7.4" y="7.4" width="3.2" height="3.2" rx="1.1" />
    <rect x="13.4" y="7.4" width="3.2" height="3.2" rx="1.1" />
    <rect x="7.4" y="13.4" width="3.2" height="3.2" rx="1.1" />
    <rect x="13.4" y="13.4" width="3.2" height="3.2" rx="1.1" />
  </>
))

const CupertinoAppWindowIcon = createCupertinoIcon('CupertinoAppWindowIcon', () => (
  <>
    <rect x="3.5" y="4" width="17" height="16" rx="4.5" />
    <path d="M3.5 8.5h17" />
    <circle cx="6.8" cy="6.3" r="0.7" fill="currentColor" stroke="none" />
    <circle cx="9.8" cy="6.3" r="0.7" fill="currentColor" stroke="none" />
    <circle cx="12.8" cy="6.3" r="0.7" fill="currentColor" stroke="none" />
  </>
))

const CupertinoActivityIcon = createCupertinoIcon('CupertinoActivityIcon', () => (
  <path d="M3.5 12h3.2l2.1-4.2 3.7 8.4 2.1-4.2h5.9" />
))

const CupertinoArrowDownAZIcon = createCupertinoIcon('CupertinoArrowDownAZIcon', () => (
  <>
    <path d="M8 5v12" />
    <path d="M5.8 14.8 8 17l2.2-2.2" />
    <path d="M13.5 7h5" />
    <path d="M13.5 11h4" />
    <path d="M13.5 15h3" />
  </>
))

const CupertinoArrowUpZAIcon = createCupertinoIcon('CupertinoArrowUpZAIcon', () => (
  <>
    <path d="M8 19V7" />
    <path d="M5.8 9.2 8 7l2.2 2.2" />
    <path d="M13.5 9h3" />
    <path d="M13.5 13h4" />
    <path d="M13.5 17h5" />
  </>
))

const CupertinoCalendarIcon = createCupertinoIcon('CupertinoCalendarIcon', () => (
  <>
    <rect x="4" y="5.5" width="16" height="14.5" rx="3.2" />
    <path d="M8 3.5v4" />
    <path d="M16 3.5v4" />
    <path d="M4 9.5h16" />
  </>
))

const CupertinoChevronDownIcon = createCupertinoIcon('CupertinoChevronDownIcon', () => (
  <path d="M6.5 9.5 12 14.5l5.5-5" />
))

const CupertinoChevronRightIcon = createCupertinoIcon('CupertinoChevronRightIcon', () => (
  <path d="m9.5 6.5 5 5.5-5 5.5" />
))

const CupertinoClockIcon = createCupertinoIcon('CupertinoClockIcon', () => (
  <>
    <circle cx="12" cy="12" r="8" />
    <path d="M12 8v4.2l3 1.8" />
  </>
))

const CupertinoCpuIcon = createCupertinoIcon('CupertinoCpuIcon', () => (
  <>
    <rect x="7" y="7" width="10" height="10" rx="2.8" />
    <rect x="10" y="10" width="4" height="4" rx="1.2" />
    <path d="M10 3.8v2.2M14 3.8v2.2M10 18v2.2M14 18v2.2" />
    <path d="M3.8 10h2.2M3.8 14h2.2M18 10h2.2M18 14h2.2" />
  </>
))

const CupertinoDownloadIcon = createCupertinoIcon('CupertinoDownloadIcon', () => (
  <>
    <path d="M12 5.2v10.1" />
    <path d="m8.8 12.8 3.2 3.2 3.2-3.2" />
    <path d="M5 18.8h14" />
  </>
))

const CupertinoFilterIcon = createCupertinoIcon('CupertinoFilterIcon', () => (
  <path d="M4.5 6h15l-6 7.1v4.8l-3 1.5v-6.3z" />
))

const CupertinoFlagIcon = createCupertinoIcon('CupertinoFlagIcon', () => (
  <>
    <path d="M6 20V5" />
    <path d="M6 5h10l-1.8 2.8L16 10H6" />
  </>
))

const CupertinoFolderOpenIcon = createCupertinoIcon('CupertinoFolderOpenIcon', () => (
  <>
    <path d="M3.5 9.5h6.2l1.6-2.2h9.2" />
    <path d="M3.5 9.5h17l-1.8 8.2H5.1z" />
  </>
))

const CupertinoGalleryHorizontalIcon = createCupertinoIcon('CupertinoGalleryHorizontalIcon', () => (
  <>
    <rect x="3.5" y="6.5" width="8.6" height="11" rx="2.4" />
    <rect x="11.9" y="6.5" width="8.6" height="11" rx="2.4" />
  </>
))

const CupertinoGitMergeIcon = createCupertinoIcon('CupertinoGitMergeIcon', () => (
  <>
    <circle cx="7" cy="6.5" r="1.6" />
    <circle cx="17" cy="6.5" r="1.6" />
    <circle cx="12" cy="17.2" r="1.8" />
    <path d="M7 8.1v2.2c0 3.2 1.8 5.3 5 6.1" />
    <path d="M17 8.1v2.2c0 3.2-1.8 5.3-5 6.1" />
  </>
))

const CupertinoGlobeIcon = createCupertinoIcon('CupertinoGlobeIcon', () => (
  <>
    <circle cx="12" cy="12" r="8" />
    <path d="M4.5 12h15" />
    <path d="M12 4.2c2.2 2 3.4 4.8 3.4 7.8s-1.2 5.8-3.4 7.8" />
    <path d="M12 4.2c-2.2 2-3.4 4.8-3.4 7.8s1.2 5.8 3.4 7.8" />
  </>
))

const CupertinoHandIcon = createCupertinoIcon('CupertinoHandIcon', () => (
  <>
    <path d="M7.6 12.6V9.5a1.2 1.2 0 1 1 2.4 0v2.8" />
    <path d="M10 12V8.6a1.2 1.2 0 1 1 2.4 0v3.4" />
    <path d="M12.4 12V9.1a1.2 1.2 0 1 1 2.4 0V12" />
    <path d="M14.8 12.7v-1.8a1.2 1.2 0 1 1 2.4 0v2.3" />
    <path d="M7.6 12.6v2.9a3.8 3.8 0 0 0 3.8 3.8h2a3.8 3.8 0 0 0 3.8-3.4l.4-3.1" />
  </>
))

const CupertinoLanguagesIcon = createCupertinoIcon('CupertinoLanguagesIcon', () => (
  <>
    <circle cx="10.5" cy="12" r="6.8" />
    <path d="M3.8 12h13.4" />
    <path d="M10.5 5.2c1.8 1.7 2.8 4.1 2.8 6.8s-1 5.1-2.8 6.8" />
    <path d="M10.5 5.2c-1.8 1.7-2.8 4.1-2.8 6.8s1 5.1 2.8 6.8" />
    <path d="M16.7 7.7h3.5" />
    <path d="M18.4 7.7v7" />
    <path d="M16.7 14.7h3.5" />
  </>
))

const CupertinoLayersIcon = createCupertinoIcon('CupertinoLayersIcon', () => (
  <>
    <path d="m12 4.5-7.2 3.8L12 12l7.2-3.7z" />
    <path d="m4.8 12.2 7.2 3.8 7.2-3.8" />
    <path d="m4.8 15.8 7.2 3.7 7.2-3.7" />
  </>
))

const CupertinoMessageSquareIcon = createCupertinoIcon('CupertinoMessageSquareIcon', () => (
  <>
    <rect x="4.2" y="5" width="15.6" height="11.8" rx="3.5" />
    <path d="m9.2 16.8-2.7 2.2v-2.2" />
  </>
))

const CupertinoMonitorIcon = createCupertinoIcon('CupertinoMonitorIcon', () => (
  <>
    <rect x="4" y="5" width="16" height="11.2" rx="3.2" />
    <path d="M9.5 20h5" />
    <path d="M12 16.2V20" />
  </>
))

const CupertinoPlugIcon = createCupertinoIcon('CupertinoPlugIcon', () => (
  <>
    <path d="M9 4.5v3.3M15 4.5v3.3" />
    <path d="M8 7.8h8v2.5a4 4 0 0 1-4 4h0a4 4 0 0 1-4-4z" />
    <path d="M12 14.3V20" />
  </>
))

const CupertinoPlusIcon = createCupertinoIcon('CupertinoPlusIcon', () => (
  <path d="M12 5v14M5 12h14" />
))

const CupertinoRefreshCwIcon = createCupertinoIcon('CupertinoRefreshCwIcon', () => (
  <>
    <path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3" />
    <path d="M18.8 4.7v4.6h-4.6" />
  </>
))

const CupertinoSearchIcon = createCupertinoIcon('CupertinoSearchIcon', () => (
  <>
    <circle cx="11" cy="11" r="5.2" />
    <path d="m15.2 15.2 4.3 4.3" />
  </>
))

const CupertinoServerIcon = createCupertinoIcon('CupertinoServerIcon', () => (
  <>
    <rect x="4.2" y="4.5" width="15.6" height="6.2" rx="2.2" />
    <rect x="4.2" y="13.3" width="15.6" height="6.2" rx="2.2" />
    <circle cx="8.2" cy="7.6" r="0.8" fill="currentColor" stroke="none" />
    <circle cx="8.2" cy="16.4" r="0.8" fill="currentColor" stroke="none" />
    <path d="M11 7.6h6" />
    <path d="M11 16.4h6" />
  </>
))

const CupertinoSettingsIcon = createCupertinoIcon('CupertinoSettingsIcon', () => (
  <>
    <path d="M4.5 7h15" />
    <circle cx="9" cy="7" r="1.5" fill="currentColor" stroke="none" />
    <path d="M4.5 12h15" />
    <circle cx="15" cy="12" r="1.5" fill="currentColor" stroke="none" />
    <path d="M4.5 17h15" />
    <circle cx="11" cy="17" r="1.5" fill="currentColor" stroke="none" />
  </>
))

const CupertinoSparklesIcon = createCupertinoIcon('CupertinoSparklesIcon', () => (
  <>
    <path d="m12 4.5 1.6 3.9 3.9 1.6-3.9 1.6-1.6 3.9-1.6-3.9-3.9-1.6 3.9-1.6z" />
    <path d="m18.4 5.2.6 1.5 1.5.6-1.5.6-.6 1.5-.6-1.5-1.5-.6 1.5-.6z" />
  </>
))

const CupertinoSplineIcon = createCupertinoIcon('CupertinoSplineIcon', () => (
  <>
    <circle cx="5.2" cy="16.6" r="1.4" />
    <circle cx="12" cy="8" r="1.4" />
    <circle cx="18.8" cy="16.6" r="1.4" />
    <path d="M6.3 15.9c2.2-3.9 4.2-6 5.7-6s3.5 2.1 5.7 6" />
  </>
))

const CupertinoStarIcon = createCupertinoIcon('CupertinoStarIcon', () => (
  <path d="m12 4.2 2.2 4.8 5.3.7-3.9 3.7.9 5.4-4.5-2.5-4.5 2.5.9-5.4-3.9-3.7 5.3-.7z" />
))

const CupertinoTerminalIcon = createCupertinoIcon('CupertinoTerminalIcon', () => (
  <>
    <rect x="3.8" y="4.5" width="16.4" height="15" rx="3.5" />
    <path d="m7.2 9.4 2.8 2.6-2.8 2.6" />
    <path d="M12.2 14.7h4.6" />
  </>
))

const CupertinoUploadIcon = createCupertinoIcon('CupertinoUploadIcon', () => (
  <>
    <path d="M12 18.8V8.7" />
    <path d="m8.8 11.2 3.2-3.2 3.2 3.2" />
    <path d="M5 18.8h14" />
  </>
))

const CupertinoUserIcon = createCupertinoIcon('CupertinoUserIcon', () => (
  <>
    <circle cx="12" cy="8.8" r="3.2" />
    <path d="M5.2 19c1.8-2.8 4.1-4.2 6.8-4.2s5 1.4 6.8 4.2" />
  </>
))

const CupertinoWorkflowIcon = createCupertinoIcon('CupertinoWorkflowIcon', () => (
  <>
    <circle cx="6.5" cy="6.5" r="1.7" />
    <circle cx="17.5" cy="6.5" r="1.7" />
    <circle cx="12" cy="17.2" r="1.9" />
    <path d="M8.2 7.4h7.6" />
    <path d="M8 8.1 11 15" />
    <path d="M16 8.1 13 15" />
  </>
))

const CupertinoWrenchIcon = createCupertinoIcon('CupertinoWrenchIcon', () => (
  <path d="M14.8 5.3a3.1 3.1 0 0 0 3.8 3.8l-6.9 6.9a2.2 2.2 0 1 1-3.1-3.1l6.9-6.9a3.1 3.1 0 0 0-.7-.7z" />
))

const CupertinoXIcon = createCupertinoIcon('CupertinoXIcon', () => (
  <path d="m6.5 6.5 11 11m0-11-11 11" />
))

const CupertinoZapIcon = createCupertinoIcon('CupertinoZapIcon', () => (
  <path d="m13 3.8-6.7 8.8h4.8l-1 7.6 7.6-10.1h-4.8z" />
))

export const CUPERTINO_CUSTOM_GLYPH_COMPONENTS = Object.freeze({
  activity: CupertinoActivityIcon,
  app_window: CupertinoAppWindowIcon,
  arrow_down_az: CupertinoArrowDownAZIcon,
  arrow_up_za: CupertinoArrowUpZAIcon,
  calendar: CupertinoCalendarIcon,
  chevron_down: CupertinoChevronDownIcon,
  chevron_right: CupertinoChevronRightIcon,
  clock: CupertinoClockIcon,
  cpu: CupertinoCpuIcon,
  download: CupertinoDownloadIcon,
  filter: CupertinoFilterIcon,
  flag: CupertinoFlagIcon,
  folder_open: CupertinoFolderOpenIcon,
  gallery_horizontal: CupertinoGalleryHorizontalIcon,
  git_merge: CupertinoGitMergeIcon,
  globe: CupertinoGlobeIcon,
  hand: CupertinoHandIcon,
  languages: CupertinoLanguagesIcon,
  layers: CupertinoLayersIcon,
  layout_dashboard: CupertinoDashboardIcon,
  message_square: CupertinoMessageSquareIcon,
  monitor: CupertinoMonitorIcon,
  plug: CupertinoPlugIcon,
  plus: CupertinoPlusIcon,
  refresh_cw: CupertinoRefreshCwIcon,
  search: CupertinoSearchIcon,
  server: CupertinoServerIcon,
  settings: CupertinoSettingsIcon,
  sparkles: CupertinoSparklesIcon,
  spline: CupertinoSplineIcon,
  star: CupertinoStarIcon,
  terminal: CupertinoTerminalIcon,
  upload: CupertinoUploadIcon,
  user: CupertinoUserIcon,
  workflow: CupertinoWorkflowIcon,
  wrench: CupertinoWrenchIcon,
  x: CupertinoXIcon,
  zap: CupertinoZapIcon,
} as const satisfies Readonly<Record<string, LucideIcon>>)

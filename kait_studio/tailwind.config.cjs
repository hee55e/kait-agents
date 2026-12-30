// Keep complete CSS colors (including translucent texture tokens) authoritative.
// Tailwind 3 cannot parse raw var() colors for slash alpha; resolve it at runtime.
function withSemanticAlpha(colors) {
  return Object.fromEntries(Object.entries(colors).map(([key, value]) => {
    if (typeof value === 'object' && value !== null) {
      return [key, withSemanticAlpha(value)]
    }
    if (typeof value !== 'string' || !value.startsWith('var(')) return [key, value]
    return [key, ({ opacityValue, opacityVariable } = {}) => {
      // Preserve plain utilities, rather than changing their existing opacity contract.
      if (opacityVariable || opacityValue === undefined) return value
      const weight = String(opacityValue).endsWith('%')
        ? opacityValue
        : `calc(${opacityValue} * 100%)`
      return `color-mix(in srgb, ${value} ${weight}, transparent)`
    }]
  }))
}

/** @type {import('tailwindcss').Config} */
// CommonJS lets Tailwind invalidate require.cache on Node 22 ESM-capable runtimes.
module.exports = {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  theme: {
    extend: {
      colors: withSemanticAlpha({
        // CSS 변수 기반 IDE 테마 (tokens.css와 연동)
        // 테마 변경시 tokens.css만 수정하면 됨
        ide: {
          bg: 'var(--bg-primary)',
          sidebar: 'var(--bg-secondary)',
          panel: 'var(--bg-tertiary)',
          elevated: 'var(--bg-elevated)',
          // `surface` is referenced across the app (bg-ide-surface, hover:bg-ide-surface,
          // bg-ide-surface/40, from-ide-surface, ...) but was never defined here, so those
          // utilities emitted no CSS and rendered transparent. Alias to the elevated surface.
          surface: 'var(--bg-elevated)',
          border: 'var(--border-default)',
          text: 'var(--text-primary)',
          muted: 'var(--text-muted)',
          accent: 'var(--accent-primary)',
          success: 'var(--accent-success)',
          warning: 'var(--accent-warning)',
          error: 'var(--accent-error)',
          hover: 'var(--bg-hover)',
          active: 'var(--bg-active)',
          // UI Controls (Inputs, Toggles)
          control: {
            bg: 'var(--control-bg)',
            border: 'var(--control-border)',
            hover: 'var(--control-bg-hover)',
            'border-hover': 'var(--control-border-hover)',
            active: 'var(--control-bg-active)',
            'border-active': 'var(--control-border-active)',
            checked: {
              bg: 'var(--control-check-bg)',
              border: 'var(--control-check-border)',
              fg: 'var(--control-check-fg)',
              soft: {
                bg: 'var(--control-check-soft-bg)',
                border: 'var(--control-check-soft-border)',
                fg: 'var(--control-check-soft-fg)',
              },
            },
          },
        },
        // Semantic Node Colors
        node: {
          llm: 'var(--node-llm)',
          tool: 'var(--node-tool)',
          'tool-inline': 'var(--node-tool-inline)',
          processor: 'var(--node-processor)',
          api: 'var(--node-api)',
        },
        // Amber Color Palette - Tailwind 기본값 사용 (opacity modifier 지원)
        // CSS 변수 대신 기본값 사용해야 bg-amber-500/50 같은 opacity가 작동함
        // Slate Color Palette
        slate: {
          50: 'var(--color-slate-50)',
          100: 'var(--color-slate-100)',
          200: 'var(--color-slate-200)',
          300: 'var(--color-slate-300)',
          DEFAULT: 'var(--color-slate)',
          400: 'var(--color-slate-400)',
          500: 'var(--color-slate-500)',
          600: 'var(--color-slate-600)',
          700: 'var(--color-slate-700)',
          800: 'var(--color-slate-800)',
          900: 'var(--color-slate-900)',
        },
        // Semantic Edge Colors
        edge: {
          linear: 'var(--edge-linear)',
          conditional: 'var(--edge-conditional)',
          'conditional-default': 'var(--edge-conditional-default)',
          parallel: 'var(--edge-parallel)',
          selective: 'var(--edge-selective)',
          cyclic: 'var(--edge-cyclic)',
        },
        // Category Colors
        category: {
          ai: 'var(--category-ai)',
          processor: 'var(--category-processor)',
          'tool-custom': 'var(--category-tool-custom)',
          'tool-system': 'var(--category-tool-system)',
          filter: 'var(--category-filter)',
          trigger: 'var(--category-trigger)',
        },
      }),
      borderColor: {
        DEFAULT: 'var(--border-default)',
      },
      fontFamily: {
        sans: ['var(--font-sans)'],
        mono: ['var(--font-mono)'],
      },
      fontSize: {
        '3xs': 'var(--text-3xs)',  // 9px
        '2xs': 'var(--text-2xs)',  // 10px
        'xs': 'var(--text-xs)',    // 12px
        'sm': 'var(--text-sm)',    // 14px
        'base': 'var(--text-base)', // 16px
        'lg': 'var(--text-lg)',    // 18px
        'xl': 'var(--text-xl)',    // 20px
        '2xl': 'var(--text-2xl)',  // 24px
      },
      // 일관된 간격 시스템
      spacing: {
        '4.5': '1.125rem',
        '13': '3.25rem',
        '15': '3.75rem',
      },
      // 일관된 border-radius
      borderRadius: {
        'sm': '0.25rem',
        'DEFAULT': '0.375rem',
        'md': '0.5rem',
        'lg': '0.625rem',
        'xl': '0.75rem',
        '2xl': '1rem',
        // Semantic Radius
        'card': 'var(--radius-card)',
        'modal': 'var(--radius-modal)',
        'button': 'var(--radius-button)',
        'input': 'var(--radius-input)',
        'panel': 'var(--radius-panel)',
      },
      // 트랜지션 - CSS 변수 기반
      transitionDuration: {
        'fast': 'var(--duration-fast)',     // 100ms
        'normal': 'var(--duration-normal)', // 150ms
        'slow': 'var(--duration-slow)',     // 200ms
        '100': '100ms',
        '150': '150ms',
        '200': '200ms',
      },
      // 애니메이션: tokens.css (@keyframes)와 utilities.css (.animate-*)에서 정의
      // CSS 변수 기반 easing 함수 사용을 위해 여기서는 정의하지 않음
      // 일관된 z-index 스케일 (layout.css 토큰과 SSOT 동기화)
      zIndex: {
        'base': 'var(--z-base)',
        'dropdown': 'var(--z-dropdown)',
        'header': 'var(--z-header)',
        'sticky': 'var(--z-sticky)',
        'overlay': 'var(--z-overlay)',
        'popover': 'var(--z-popover)',
        'menu': 'var(--z-menu)',
        'backdrop': 'var(--z-backdrop)',
        'modal': 'var(--z-modal)',
        'tooltip': 'var(--z-tooltip)',
        'portal-backdrop': 'var(--z-portal-backdrop)',
        'portal': 'var(--z-portal)',
        'drag': 'var(--z-drag)',
        'toast': 'var(--z-toast)',
        'max': 'var(--z-max)',
      },
    },
  },
  plugins: [],
}

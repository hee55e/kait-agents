/**
 * Preview HTML Builders
 *
 * Main builder functions for generating preview HTML
 */

import type { PreviewOptions, InfoPreviewOptions, SimpleReactPreviewOptions } from './types'
import { CONSOLE_CAPTURE_SCRIPT, PREVIEW_EARLY_CONSOLE_FILTER_SCRIPT } from './consoleCapture'
import { getCdnScripts, TAILWIND_BROWSER_CDN_URL } from './cdnScripts'
import { FALLBACK_DEFINITIONS } from './fallbacks'
import { extractComponentNames, getPreferredComponentNames } from './codeClean'

function buildComponentExposureCode(names: string[]): string {
  return names
    .map((name) => `try { if (typeof ${name} !== 'undefined' && typeof ${name} === 'function') window.${name} = ${name}; } catch(e) {}`)
    .join('\n')
}

function buildReactRuntimePrelude(): string {
  return `// React hooks and utilities
const { useState, useEffect, useCallback, useMemo, useRef, useContext, useReducer, useLayoutEffect, useImperativeHandle, forwardRef, memo: reactMemo, lazy, Suspense, Fragment, createContext } = React;

// clsx utility
function clsx(...args) { return args.filter(Boolean).join(' '); }
const cn = clsx;

// THREE.js support
const THREE = window.THREE || {};

// Zustand create
const create = window.create || window.zustandCreate;

// Motion support
const motion = window.motion;
const AnimatePresence = window.AnimatePresence;

// Dynamic icon factory for undefined components
function createDynamicIcon(name) {
  return function DynamicIcon(props) {
    const { size = 24, color = 'currentColor', className = '', ...rest } = props || {};
    return React.createElement('svg', {
      width: size, height: size, viewBox: '0 0 24 24', fill: 'none',
      stroke: color, strokeWidth: 2, strokeLinecap: 'round', strokeLinejoin: 'round',
      className: className, title: name, ...rest
    },
      React.createElement('circle', { cx: 12, cy: 12, r: 10 }),
      React.createElement('text', { x: 12, y: 16, textAnchor: 'middle', fontSize: 8, fill: color, stroke: 'none' }, name.slice(0, 2).toUpperCase())
    );
  };
}

window.addEventListener('error', function(event) {
  const message = typeof event?.message === 'string' ? event.message : '';
  if (!message.includes('is not defined')) return;
  const match = message.match(/([A-Z][a-zA-Z0-9]*) is not defined/);
  if (match && !window[match[1]]) {
    window[match[1]] = createDynamicIcon(match[1]);
  }
});
`
}

function buildReactAutoRenderScript(componentNames: string[]): string {
  return `// ========== Render ==========
try {
  const container = document.getElementById('root');
  const root = ReactDOM.createRoot(container);

  const componentNames = ${JSON.stringify(componentNames)};
  let foundComponent = null;
  let foundName = null;

  for (const name of componentNames) {
    if (typeof window[name] === 'function') {
      const fn = window[name];
      const fnStr = fn.toString();
      if (!fnStr.includes('IconPlaceholder') && !fnStr.includes('DynamicIcon')) {
        foundComponent = fn;
        foundName = name;
        break;
      }
    }
  }

  if (!foundComponent) {
    const commonNames = ['App', 'Component', 'Main', 'Dashboard', 'Page', 'Root'];
    for (const name of commonNames) {
      if (typeof window[name] === 'function') {
        const fn = window[name];
        const fnStr = fn.toString();
        if (!fnStr.includes('IconPlaceholder') && !fnStr.includes('DynamicIcon')) {
          foundComponent = fn;
          foundName = name;
          break;
        }
      }
    }
  }

  if (foundComponent) {
    console.log('[Preview] Rendering:', foundName);
    class PreviewErrorBoundary extends React.Component {
      constructor(props) {
        super(props);
        this.state = { hasError: false, error: null };
      }
      static getDerivedStateFromError(error) {
        return { hasError: true, error };
      }
      componentDidCatch(error, errorInfo) {
        console.error('[Preview] Runtime error:', error, errorInfo);
      }
      render() {
        if (this.state.hasError) {
          return React.createElement(
            'div',
            {
              style: {
                padding: 20,
                color: '#ef4444',
                fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
                whiteSpace: 'pre-wrap',
              },
            },
            'Runtime Error: ' + (this.state.error?.message || 'Unknown')
          );
        }
        return this.props.children;
      }
    }

    root.render(
      React.createElement(
        PreviewErrorBoundary,
        null,
        React.createElement(foundComponent)
      )
    );
  } else {
    const allFns = Object.keys(window).filter(k => typeof window[k] === 'function' && /^[A-Z]/.test(k));
    console.warn('[Preview] No component found. Available:', allFns.slice(0, 20));
    document.getElementById('root').innerHTML = '<div style="padding:20px;color:#666;">No React component found to render</div>';
  }
} catch (e) {
  console.error('[Preview] Render error:', e);
  document.getElementById('root').innerHTML = '<div style="color:red;padding:20px;white-space:pre-wrap;">Render Error: ' + e.message + '</div>';
}
`
}

/**
 * Build React preview HTML with all necessary libraries and code
 */
export function buildReactPreviewHtml(options: PreviewOptions): string {
  const { code, styles = '', baseUrl = '', libraries = {}, title = 'Preview' } = options

  const cdnScripts = getCdnScripts({
    react: true,
    tailwind: libraries.tailwind !== false,
    lucide: libraries.lucide !== false,
    recharts: libraries.recharts,
    framerMotion: libraries.framerMotion,
    threeJs: libraries.threeJs,
    zustand: libraries.zustand,
  }, { includeBabel: true })

  const exposureNames = extractComponentNames(code)
  const componentNames = getPreferredComponentNames(code)
  const baseTag = baseUrl ? `<base href="${baseUrl}">` : ''
  const exposureCode = buildComponentExposureCode(exposureNames)

  return `<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>${title}</title>
  ${baseTag}
  ${PREVIEW_EARLY_CONSOLE_FILTER_SCRIPT}
  ${cdnScripts}
  ${FALLBACK_DEFINITIONS}
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: #ffffff; }
    #root { min-height: 100vh; }
    ${styles}
  </style>
  ${CONSOLE_CAPTURE_SCRIPT}
</head>
<body>
  <div id="root"></div>
  <script type="text/babel" data-presets="react,typescript">
${buildReactRuntimePrelude()}

// ========== Component Code ==========
${code}

// ========== Auto-expose components ==========
${exposureCode}

${buildReactAutoRenderScript(componentNames)}
  </script>
</body>
</html>`
}

/**
 * Build React preview HTML for already-transpiled runtime code.
 * This avoids in-browser Babel for self-contained artifacts.
 */
export function buildSimpleReactPreviewHtml(options: SimpleReactPreviewOptions): string {
  const { runtimeCode, componentNames, autoRender = true, styles = '', baseUrl = '', title = 'Preview' } = options
  const cdnScripts = getCdnScripts({
    react: true,
    tailwind: true,
    lucide: true,
    recharts: true,
    framerMotion: true,
    threeJs: true,
    zustand: true,
  }, { includeBabel: false })
  const baseTag = baseUrl ? `<base href="${baseUrl}">` : ''
  const exposureCode = buildComponentExposureCode(componentNames)

  return `<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>${title}</title>
  ${baseTag}
  ${PREVIEW_EARLY_CONSOLE_FILTER_SCRIPT}
  ${cdnScripts}
  ${FALLBACK_DEFINITIONS}
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: #ffffff; }
    #root { min-height: 100vh; }
    ${styles}
  </style>
  ${CONSOLE_CAPTURE_SCRIPT}
</head>
<body>
  <div id="root"></div>
  <script>
${buildReactRuntimePrelude()}

// ========== Transpiled Component Code ==========
${runtimeCode}

// ========== Auto-expose components ==========
${exposureCode}

${autoRender ? buildReactAutoRenderScript(componentNames) : ''}
  </script>
</body>
</html>`
}

function injectHtmlHeadContent(document: string, injection: string): string {
  if (!injection) return document

  const headOpenMatch = document.match(/<head(?:\s[^>]*)?>/i)
  if (headOpenMatch?.index !== undefined) {
    const insertAt = headOpenMatch.index + headOpenMatch[0].length
    return `${document.slice(0, insertAt)}\n${injection}${document.slice(insertAt)}`
  }

  const htmlOpenMatch = document.match(/<html(?:\s[^>]*)?>/i)
  if (htmlOpenMatch?.index !== undefined) {
    const insertAt = htmlOpenMatch.index + htmlOpenMatch[0].length
    return `${document.slice(0, insertAt)}<head>${injection}</head>${document.slice(insertAt)}`
  }

  return `<!DOCTYPE html><html><head>${injection}</head><body>${document}</body></html>`
}

/**
 * Build a style-neutral HTML preview.
 *
 * Preserves the author's document and CSS while adding only sandbox runtime
 * plumbing. No framework, font, reset, layout, spacing, or theme CSS is added.
 */
export function buildUnstyledHtmlPreviewHtml(content: string, baseUrl = ''): string {
  const source = content || ''
  const isDocument = /<!doctype\s+html|<html(?:\s|>)/i.test(source)
  let document = isDocument
    ? source
    : `<!DOCTYPE html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"></head><body>${source}</body></html>`

  const injections: string[] = []
  if (baseUrl && !/<base(?:\s|>)/i.test(document)) {
    injections.push(`<base href="${baseUrl}">`)
  }
  // Keep visualize truly author-owned: console mirroring copies page strings and
  // errors into the parent tool UI, which is unnecessary for an inline visual and
  // can leak user-authored data outside the opaque sandbox. The shared renderer
  // still adds its scoped navigation guard later.

  if (injections.length > 0) {
    document = injectHtmlHeadContent(document, injections.join('\n'))
  }
  return document
}
/**
 * Build simple HTML preview (no React)
 * Includes Tailwind CSS for consistent styling with React artifacts
 * @param content - HTML content to render
 * @param styles - Optional CSS styles
 * @param baseUrl - Optional base URL for resolving relative paths (e.g., /files/...)
 */
export function buildHtmlPreviewHtml(content: string, styles = '', baseUrl = ''): string {
  // Add <base> tag if baseUrl is provided (needed for srcdoc iframe to resolve relative URLs)
  const baseTag = baseUrl ? `<base href="${baseUrl}">` : ''

  return `<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  ${baseTag}
  ${PREVIEW_EARLY_CONSOLE_FILTER_SCRIPT}
  <!-- Tailwind CSS for consistent styling with React artifacts -->
  <script src="${TAILWIND_BROWSER_CDN_URL}"></script>
  <!-- Google Fonts for modern typography -->
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&display=swap" rel="stylesheet">
  <style>
    * { box-sizing: border-box; }
    html, body { margin: 0; padding: 0; }
    body {
      font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
      background: #ffffff;
      color: #1a1a1a;
      min-height: 100vh;
      line-height: 1.5;
    }
    /* Default content container if no specific styles */
    body > :first-child:last-child:not(div):not(main):not(section):not(article) {
      padding: 16px;
    }
    /* Preserve native HTML element spacing when Tailwind resets it */
    h1, h2, h3, h4, h5, h6 { font-weight: 600; }
    p { margin-bottom: 1em; }
    ul, ol { padding-left: 1.5em; margin-bottom: 1em; }
    li { margin-bottom: 0.25em; }
    a { color: #3b82f6; text-decoration: underline; }
    a:hover { color: #2563eb; }
    img { max-width: 100%; height: auto; }
    table { border-collapse: collapse; width: 100%; margin-bottom: 1em; }
    th, td { border: 1px solid #e5e7eb; padding: 0.5em 0.75em; text-align: left; }
    th { background: #f9fafb; font-weight: 600; }
    pre, code { font-family: 'JetBrains Mono', 'Fira Code', Consolas, monospace; }
    code { background: transparent; padding: 0; border-radius: 0; font-size: 0.875em; color: #2563eb; }
    pre { background: #1f2937; color: #f9fafb; padding: 1em; border-radius: 0.5em; overflow-x: auto; margin-bottom: 1em; }
    pre code { background: transparent; padding: 0; font-size: 0.875em; }
    blockquote { border-left: 4px solid #3b82f6; padding-left: 1em; margin: 1em 0; color: #6b7280; font-style: italic; }
    hr { border: none; border-top: 1px solid #e5e7eb; margin: 2em 0; }
    ${styles}
  </style>
  ${CONSOLE_CAPTURE_SCRIPT}
</head>
<body>
${content}
</body>
</html>`
}

/**
 * Build SVG preview
 */
export function buildSvgPreviewHtml(svg: string): string {
  return `<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  <style>
    body { display: flex; justify-content: center; align-items: center; min-height: 100vh; margin: 0; background: #1e1e1e; }
    svg { max-width: 100%; max-height: 100vh; }
  </style>
</head>
<body>
${svg}
</body>
</html>`
}

/**
 * Build Mermaid diagram preview
 */
export function buildMermaidPreviewHtml(
  content: string,
  options: {
    theme?: 'light' | 'dark' | 'auto'
    background?: 'transparent' | 'light' | 'dark'
  } = {}
): string {
  const theme = options.theme || 'auto'
  const background = options.background || 'transparent'
  const backgroundColor =
    background === 'transparent' ? 'transparent' : (background === 'dark' ? '#0f1115' : '#ffffff')
  const baseTextColor = theme === 'dark' ? '#e5e7eb' : (theme === 'light' ? '#111827' : 'inherit')
  const themeResolverScript =
    theme === 'auto'
      ? "(window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'default')"
      : (theme === 'dark' ? "'dark'" : "'default'")

  return `<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  <script src="https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.min.js"></script>
  <style>
    body {
      display: flex;
      justify-content: center;
      align-items: center;
      min-height: 100vh;
      margin: 0;
      padding: 20px;
      background: ${backgroundColor};
      color: ${baseTextColor};
    }
    .mermaid { max-width: 100%; width: 100%; }
  </style>
</head>
<body>
  <pre class="mermaid">
${content}
  </pre>
  <script>
    const __kaitMermaidTheme = ${themeResolverScript};
    mermaid.initialize({ startOnLoad: true, theme: __kaitMermaidTheme });
  </script>
</body>
</html>`
}

/**
 * Build Markdown preview
 */
export function buildMarkdownPreviewHtml(md: string): string {
  const html = md
    .replace(/^### (.*$)/gm, '<h3>$1</h3>')
    .replace(/^## (.*$)/gm, '<h2>$1</h2>')
    .replace(/^# (.*$)/gm, '<h1>$1</h1>')
    .replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>')
    .replace(/\*(.*?)\*/g, '<em>$1</em>')
    .replace(/```[\s\S]*?```/g, (m) => `<pre><code>${m.slice(3, -3)}</code></pre>`)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\n\n/g, '</p><p>')

  return `<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  <style>
    body { font-family: system-ui; padding: 2rem; max-width: 800px; margin: 0 auto; line-height: 1.6; }
    h1, h2, h3 { margin-top: 1.5em; }
    code { background: transparent; padding: 0; border-radius: 0; color: #2563eb; }
    pre { background: #f4f4f4; padding: 1em; border-radius: 5px; overflow-x: auto; }
    pre code { background: none; padding: 0; }
  </style>
</head>
<body><p>${html}</p></body>
</html>`
}

/**
 * Build info/placeholder preview
 */
export function buildInfoPreviewHtml(options: InfoPreviewOptions): string
export function buildInfoPreviewHtml(title: string, subtitle: string, details?: string): string
export function buildInfoPreviewHtml(
  titleOrOptions: string | InfoPreviewOptions,
  subtitle?: string,
  details?: string
): string {
  // Handle both function signatures
  let title: string
  let sub: string
  let det: string | undefined

  if (typeof titleOrOptions === 'object') {
    title = titleOrOptions.title
    sub = titleOrOptions.subtitle
    det = titleOrOptions.details
  } else {
    title = titleOrOptions
    sub = subtitle!
    det = details
  }

  return `<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  <style>
    body {
      font-family: system-ui;
      background: linear-gradient(135deg, #1a1a2e 0%, #16213e 100%);
      color: #eee;
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      margin: 0;
    }
    .container { text-align: center; padding: 2rem; }
    h1 { font-size: 1.5rem; margin-bottom: 0.5rem; }
    .badge { display: inline-block; padding: 0.25rem 0.75rem; background: rgba(99,102,241,0.2); color: #818cf8; border-radius: 9999px; font-size: 0.75rem; }
    .info { color: #94a3b8; margin-top: 1rem; }
  </style>
</head>
<body>
  <div class="container">
    <h1>${title}</h1>
    <span class="badge">${sub}</span>
    ${det ? `<p class="info">${det}</p>` : ''}
  </div>
</body>
</html>`
}

/**
 * Build unsupported project preview with explanation
 */
export function buildUnsupportedPreviewHtml(
  projectName: string,
  reason: string,
  details: string
): string {
  return `<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: system-ui, -apple-system, sans-serif;
      background: linear-gradient(135deg, #1e1e2e 0%, #2d2d3f 100%);
      color: #e2e8f0;
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 2rem;
    }
    .container {
      max-width: 500px;
      text-align: center;
    }
    .icon {
      font-size: 4rem;
      margin-bottom: 1.5rem;
      opacity: 0.8;
    }
    h1 {
      font-size: 1.5rem;
      font-weight: 600;
      margin-bottom: 0.5rem;
      color: #f1f5f9;
    }
    .badge {
      display: inline-block;
      padding: 0.25rem 0.75rem;
      background: rgba(234,179,8,0.2);
      color: #fcd34d;
      border-radius: 9999px;
      font-size: 0.75rem;
      margin: 0.75rem 0;
    }
    .description {
      color: #94a3b8;
      line-height: 1.6;
      margin: 1rem 0;
    }
    .tip {
      background: rgba(99,102,241,0.1);
      border: 1px solid rgba(99,102,241,0.2);
      border-radius: 8px;
      padding: 1rem;
      margin-top: 1.5rem;
      font-size: 0.875rem;
      color: #a5b4fc;
    }
    .tip-title {
      font-weight: 600;
      margin-bottom: 0.5rem;
    }
  </style>
</head>
<body>
  <div class="container">
    <div class="icon">⚠️</div>
    <h1>${projectName}</h1>
    <span class="badge">${reason}</span>
    <p class="description">${details}</p>
    <div class="tip">
      <div class="tip-title">💡 Tip</div>
      Use the <strong>Code</strong> tab to browse and view the source files, or run this project locally with your development server.
    </div>
  </div>
</body>
</html>`
}

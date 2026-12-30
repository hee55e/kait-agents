/**
 * Console Capture Script
 *
 * Captures console logs, warnings, and errors from iframe
 * and forwards them to parent window via postMessage
 */

const PREVIEW_IGNORED_WARNING_SNIPPETS = [
  'You are using the in-browser Babel transformer.',
  'cdn.tailwindcss.com should not be used in production.',
  'Scripts "build/three.js" and "build/three.min.js" are deprecated with r150+',
]

export const PREVIEW_EARLY_CONSOLE_FILTER_SCRIPT = `
<script>
  (function () {
    const IGNORED_WARNING_SNIPPETS = ${JSON.stringify(PREVIEW_IGNORED_WARNING_SNIPPETS)};
    const originalWarn = console.warn.bind(console);

    function stringifyConsoleArgs(args) {
      return args
        .map((value) => {
          if (typeof value === 'string') return value;
          try {
            return JSON.stringify(value, null, 2);
          } catch (error) {
            return String(value);
          }
        })
        .join(' ');
    }

    console.warn = function (...args) {
      const message = stringifyConsoleArgs(args);
      if (IGNORED_WARNING_SNIPPETS.some((snippet) => message.includes(snippet))) {
        return;
      }
      originalWarn(...args);
    };
  })();
</script>
`

export const CONSOLE_CAPTURE_SCRIPT = `
<script>
  (function () {
    const IGNORED_WARNING_SNIPPETS = ${JSON.stringify(PREVIEW_IGNORED_WARNING_SNIPPETS)};

    function shouldIgnoreConsoleMessage(level, message) {
      return level === 'warn' && IGNORED_WARNING_SNIPPETS.some((snippet) => message.includes(snippet));
    }

    // === Storage Polyfill for Sandbox ===
    try {
      localStorage.getItem('__test__');
    } catch (e) {
      class MemoryStorage {
        constructor() { this.store = {}; }
        getItem(key) { return this.store[key] || null; }
        setItem(key, value) { this.store[key] = String(value); }
        removeItem(key) { delete this.store[key]; }
        clear() { this.store = {}; }
        get length() { return Object.keys(this.store).length; }
        key(n) { return Object.keys(this.store)[n]; }
      }
      Object.defineProperty(window, 'localStorage', { value: new MemoryStorage() });
      Object.defineProperty(window, 'sessionStorage', { value: new MemoryStorage() });
    }

    // === Console Capture ===
    const orig = { log: console.log, warn: console.warn, error: console.error, info: console.info };
    const captureVerboseLogs = window.__PREVIEW_CAPTURE_LOGS__ === true;
    ['log', 'warn', 'error', 'info'].forEach(level => {
      console[level] = function (...args) {
        const message = args.map(a => typeof a === 'object' ? JSON.stringify(a, null, 2) : String(a)).join(' ');
        if (shouldIgnoreConsoleMessage(level, message)) return;
        orig[level].apply(console, args);
        try {
          if (!captureVerboseLogs && level !== 'warn' && level !== 'error') return;
          window.parent.postMessage({
            type: 'artifact-console',
            level,
            message,
            timestamp: Date.now()
          }, '*');
        } catch (e) { }
      };
    });
    window.onerror = function (msg, url, line, col, err) {
      window.parent.postMessage({
        type: 'artifact-console',
        level: 'error',
        message: msg + ' (line ' + line + ')' + (err?.stack ? '\\n' + err.stack : ''),
        timestamp: Date.now()
      }, '*');
    };
    window.onunhandledrejection = function (e) {
      window.parent.postMessage({
        type: 'artifact-console',
        level: 'error',
        message: 'Unhandled Promise rejection: ' + (e.reason?.message || e.reason || 'Unknown'),
        timestamp: Date.now()
      }, '*');
    };
  })();
</script>
`

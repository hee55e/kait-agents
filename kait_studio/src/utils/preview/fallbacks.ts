/**
 * Fallback Definitions
 *
 * Provides fallback components for libraries that may not load
 * Ensures the preview doesn't break when CDN is unavailable
 */

export const FALLBACK_DEFINITIONS = `
<script>
(function() {
  // Fallback chart factory
  const createFallbackChart = (name) => {
    return function FallbackChart(props) {
      const { children, ...rest } = props || {};
      return React.createElement('div', {
        style: { padding: '20px', background: '#f5f5f5', borderRadius: '8px', textAlign: 'center', color: '#666', width: '100%', height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', minHeight: '200px' }
      }, name + ' (loading...)');
    };
  };

  // Container fallback
  const createContainerFallback = (name) => {
    return function Container(props) {
      const { children, width, height, ...rest } = props || {};
      return React.createElement('div', {
        style: { width: width || '100%', height: height || '100%', minHeight: '200px' }
      }, children);
    };
  };

  // Define Recharts fallbacks if not loaded
  if (!window.__rechartsReady) {
    window.ResponsiveContainer = createContainerFallback('ResponsiveContainer');
    ['LineChart', 'BarChart', 'AreaChart', 'PieChart', 'ComposedChart', 'RadarChart', 'Treemap', 'FunnelChart', 'ScatterChart', 'RadialBarChart'].forEach(name => {
      window[name] = createFallbackChart(name);
    });
    ['Line', 'Bar', 'Area', 'Pie', 'Cell', 'XAxis', 'YAxis', 'ZAxis', 'CartesianGrid', 'Tooltip', 'Legend', 'Scatter', 'Radar', 'PolarGrid', 'PolarAngleAxis', 'PolarRadiusAxis', 'ReferenceLine', 'ReferenceArea', 'ReferenceDot', 'Brush', 'Funnel', 'LabelList', 'RadialBar'].forEach(name => {
      window[name] = function(props) { return null; };
    });
  }

  // Lucide icon placeholder factory
  const createIconComponent = (name) => {
    return function IconPlaceholder(props) {
      const { size = 24, color = 'currentColor', className = '', ...rest } = props || {};
      return React.createElement('svg', {
        width: size, height: size, viewBox: '0 0 24 24', fill: 'none',
        stroke: color, strokeWidth: 2, strokeLinecap: 'round', strokeLinejoin: 'round',
        className: className, ...rest
      }, React.createElement('rect', { x: 3, y: 3, width: 18, height: 18, rx: 2 }),
         React.createElement('text', { x: 12, y: 16, textAnchor: 'middle', fontSize: 8, fill: color, stroke: 'none' }, name.slice(0,2).toUpperCase())
      );
    };
  };

  // Common icon names
  const iconNames = [
    'LayoutDashboard', 'BarChart3', 'CheckCircle2', 'Clock', 'Users', 'Settings',
    'Home', 'Search', 'Menu', 'X', 'Plus', 'PlusCircle', 'Minus', 'MinusCircle', 'Edit', 'Edit2', 'Trash', 'Trash2', 'Save',
    'Download', 'Upload', 'Share', 'Copy', 'Check', 'AlertCircle', 'Info', 'Pencil',
    'ChevronLeft', 'ChevronRight', 'ChevronUp', 'ChevronDown', 'ArrowLeft',
    'ArrowRight', 'ArrowUp', 'ArrowDown', 'Mail', 'Phone', 'Calendar', 'Star',
    'Heart', 'Eye', 'EyeOff', 'Lock', 'Unlock', 'User', 'LogOut', 'LogIn',
    'Folder', 'FolderOpen', 'File', 'FileText', 'FileCode', 'Image', 'Video', 'Music', 'Link', 'Globe',
    'Send', 'MessageCircle', 'Bell', 'Filter', 'Refresh', 'RefreshCw', 'MoreHorizontal',
    'MoreVertical', 'Zap', 'TrendingUp', 'TrendingDown', 'Activity', 'Target',
    'Award', 'Gift', 'ShoppingCart', 'CreditCard', 'DollarSign', 'Percent',
    'Building', 'Briefcase', 'PieChart', 'LineChart', 'BarChart', 'Layers',
    'Grid', 'List', 'Table', 'Layout', 'Sidebar', 'Terminal', 'Code', 'Database',
    'Server', 'Cloud', 'Wifi', 'Battery', 'Power', 'Sun', 'Moon',
    'Play', 'Pause', 'Square', 'Circle', 'Triangle', 'Hexagon',
    'Inbox', 'Archive', 'Flag', 'Tag', 'Bookmark', 'Pin',
    'MapPin', 'Navigation', 'Compass', 'Map', 'Maximize', 'Minimize', 'Maximize2', 'Minimize2',
    'RotateCcw', 'RotateCw', 'Loader', 'Loader2',
    'AlertTriangle', 'XCircle', 'CheckCircle', 'HelpCircle',
    'ThumbsUp', 'ThumbsDown', 'Smile', 'Frown', 'Meh', 'Coffee', 'Sparkles',
    'Package', 'Box', 'Truck', 'Rocket', 'Flame', 'Droplet',
    'Wallet', 'Receipt', 'Calculator', 'Printer', 'Monitor', 'Smartphone',
    'Tablet', 'Headphones', 'Speaker', 'Camera', 'Mic', 'MicOff',
    'Volume', 'VolumeX', 'Volume1', 'Volume2', 'Scissors', 'Paperclip',
    'AtSign', 'Hash', 'Code2', 'GitBranch', 'GitCommit', 'GitMerge', 'GitPullRequest',
    'ExternalLink', 'Workflow', 'Network', 'Boxes', 'Key', 'Shield', 'ShieldCheck'
  ];

  const RESERVED_GLOBALS = new Set([
    'Map', 'Set', 'WeakMap', 'WeakSet', 'Array', 'Object', 'Function', 'Number',
    'String', 'Boolean', 'Symbol', 'Date', 'RegExp', 'Error', 'Promise', 'Proxy',
    'Image', 'Audio', 'Video', 'Option', 'Text', 'Comment', 'Node', 'Element',
    'Document', 'Window', 'URL', 'Event', 'File', 'Blob', 'JSON', 'Math', 'Reflect'
  ]);

  if (!window.__lucideReady) {
    iconNames.forEach(name => {
      if (!RESERVED_GLOBALS.has(name)) {
        window[name] = createIconComponent(name);
      }
    });
  }

  // Framer Motion fallback
  if (!window.__framerMotionReady && !window.motion) {
    const createMotionComponent = (tag) => {
      return function MotionFallback(props) {
        const { initial, animate, exit, transition, whileHover, whileTap, whileInView, variants, ...rest } = props || {};
        return React.createElement(tag, rest);
      };
    };
    window.motion = new Proxy({}, {
      get: (target, prop) => typeof prop === 'string' ? createMotionComponent(prop) : undefined
    });
    window.AnimatePresence = function AnimatePresenceFallback({ children }) { return children; };
  }

  // Zustand fallback
  if (!window.create) {
    window.create = (fn) => {
      let state = {};
      const setState = (partial) => { state = {...state, ...(typeof partial === 'function' ? partial(state) : partial)}; };
      const getState = () => state;
      state = fn(setState, getState, { setState, getState });
      return (selector) => selector ? selector(state) : state;
    };
  }

  // THREE fallback
  if (!window.THREE) {
    window.THREE = {};
  }

  window.__fallbacksReady = true;
})();
</script>
`

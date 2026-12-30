/**
 * CDN Scripts
 *
 * External library loading via CDN for browser preview
 * Each library includes initialization to expose globals
 */

export const TAILWIND_BROWSER_CDN_URL = 'https://cdn.jsdelivr.net/npm/@tailwindcss/browser@4'

export const CDN_SCRIPTS = {
  reactCore: `
  <script src="https://unpkg.com/react@18/umd/react.production.min.js"></script>
  <script src="https://unpkg.com/react-dom@18/umd/react-dom.production.min.js"></script>
  <script src="https://unpkg.com/prop-types@15/prop-types.min.js"></script>`,

  babelStandalone: `
  <script src="https://unpkg.com/@babel/standalone/babel.min.js"></script>`,

  tailwind: `
  <script src="${TAILWIND_BROWSER_CDN_URL}"></script>`,

  lucide: `
  <script src="https://unpkg.com/lucide@latest/dist/umd/lucide.min.js"></script>
  <script>
    if (window.lucide && window.lucide.icons) {
      function toPascalCase(str) {
        return str.split('-').map(part => part.charAt(0).toUpperCase() + part.slice(1)).join('');
      }
      function createLucideIcon(iconData) {
        return function(props) {
          const { size = 24, color = 'currentColor', strokeWidth = 2, className = '', ...rest } = props || {};
          const children = iconData.map((el, i) => React.createElement(el[0], { key: i, ...el[1] }));
          return React.createElement('svg', {
            width: size, height: size, viewBox: '0 0 24 24', fill: 'none',
            stroke: color, strokeWidth: strokeWidth, strokeLinecap: 'round', strokeLinejoin: 'round',
            className: className, ...rest
          }, children);
        };
      }
      const reserved = new Set(['Map','Set','Array','Object','Function','Number','String','Boolean','Symbol','Date','Error','Promise','Image','Audio','Video','Text','Node','Element','Document','Window','URL','Event','File','Blob','JSON','Math']);
      Object.keys(lucide.icons).forEach(k => {
        const p = toPascalCase(k);
        if (!reserved.has(p)) window[p] = createLucideIcon(lucide.icons[k]);
      });
      window.__lucideReady = true;
    }
  </script>`,

  recharts: `
  <script src="https://unpkg.com/recharts@2.12.7/umd/Recharts.min.js"></script>
  <script>
    if (window.Recharts) {
      window.LineChart = Recharts.LineChart;
      window.Line = Recharts.Line;
      window.BarChart = Recharts.BarChart;
      window.Bar = Recharts.Bar;
      window.AreaChart = Recharts.AreaChart;
      window.Area = Recharts.Area;
      window.PieChart = Recharts.PieChart;
      window.Pie = Recharts.Pie;
      window.Cell = Recharts.Cell;
      window.XAxis = Recharts.XAxis;
      window.YAxis = Recharts.YAxis;
      window.ZAxis = Recharts.ZAxis;
      window.CartesianGrid = Recharts.CartesianGrid;
      window.Tooltip = Recharts.Tooltip;
      window.Legend = Recharts.Legend;
      window.ResponsiveContainer = Recharts.ResponsiveContainer;
      window.ComposedChart = Recharts.ComposedChart;
      window.Scatter = Recharts.Scatter;
      window.ScatterChart = Recharts.ScatterChart;
      window.RadarChart = Recharts.RadarChart;
      window.Radar = Recharts.Radar;
      window.PolarGrid = Recharts.PolarGrid;
      window.PolarAngleAxis = Recharts.PolarAngleAxis;
      window.PolarRadiusAxis = Recharts.PolarRadiusAxis;
      window.ReferenceLine = Recharts.ReferenceLine;
      window.ReferenceArea = Recharts.ReferenceArea;
      window.ReferenceDot = Recharts.ReferenceDot;
      window.Brush = Recharts.Brush;
      window.Treemap = Recharts.Treemap;
      window.FunnelChart = Recharts.FunnelChart;
      window.Funnel = Recharts.Funnel;
      window.LabelList = Recharts.LabelList;
      window.RadialBarChart = Recharts.RadialBarChart;
      window.RadialBar = Recharts.RadialBar;
      window.__rechartsReady = true;
    }
  </script>`,

  framerMotion: `
  <script src="https://unpkg.com/framer-motion@11/dist/framer-motion.js"></script>
  <script>
    if (window.Motion) {
      window.motion = Motion.motion;
      window.AnimatePresence = Motion.AnimatePresence;
      window.useAnimation = Motion.useAnimation;
      window.useMotionValue = Motion.useMotionValue;
      window.useTransform = Motion.useTransform;
      window.useSpring = Motion.useSpring;
      window.useInView = Motion.useInView;
      window.useScroll = Motion.useScroll;
      window.__framerMotionReady = true;
    }
  </script>`,

  threeJs: `
  <script src="https://unpkg.com/three@0.160.0/build/three.min.js"></script>
  <script src="https://unpkg.com/three@0.160.0/examples/js/controls/OrbitControls.js"></script>
  <script>
    window.THREE = THREE;
    window.Vector3 = THREE.Vector3;
    window.Color = THREE.Color;
    window.Scene = THREE.Scene;
    window.PerspectiveCamera = THREE.PerspectiveCamera;
    window.WebGLRenderer = THREE.WebGLRenderer;
    window.BoxGeometry = THREE.BoxGeometry;
    window.SphereGeometry = THREE.SphereGeometry;
    window.PlaneGeometry = THREE.PlaneGeometry;
    window.MeshStandardMaterial = THREE.MeshStandardMaterial;
    window.MeshBasicMaterial = THREE.MeshBasicMaterial;
    window.MeshPhongMaterial = THREE.MeshPhongMaterial;
    window.Mesh = THREE.Mesh;
    window.AmbientLight = THREE.AmbientLight;
    window.DirectionalLight = THREE.DirectionalLight;
    window.PointLight = THREE.PointLight;
    window.SpotLight = THREE.SpotLight;
    window.OrbitControls = THREE.OrbitControls;
    window.Group = THREE.Group;
    window.TextureLoader = THREE.TextureLoader;
    window.Clock = THREE.Clock;
    window.Raycaster = THREE.Raycaster;
    window.Vector2 = THREE.Vector2;
  </script>`,

  zustand: `
  <script src="https://unpkg.com/zustand@4.5.0/umd/zustand.production.js"></script>
  <script>
    (function() {
      const zustandGlobal =
        window.zustand ||
        window.Zustand ||
        window.zustandVanilla ||
        window.ZustandVanilla;
      const create =
        zustandGlobal?.create ||
        zustandGlobal?.default?.create ||
        zustandGlobal?.default ||
        zustandGlobal;
      if (typeof create === 'function') {
        window.create = create;
        window.zustandCreate = create;
      }
    })();
  </script>`,
}

/**
 * Get combined CDN scripts based on library config
 */
export function getCdnScripts(libraries: {
  react?: boolean
  tailwind?: boolean
  lucide?: boolean
  recharts?: boolean
  framerMotion?: boolean
  threeJs?: boolean
  zustand?: boolean
}, options: {
  includeBabel?: boolean
} = {}): string {
  const scripts: string[] = []
  const { includeBabel = true } = options

  if (libraries.react !== false) {
    scripts.push(CDN_SCRIPTS.reactCore)
    if (includeBabel) {
      scripts.push(CDN_SCRIPTS.babelStandalone)
    }
  }
  if (libraries.tailwind !== false) scripts.push(CDN_SCRIPTS.tailwind)
  if (libraries.lucide !== false) scripts.push(CDN_SCRIPTS.lucide)
  if (libraries.recharts) scripts.push(CDN_SCRIPTS.recharts)
  if (libraries.framerMotion) scripts.push(CDN_SCRIPTS.framerMotion)
  if (libraries.threeJs) scripts.push(CDN_SCRIPTS.threeJs)
  if (libraries.zustand) scripts.push(CDN_SCRIPTS.zustand)

  return scripts.join('\n')
}

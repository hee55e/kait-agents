// Which Chromium browser this extension is running in.
//
// The same extension runs unchanged in Google Chrome and Microsoft Edge: Edge keeps the
// chrome-extension:// scheme and the chrome.debugger API. Only what people read differs -
// the browser's name and the address of its extensions page - plus the family KAIT is told
// in the hello frame (display information; pairing is authorized by the id pin and token).

const BRANDS = Object.freeze({
  edge: Object.freeze({
    family: 'edge',
    name: 'Microsoft Edge',
    shortName: 'Edge',
    productName: 'Edge',
    extensionsPage: 'edge://extensions',
  }),
  chrome: Object.freeze({
    family: 'chrome',
    name: 'Google Chrome',
    shortName: 'Chrome',
    productName: 'Chrome',
    extensionsPage: 'chrome://extensions',
  }),
  chromium: Object.freeze({
    family: 'chromium',
    name: 'Chromium',
    shortName: 'Chromium',
    productName: 'Chrome',
    extensionsPage: 'chrome://extensions',
  }),
});

const UNKNOWN_BRAND = Object.freeze({
  family: '',
  name: 'your browser',
  shortName: 'your browser',
  productName: 'Chrome',
  extensionsPage: 'the browser’s extensions page',
});

// navigator.userAgentData lists "Chromium" in Chrome and in Edge too, so the most specific
// brand wins. The GREASE entry ("Not;A=Brand" and friends) never matches.
const BRAND_ORDER = [
  ['Microsoft Edge', 'edge'],
  ['Google Chrome', 'chrome'],
  ['Chromium', 'chromium'],
];

/**
 * @param {{brands?: {brand: string, version: string}[], userAgent?: string}} source
 *   ``brands`` from navigator.userAgentData (``brands`` or ``fullVersionList``).
 * @returns {{family: string, name: string, shortName: string, productName: string, extensionsPage: string, version: string}}
 */
export function detectBrowserBrand({ brands, userAgent } = {}) {
  const list = Array.isArray(brands) ? brands : [];
  for (const [brandName, family] of BRAND_ORDER) {
    const entry = list.find((item) => item && item.brand === brandName);
    if (entry) {
      return { ...BRANDS[family], version: typeof entry.version === 'string' ? entry.version : '' };
    }
  }
  const ua = typeof userAgent === 'string' ? userAgent : '';
  const edge = /Edg\/([\d.]+)/.exec(ua);
  if (edge) {
    return { ...BRANDS.edge, version: edge[1] };
  }
  const chrome = /Chrome\/([\d.]+)/.exec(ua);
  if (chrome) {
    return { ...BRANDS.chrome, version: chrome[1] };
  }
  return { ...UNKNOWN_BRAND, version: '' };
}

/** The brand of the page or worker this runs in (low-entropy brands, no await needed). */
export function currentBrowserBrand(nav = globalThis.navigator) {
  return detectBrowserBrand({ brands: nav?.userAgentData?.brands, userAgent: nav?.userAgent });
}

/** ``Edge/153.0.4234.48`` / ``Chrome/151.0.0.0``: what KAIT reports as the CDP product. */
export function productString(brand) {
  return brand && brand.version ? `${brand.productName}/${brand.version}` : '';
}

/**
 * Put the brand into every ``[data-brand="name|shortName|extensionsPage"]`` element. An
 * unrecognized browser keeps the page's own neutral wording.
 */
export function applyBrand(root, brand) {
  if (!brand || !brand.family) {
    return;
  }
  for (const node of root.querySelectorAll('[data-brand]')) {
    const value = brand[node.dataset.brand];
    if (typeof value === 'string' && value) {
      node.textContent = value;
    }
  }
}

/**
 * One extra sentence for a tab the browser would not let the extension attach to, when the
 * browser's own words do not already explain it. Edge's organization-policy refusal ("This
 * extension's access to this tab has been restricted by your organization's data protection
 * policy.") is shown as it is: nothing KAIT or the owner's extension can change.
 */
export function shareFailureHint(message, brand) {
  const text = typeof message === 'string' ? message : '';
  if (brand && brand.family === 'edge' && /cannot attach to this target/i.test(text)) {
    return 'If the tab is in Internet Explorer mode, Edge does not let extensions use it: open the page in a normal tab.';
  }
  return '';
}

/**
 * Cross-runtime browser emulation contract (C5).
 *
 * This is the one Desktop place that owns the emulation constants. Keep it
 * identical to the Python owner kait_os_main/contracts/browser/emulation.py:
 * a parity test reads both files and compares the values literally.
 *
 * Desktop hosts the owner's real, visible tab, so mobile:true applies the phone
 * metrics only (D7). The Android user agent and touch emulation change only when
 * the caller names them; the template below is what such a caller should pass.
 */

/** Phone metrics applied by mobile:true (Chrome DevTools "Pixel 7" class device). */
export const MOBILE_DEFAULT = Object.freeze({ width: 412, height: 839, device_scale_factor: 2.625, max_touch_points: 5 });

/** {MAJOR} is the Chrome major version: Browser.getVersion (isolated) / process.versions.chrome (Electron). */
export const ANDROID_USER_AGENT_TEMPLATE =
  "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{MAJOR}.0.0.0 Mobile Safari/537.36";

/** UA-CH metadata that belongs with the Android user agent (brands come from the baseline). */
export const MOBILE_USER_AGENT_METADATA = Object.freeze({
  platform: "Android", platformVersion: "10", architecture: "", model: "K", mobile: true });

/** Facts re-read from the page to confirm an emulation command really took effect. */
export const EMULATION_VERIFIED_FACTS = Object.freeze(["device_pixel_ratio", "screen_width", "user_agent", "max_touch_points"]);
/** Facts reported as observed values only: they depend on the page, not on the override. */
export const EMULATION_OBSERVED_ONLY_FACTS = Object.freeze(["inner_width", "pointer_coarse"]);

export interface UserAgentBrand { brand: string; version: string }
export interface MobileUserAgentMetadata {
  platform: string; platformVersion: string; architecture: string; model: string; mobile: boolean;
  brands?: UserAgentBrand[]; fullVersion?: string;
}

/** The Chrome major version of a product string or a bare version, or null when unusable.
 *  Same two readings as the Python owner: Browser.getVersion answers
 *  "HeadlessChrome/151.0.7049.114", process.versions.chrome answers "151.0.7049.114". */
export function chromeMajorVersion(version: unknown): string | null {
  const text = String(version ?? "").trim();
  if (!text) return null;
  const match = /(?:Chrome|HeadlessChrome)\/(\d{1,4})/.exec(text) ?? /^(\d{1,4})/.exec(text);
  return match ? match[1]! : null;
}

/** The Android user agent for this Chrome major version, or null when the version is unknown. */
export function androidMobileUserAgent(version: unknown): string | null {
  const major = chromeMajorVersion(version);
  return major === null ? null : ANDROID_USER_AGENT_TEMPLATE.replace("{MAJOR}", major);
}

/** UA-CH metadata for the Android user agent; brands are carried over from the baseline.
 *  An absent brand list is left out rather than sent as empty, because an empty
 *  brands array is itself a claim about the browser. Same rule as the Python owner. */
export function mobileUserAgentMetadata(brands: readonly UserAgentBrand[] = [], fullVersion?: string): MobileUserAgentMetadata {
  return {
    ...MOBILE_USER_AGENT_METADATA,
    ...(brands.length ? { brands: brands.map(entry => ({ brand: String(entry.brand), version: String(entry.version) })) } : {}),
    ...(fullVersion ? { fullVersion } : {}),
  };
}

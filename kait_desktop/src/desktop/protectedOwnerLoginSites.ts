import type { EnrolledOwnerLoginSite } from "../browser/protectedOwnerLoginTarget";

/** Release-owned inventory. Add only reviewed first-party adapters alongside a
 * compatible packaged Engine. In particular, never add the loopback test site.
 * Empty inventory means the regular launcher does not open the private pipe. */
export const protectedOwnerLoginSites: readonly EnrolledOwnerLoginSite[] = Object.freeze([]);

"""Relay that lets KAIT's Browser-Use runtime drive tabs of the owner's own browser.

The owner installs the KAIT Browser Connector extension (``kait_browser_extension``) in Google
Chrome or Microsoft Edge and approves KAIT once. Two planes (``hub.py`` has the full picture):

* control plane - :class:`ConnectorHub` (``hub.py``): pairing (one approval creates a trust),
  mutually authenticated, channel-bound reconnects whenever KAIT runs, session offers,
  revocation from either side, the owner's stop/resume. Discovery of the hub's ephemeral port is
  ``endpoint_file.py`` plus the native messaging helper.
* data plane - :class:`UserChromeRelay` (``relay.py``): one per AI session, exposing the tabs of
  that session's KAIT tab group (in a KAIT window of the owner's browser) to Browser-Use as a CDP
  browser endpoint. The extension attaches ``chrome.debugger`` only to those tabs.

Typical flow (``services/browser/user_chrome.py`` owns it)::

    hub = ConnectorHub(HubConfig(install_id=..., allowed_extension_ids=...), store)
    await hub.start()
    start = hub.issue_pairing(user_id=..., family="edge", allowed_extension_ids=edge_ids)  # first time only
    open_connect_page(hub.pairing_connect_url(start.pairing_id, extension_id), family="edge", ...)
    outcome = await hub.wait_pairing(start.pairing_id, timeout=180)
    lease = await hub.offer_session(outcome.trust_id, user_id=..., ai_label="KAIT")
    await lease.handle.wait_for_extension(timeout=30)
    session = BrowserSession(cdp_url=lease.handle.cdp_http_url, headers=lease.handle.cdp_headers)
    ...
    await lease.handle.close()
"""

from .browsers import (
    BROWSER_FAMILY_CHROME,
    BROWSER_FAMILY_EDGE,
    USER_BROWSER_FAMILIES,
    UserBrowserTarget,
    choose_user_browser,
    discover_installed_browsers,
    find_browser_executable,
    normalize_user_browser_family,
    open_connect_page,
    require_browser_executable,
)
from .chrome import (
    extension_id_from_manifest,
    extension_id_from_public_key,
    find_chrome_executable,
    open_connect_page_in_chrome,
)
from .errors import (
    BrowserNotFoundError,
    CdpError,
    ChromeNotFoundError,
    ConnectorHubError,
    ExtensionConnectTimeoutError,
    PairingDeniedError,
    PairingFailedError,
    RelayClosedError,
    SessionOfferError,
    UserChromeRelayError,
)
from .hub import ConnectorHub, HubConfig, PairingOutcome, PairingStart, RevokeResult, SessionLease, TrustConnectionView
from .model import SharedTabSnapshot
from .policy import RelayConfig, RelayMethodPolicy
from .protocol import PROTOCOL_VERSION
from .relay import ExtensionInfo, ExtensionOffer, RelayHandle, UserChromeRelay, start_user_chrome_relay
from .trust_store import InMemoryTrustStore, TrustRecord, TrustStore, TrustStoreUnavailableError

__all__ = [
    "BROWSER_FAMILY_CHROME",
    "BROWSER_FAMILY_EDGE",
    "PROTOCOL_VERSION",
    "USER_BROWSER_FAMILIES",
    "BrowserNotFoundError",
    "CdpError",
    "ChromeNotFoundError",
    "ConnectorHub",
    "ConnectorHubError",
    "ExtensionConnectTimeoutError",
    "ExtensionInfo",
    "ExtensionOffer",
    "HubConfig",
    "InMemoryTrustStore",
    "PairingDeniedError",
    "PairingFailedError",
    "PairingOutcome",
    "PairingStart",
    "RelayClosedError",
    "RelayConfig",
    "RelayHandle",
    "RelayMethodPolicy",
    "RevokeResult",
    "SessionLease",
    "SessionOfferError",
    "SharedTabSnapshot",
    "TrustConnectionView",
    "TrustRecord",
    "TrustStore",
    "TrustStoreUnavailableError",
    "UserBrowserTarget",
    "UserChromeRelay",
    "UserChromeRelayError",
    "choose_user_browser",
    "discover_installed_browsers",
    "extension_id_from_manifest",
    "extension_id_from_public_key",
    "find_browser_executable",
    "find_chrome_executable",
    "normalize_user_browser_family",
    "open_connect_page",
    "open_connect_page_in_chrome",
    "require_browser_executable",
    "start_user_chrome_relay",
]

"""Pure, platform-independent filename screening shared by file transfer owners."""
from __future__ import annotations

import re
from pathlib import Path

RECOVERY_DIRECTORY = '.kait-recovery'


def private_recovery_path(source: str | Path) -> bool:
    """Reserve the private journal and its short-lived staged siblings, including Windows aliases."""
    for part in str(source).replace('\\', '/').split('/'):
        if part.startswith('.'):
            name = part.split(':', 1)[0].rstrip(' .').casefold()
            if name == RECOVERY_DIRECTORY or re.fullmatch(r'\.kait-recovery-[0-9a-f]{32}', name):
                return True
    return False


#: Final path component -> reason. Credential material wherever it lives.
_SENSITIVE_UPLOAD_FILE_NAMES: dict[str, str] = {
    ".netrc": "credential_file",
    "_netrc": "credential_file",
    ".git-credentials": "credential_file",
    ".pgpass": "credential_file",
    ".npmrc": "package_registry_token",
    ".pypirc": "package_registry_token",
    ".dockercfg": "cloud_credential",
    "credentials.json": "cloud_credential",
    "id_rsa": "private_key",
    "id_dsa": "private_key",
    "id_ecdsa": "private_key",
    "id_ed25519": "private_key",
    "login data": "browser_secret_store",
    "login data for account": "browser_secret_store",
    "web data": "browser_secret_store",
    "local state": "browser_secret_store",
    "cookies": "session_cookie_store",
    "cookies-journal": "session_cookie_store",
}

#: Final path suffix -> reason. Private keys and key stores are never upload material.
_SENSITIVE_UPLOAD_FILE_SUFFIXES: dict[str, str] = {
    ".pem": "private_key",
    ".key": "private_key",
    ".p12": "private_key",
    ".pfx": "private_key",
    ".ppk": "private_key",
    ".jks": "key_store",
    ".keystore": "key_store",
    ".kdbx": "key_store",
    ".ovpn": "credential_file",
}

#: A directory component that makes everything beneath it credential material.
_SENSITIVE_UPLOAD_DIRECTORY_REASONS: dict[str, str] = {
    ".ssh": "ssh_material",
    ".gnupg": "private_key",
    ".password-store": "key_store",
    ".aws": "cloud_credential",
    ".azure": "cloud_credential",
    ".kube": "cloud_credential",
    ".docker": "cloud_credential",
    ".kait": "cloud_credential",
}

#: Trailing component sequences (lowercased) that identify a credential store.
_SENSITIVE_UPLOAD_PATH_TAILS: tuple[tuple[tuple[str, ...], str], ...] = (
    ((".aws", "credentials"), "cloud_credential"),
    ((".aws", "config"), "cloud_credential"),
    (("browser", "profiles"), "browser_secret_store"),
    ((".config", "gcloud"), "cloud_credential"),
    ((".kube", "config"), "cloud_credential"),
    ((".docker", "config.json"), "cloud_credential"),
    ((".kait", "credentials.json"), "cloud_credential"),
    (("google", "chrome", "user data"), "browser_secret_store"),
    (("microsoft", "edge", "user data"), "browser_secret_store"),
    (("bravesoftware", "brave-browser", "user data"), "browser_secret_store"),
)

# Template suffixes are not evidence of secret content; inspect the actual transfer separately.
_SENSITIVE_UPLOAD_ENV_TEMPLATE_SUFFIXES = (".example", ".sample", ".template", ".dist")


def sensitive_upload_source_reason(source: str | Path) -> str | None:
    """Why this local path must not be handed to a page, or None when it may be.

    Pure path-shape check: no I/O, no ACL and no policy lookup, so any owner that
    moves a host file toward a page can call it first. Pass the path as the caller
    wrote it *and* the resolved path: the name identifies the file, the resolved
    form closes alias/symlink spellings.
    """
    try:
        path = Path(str(source).strip().replace('\\', '/'))
    except (TypeError, ValueError):
        return 'invalid_path'
    if private_recovery_path(source):
        return 'private_recovery'
    # Handle Windows spellings even when the admission process runs on Linux.
    parts = [part.split(':', 1)[0].rstrip(' .') for part in path.parts if part and part != path.anchor]
    if not parts:
        return None
    lowered = [part.lower() for part in parts]
    name = lowered[-1]
    for tail, reason in _SENSITIVE_UPLOAD_PATH_TAILS:
        if any(tuple(lowered[i:i + len(tail)]) == tail for i in range(len(lowered) - len(tail) + 1)):
            return reason
    for component in lowered[:-1]:
        reason = _SENSITIVE_UPLOAD_DIRECTORY_REASONS.get(component)
        if reason is not None:
            return reason
    reason = _SENSITIVE_UPLOAD_FILE_NAMES.get(name)
    if reason is not None:
        return reason
    if name == ".env" or (name.startswith(".env") and not name.endswith(_SENSITIVE_UPLOAD_ENV_TEMPLATE_SUFFIXES)):
        return "secret_env"
    return _SENSITIVE_UPLOAD_FILE_SUFFIXES.get(Path(name).suffix)


def is_sensitive_upload_source(source: str | Path) -> bool:
    """True when the path is credential material that must not reach a page."""
    return sensitive_upload_source_reason(source) is not None

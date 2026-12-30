"""Runtime logical mount registry and resolver.

This module is the Phase 1 SSOT for logical runtime roots such as
``skill://name`` and ``project://current``. It intentionally has no DB/tool
handler dependency so filesystem, skills, shell, browser, assets, and viewport
surfaces can consume the same path meaning without owning it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Literal
from urllib.parse import unquote, urlparse

MountCapability = Literal["read", "write", "cwd", "execute", "public", "internal"]


class RuntimeMountNotFound(ValueError):
    """Raised when a logical runtime mount path uses an unregistered alias."""

    def __init__(self, path: str) -> None:
        self.path = path
        super().__init__(f"Unknown runtime mount alias for logical path: {path}")


_LOGICAL_SCHEMES = frozenset(
    {
        "skill",
        "project",
        "workspace",
        "asset",
        "connector",
        "browser-downloads",
        "browser-captures",
    }
)


@dataclass(frozen=True)
class RuntimeMount:
    """One logical root mounted into a runtime context."""

    alias: str
    physical_path: str
    kind: str = "generic"
    owner: str | None = None
    scope: str | None = None
    read: bool = True
    write: bool = False
    cwd: bool = False
    execute: bool = False
    public: bool = False
    internal: bool = False
    backend: str = "local"
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def normalized_alias(self) -> str:
        return normalize_mount_alias(self.alias)

    @property
    def capabilities(self) -> set[str]:
        caps: set[str] = set()
        for name in ("read", "write", "cwd", "execute", "public", "internal"):
            if bool(getattr(self, name)):
                caps.add(name)
        return caps

    def allows(self, capability: str) -> bool:
        if capability == "read":
            return self.read
        if capability == "write":
            return self.write
        if capability == "cwd":
            return self.cwd
        if capability == "execute":
            return self.execute
        if capability == "public":
            return self.public
        if capability == "internal":
            return self.internal
        return False

    def as_metadata(self) -> dict[str, Any]:
        payload = {
            "alias": self.normalized_alias,
            "physical_path": str(Path(self.physical_path).expanduser()),
            "kind": self.kind,
            "owner": self.owner,
            "scope": self.scope,
            "backend": self.backend,
            "capabilities": sorted(self.capabilities),
        }
        if self.metadata:
            payload["metadata"] = dict(self.metadata)
        return {key: value for key, value in payload.items() if value not in (None, "")}


@dataclass(frozen=True)
class ResolvedMountPath:
    mount: RuntimeMount
    logical_path: str
    physical_path: Path
    relative_path: str
    capability: str

    def as_metadata(self) -> dict[str, Any]:
        return {
            "logical_path": self.logical_path,
            "physical_path": str(self.physical_path),
            "relative_path": self.relative_path,
            "capability": self.capability,
            "mount": self.mount.as_metadata(),
        }


def normalize_mount_alias(alias: str) -> str:
    text = str(alias or "").strip().replace("\\", "/")
    if text.endswith("/"):
        text = text.rstrip("/")
    if not text:
        raise ValueError("Mount alias is required")
    parsed = urlparse(text)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme.lower()}://{parsed.netloc}{parsed.path.rstrip('/')}"
    return text.rstrip("/")


def is_logical_mount_path(path: Any) -> bool:
    text = str(path or "").strip()
    parsed = urlparse(text)
    return bool(parsed.scheme in _LOGICAL_SCHEMES and parsed.netloc)


def coerce_runtime_mount(value: Any) -> RuntimeMount | None:
    if isinstance(value, RuntimeMount):
        return value
    if not isinstance(value, dict):
        return None
    alias = value.get("alias") or value.get("uri") or value.get("mount")
    physical_path = value.get("physical_path") or value.get("path") or value.get("local_path")
    if not alias or not physical_path:
        return None
    capabilities = value.get("capabilities") if isinstance(value.get("capabilities"), (list, tuple, set)) else []
    caps = {str(item).strip().lower() for item in capabilities if str(item).strip()}
    return RuntimeMount(
        alias=str(alias),
        physical_path=str(physical_path),
        kind=str(value.get("kind") or "generic"),
        owner=str(value.get("owner")) if value.get("owner") is not None else None,
        scope=str(value.get("scope")) if value.get("scope") is not None else None,
        read=bool(value.get("read", True)) or "read" in caps,
        write=bool(value.get("write", False)) or "write" in caps,
        cwd=bool(value.get("cwd", False)) or "cwd" in caps,
        execute=bool(value.get("execute", False)) or "execute" in caps,
        public=bool(value.get("public", False)) or "public" in caps,
        internal=bool(value.get("internal", False)) or "internal" in caps,
        backend=str(value.get("backend") or "local"),
        metadata=dict(value.get("metadata") or {}) if isinstance(value.get("metadata"), dict) else {},
    )


def runtime_mounts_from_context(context: dict[str, Any] | None) -> list[RuntimeMount]:
    if not isinstance(context, dict):
        return []
    raw_mounts: list[Any] = []
    for key in ("runtime_mounts", "mounts"):
        value = context.get(key)
        if isinstance(value, list):
            raw_mounts.extend(value)
    metadata = context.get("request_metadata")
    if isinstance(metadata, dict):
        for key in ("runtime_mounts", "mounts"):
            value = metadata.get(key)
            if isinstance(value, list):
                raw_mounts.extend(value)
    mounts: list[RuntimeMount] = []
    seen: set[str] = set()
    for raw in raw_mounts:
        mount = coerce_runtime_mount(raw)
        if mount is None:
            continue
        alias = mount.normalized_alias
        if alias in seen:
            continue
        seen.add(alias)
        mounts.append(mount)
    return mounts


def build_skill_mount(*, skill_name: str, physical_path: str, scope: str = "skill") -> RuntimeMount:
    return RuntimeMount(
        alias=f"skill://{skill_name}",
        physical_path=physical_path,
        kind="skill_artifact",
        owner=f"skill:{skill_name}",
        scope=scope,
        read=True,
        write=False,
        cwd=False,
        execute=False,
    )


def build_project_mount(*, physical_path: str, alias: str = "project://current", write: bool = True) -> RuntimeMount:
    return RuntimeMount(
        alias=alias,
        physical_path=physical_path,
        kind="project_root" if alias.startswith("project://") else "workspace_root",
        owner="project:current" if alias.startswith("project://") else "workspace:current",
        scope="session",
        read=True,
        write=write,
        cwd=True,
        execute=False,
    )


def _relative_suffix_for_alias(path_text: str, alias: str) -> str | None:
    normalized_path = path_text.replace("\\", "/")
    if normalized_path == alias:
        return ""
    prefix = alias + "/"
    if normalized_path.startswith(prefix):
        return normalized_path[len(prefix) :]
    return None


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def resolve_mount_path(
    raw_path: Any,
    mounts: Iterable[RuntimeMount],
    *,
    capability: str = "read",
) -> ResolvedMountPath | None:
    """Resolve a logical mount path to a physical local path.

    Returns ``None`` only when ``raw_path`` is not a logical mount path.
    Raises ``RuntimeMountNotFound`` for logical paths whose alias is not present
    in the active mount registry, so logical-mount URIs never fall through to
    legacy filesystem path handling. Raises ``PermissionError``/``ValueError``
    for capability or traversal violations.
    """
    path_text = str(raw_path or "").strip().replace("\\", "/")
    if not is_logical_mount_path(path_text):
        return None

    candidates = sorted(
        (mount for mount in mounts if _relative_suffix_for_alias(path_text, mount.normalized_alias) is not None),
        key=lambda mount: len(mount.normalized_alias),
        reverse=True,
    )
    if not candidates:
        raise RuntimeMountNotFound(path_text)

    mount = candidates[0]
    if not mount.allows(capability):
        raise PermissionError(
            f"Mount '{mount.normalized_alias}' does not allow capability '{capability}'."
        )

    relative_suffix = _relative_suffix_for_alias(path_text, mount.normalized_alias)
    assert relative_suffix is not None
    relative_suffix = unquote(relative_suffix).lstrip("/")
    root = Path(mount.physical_path).expanduser().resolve()
    resolved = (root / relative_suffix).resolve()
    if not _is_relative_to(resolved, root):
        raise PermissionError(
            f"Resolved path escapes mount root: {path_text}"
        )
    return ResolvedMountPath(
        mount=mount,
        logical_path=path_text,
        physical_path=resolved,
        relative_path=relative_suffix,
        capability=capability,
    )


__all__ = [
    "MountCapability",
    "ResolvedMountPath",
    "RuntimeMountNotFound",
    "RuntimeMount",
    "build_project_mount",
    "build_skill_mount",
    "coerce_runtime_mount",
    "is_logical_mount_path",
    "normalize_mount_alias",
    "resolve_mount_path",
    "runtime_mounts_from_context",
]

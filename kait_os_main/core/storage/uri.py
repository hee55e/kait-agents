"""Storage URI helpers."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse


class StorageUriError(ValueError):
    pass


@dataclass(frozen=True)
class StorageUri:
    domain: str
    key: str

    @classmethod
    def parse(cls, value: str) -> "StorageUri":
        parsed = urlparse(value)
        if parsed.scheme != "storage":
            raise StorageUriError(f"Invalid storage URI scheme: {parsed.scheme}")
        domain = parsed.netloc.strip()
        if not domain:
            raise StorageUriError("Storage URI missing domain")
        key = parsed.path.lstrip("/")
        _assert_safe_key(key)
        return cls(domain=domain, key=key)

    def to_string(self) -> str:
        if self.key:
            return f"storage://{self.domain}/{self.key}"
        return f"storage://{self.domain}"

    def __str__(self) -> str:
        return self.to_string()


def _assert_safe_key(key: str) -> None:
    if not key:
        return
    if ".." in key.replace("\\", "/").split("/"):
        raise StorageUriError("Storage key may not contain '..'")

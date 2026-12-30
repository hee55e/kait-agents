"""Canonical finite Portfolio write contracts. Plain text only, no executable markup."""

import ipaddress
from typing import Annotated, Literal
from urllib.parse import parse_qsl, unquote, urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


JsonUUID = Annotated[UUID, Field(strict=False)]

Short = Annotated[str, StringConstraints(max_length=160)]


def has_delivery_credentials(url: str) -> bool:
    """Reject recognizable bearer/signed delivery links, without rewriting them.

    Arbitrary opaque external paths cannot be classified as private automatically;
    publication still requires the owner's explicit review of ordinary web links.
    """
    parts = urlsplit(url)
    forbidden = {
        "token", "accesstoken", "refreshtoken", "apikey", "authorization", "auth",
        "signature", "sig", "credential", "password", "secret", "keypairid",
        "policy", "googleaccessid", "awsaccesskeyid", "jwt", "bearer",
    }
    fragment_query = parts.fragment.split("?", 1)[-1]
    for query in (parts.query, parts.fragment, fragment_query):
        for key, value in parse_qsl(query, keep_blank_values=True):
            normalized = unquote(key).lower().replace("-", "").replace("_", "")
            if normalized in forbidden or normalized.startswith(("xamz", "xgoog")):
                return True
    import posixpath
    path = parts.path
    for _ in range(3):
        decoded = unquote(path)
        if decoded == path:
            break
        path = decoded
    path = posixpath.normpath(path.replace("\\", "/")).lower()
    return "/assets/access/" in path or "/assets/public/" in path


class Artifact(Strict):
    kind: Literal["text", "link", "asset"]
    label: Short = ""
    text: str | None = Field(None, max_length=20000)
    url: str | None = Field(None, max_length=2000)
    asset_id: JsonUUID | None = None

    @model_validator(mode="after")
    def check_kind(self):
        names = {"text": "text", "link": "url", "asset": "asset_id"}
        for kind, name in names.items():
            value = getattr(self, name)
            if (kind == self.kind) != (value is not None):
                raise ValueError("Artifact must contain only its kind-specific value")
        if self.url:
            if has_delivery_credentials(self.url):
                raise ValueError("Signed or bearer delivery links cannot be Portfolio artifacts; upload owned bytes instead")
            p = urlsplit(self.url)
            host = (p.hostname or "").lower().rstrip(".")
            if (
                p.scheme != "https"
                or not host
                or p.username
                or p.password
                or p.port not in (None, 443)
                or "\\" in self.url
                or any(ord(c) < 33 for c in self.url)
            ):
                raise ValueError("External link must be credential-free HTTPS on port 443")
            if (
                host in {"localhost", "metadata.google.internal"}
                or "." not in host
                or host.endswith((".localhost", ".local", ".internal", ".invalid"))
            ):
                raise ValueError("Local links are not portfolio artifacts")
            try:
                ip = ipaddress.ip_address(host)
            except ValueError:
                pass
            else:
                if not ip.is_global:
                    raise ValueError("Private network links forbidden")
        return self


class Credit(Strict):
    ai_instance_id: JsonUUID
    role: str = Field(min_length=1, max_length=120)


class InternalNotes(Strict):
    strengths: str = Field("", max_length=4000)
    limitations: str = Field("", max_length=4000)
    criteria: str = Field("", max_length=8000)
    provenance: str = Field("", max_length=4000)
    tools_and_help: str = Field("", max_length=4000)
    test_refs: list[Annotated[str, StringConstraints(max_length=1000)]] = Field(default_factory=list, max_length=20)


class WorkFields(Strict):
    title: str = Field(min_length=1, max_length=160)
    summary: str = Field("", max_length=2000)
    category: str = Field("general", min_length=1, max_length=80)
    cover_asset_id: JsonUUID | None = None
    artifacts: list[Artifact] = Field(default_factory=list, max_length=12)
    example_prompt: str | None = Field(None, max_length=4000)
    credits: list[Credit] = Field(default_factory=list, max_length=20)
    internal_notes: InternalNotes = Field(default_factory=InternalNotes)

    @field_validator("title", "category")
    @classmethod
    def nonblank(cls, v):
        if not v.strip():
            raise ValueError("Must not be blank")
        return v


class CreateWork(WorkFields):
    idempotency_key: str = Field(min_length=1, max_length=120)


class UpdateWork(Strict):
    expected_revision: int = Field(ge=1)
    title: str | None = Field(None, min_length=1, max_length=160)
    summary: str | None = Field(None, max_length=2000)
    category: str | None = Field(None, min_length=1, max_length=80)
    cover_asset_id: JsonUUID | None = None
    artifacts: list[Artifact] | None = Field(None, max_length=12)
    example_prompt: str | None = Field(None, max_length=4000)
    credits: list[Credit] | None = Field(None, max_length=20)
    internal_notes: InternalNotes | None = None


class RevisionRequest(Strict):
    expected_revision: int = Field(ge=1)


class ArchiveRequest(RevisionRequest):
    archived: bool


class Settings(Strict):
    expected_version: int = Field(ge=1)
    enabled: bool | None = None
    featured_work_id: JsonUUID | None = None


class Reorder(Strict):
    expected_version: int = Field(ge=1)
    work_ids: list[JsonUUID] = Field(max_length=200)


class ListRequest(Strict):
    query: str | None = Field(None, max_length=160)
    include_archived: bool = False
    limit: int = Field(20, ge=1, le=100)
    offset: int = Field(0, ge=0, le=100000)


class AssetUpload(Strict):
    filename: str = Field(min_length=1, max_length=160)
    mime_type: Literal["image/png", "image/jpeg", "image/webp", "application/pdf", "text/plain", "application/zip"]
    content_base64: str = Field(min_length=1, max_length=11184812)


class CommitEntry(WorkFields):
    client_id: str = Field(min_length=1, max_length=120)
    id: JsonUUID | None = None
    expected_revision: int | None = Field(None, ge=1)
    visibility: Literal["private", "published"] = "private"
    archived: bool = False

    @model_validator(mode="after")
    def revision_required(self):
        if self.id is not None and self.expected_revision is None:
            raise ValueError("Existing work requires expected_revision")
        if self.archived and self.visibility == "published":
            raise ValueError("Archived work cannot be published")
        return self


class CommitRequest(Strict):
    expected_version: int = Field(ge=1)
    enabled: bool
    featured_work_id: str | None = Field(None, max_length=120)
    works: list[CommitEntry] = Field(max_length=200)
    confirm_publication: bool = False

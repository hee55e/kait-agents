"""Portfolio authority shared by HTTP and native. Caller owns transaction boundary.

AI-row write lock serializes first collection creation, retry identities, and curation
across PostgreSQL and SQLite. Every ID lookup repeats account + AI scope checks.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
from copy import deepcopy
from datetime import UTC, datetime
from uuid import UUID

from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.db_models.portfolio import PortfolioAsset, PortfolioCollection, PortfolioRevision, PortfolioWork
from kait_os_main.db_models.user import User
from kait_os_main.schemas.portfolio import (
    ArchiveRequest,
    AssetUpload,
    CommitRequest,
    CreateWork,
    ListRequest,
    Reorder,
    RevisionRequest,
    Settings,
    UpdateWork,
    WorkFields,
    has_delivery_credentials,
)
from pydantic import ValidationError
from sqlalchemy import func, or_, select, update


class PortfolioError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def invalid(message):
    raise PortfolioError("INVALID_ARGUMENT", message)


def uid(value):
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        invalid("Invalid UUID")


def parse(schema, payload):
    try:
        # JSON strict-mode permits canonical UUID strings but never coerces numbers/bools.
        return schema.model_validate_json(json.dumps(payload, allow_nan=False))
    except (ValidationError, ValueError, TypeError) as e:
        invalid(str(e))


MUTATIONS = {
    "create",
    "update",
    "archive",
    "publish",
    "unpublish",
    "settings",
    "reorder",
    "asset_upload",
    "asset_delete",
    "commit",
}


class PortfolioService:
    async def _authorize(self, db, user_id, ai_id, *, lock=False, require_active=False):
        where = [AIInstance.ai_instance_id == ai_id, AIInstance.user_id == user_id]
        if require_active:
            where.append(AIInstance.is_active.is_(True))
        if lock:
            # Also SQLite: SELECT FOR UPDATE alone has no locking semantics there.
            result = await db.execute(
                update(AIInstance)
                .where(*where)
                .values(is_active=AIInstance.is_active, updated_at=AIInstance.updated_at)
                .execution_options(synchronize_session=False)
            )
            found = result.rowcount
        else:
            found = (await db.execute(select(AIInstance.ai_instance_id).where(*where))).first()
        if not found:
            raise PortfolioError("NOT_FOUND", "AI portfolio not found")

    async def _collection(self, db, user_id, ai_id, create=False):
        col = (
            await db.execute(
                select(PortfolioCollection)
                .where(PortfolioCollection.ai_instance_id == ai_id, PortfolioCollection.user_id == user_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if col is None and create:
            col = PortfolioCollection(ai_instance_id=ai_id, user_id=user_id, version=1, enabled=False)
            db.add(col)
            await db.flush()
        return col

    async def _work(self, db, user_id, ai_id, work_id):
        w = (
            await db.execute(
                select(PortfolioWork)
                .where(
                    PortfolioWork.id == uid(work_id),
                    PortfolioWork.ai_instance_id == ai_id,
                    PortfolioWork.user_id == user_id,
                )
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if w is None:
            raise PortfolioError("NOT_FOUND", "Portfolio work not found")
        return w

    def _asset_url(self, ai_id, asset_id, public=False):
        if not asset_id:
            return None
        base = f"/api/v1/public/ai/{ai_id}/portfolio" if public else f"/api/v1/ai/instances/{ai_id}/portfolio"
        return f"{base}/assets/{asset_id}"

    def project(self, w, *, full=False, public=False, sanitized=False):
        c = deepcopy(w.content)
        result = {
            "id": str(w.id),
            "title": w.title,
            "summary": w.summary,
            "category": w.category,
            "visibility": w.visibility,
            "revision": w.revision,
            "order": w.order,
            "archived": w.archived,
            "cover_asset_id": c.get("cover_asset_id"),
            "cover_url": self._asset_url(w.ai_instance_id, c.get("cover_asset_id"), public),
            "created_at": w.created_at.isoformat(),
            "updated_at": w.updated_at.isoformat(),
        }
        if full:
            result.update({k: c.get(k) for k in ("artifacts", "example_prompt", "credits")})
            if public:
                result["artifacts"] = [
                    a for a in result.get("artifacts") or []
                    if a.get("kind") != "link" or not has_delivery_credentials(a.get("url") or "")
                ]
            for a in result.get("artifacts") or []:
                if a["kind"] == "asset":
                    a["url"] = self._asset_url(w.ai_instance_id, a["asset_id"], public)
                elif a["kind"] == "link":
                    a["rel"] = "nofollow noopener noreferrer"
            if not public and not sanitized:
                result["internal_notes"] = c.get("internal_notes", {})
        return result

    async def _validate_references(self, db, user_id, ai_id, fields):
        ids = [a.asset_id for a in fields.artifacts if a.kind == "asset"]
        if fields.cover_asset_id:
            ids.append(fields.cover_asset_id)
        for asset_id in set(ids):
            asset = await self._asset(db, user_id, ai_id, asset_id)
            if asset_id == fields.cover_asset_id and not asset.mime_type.startswith("image/"):
                invalid("Cover requires a raster image asset")
        seen = set()
        for credit in fields.credits:
            if credit.ai_instance_id in seen:
                invalid("Duplicate credit AI; use one role description per AI")
            seen.add(credit.ai_instance_id)
            await self._authorize(db, user_id, credit.ai_instance_id)

    async def execute(
        self, db, *, user_id, ai_instance_id, action, payload=None, owner_publication=False, require_active=False
    ):
        user_id, ai_id = uid(user_id), uid(ai_instance_id)
        if action not in MUTATIONS | {"list", "get", "preview", "revisions", "asset_get"}:
            invalid("Unsupported portfolio action")
        p = dict(payload or {})
        await self._authorize(db, user_id, ai_id, require_active=require_active)
        if action in MUTATIONS:
            # Account first, then AI: finite account storage quota cannot race across AIs.
            await db.execute(
                update(User)
                .where(User.user_id == user_id)
                .values(is_active=User.is_active)
                .execution_options(synchronize_session=False)
            )
            await self._authorize(db, user_id, ai_id, lock=True, require_active=require_active)
        if action == "commit":
            if not owner_publication:
                raise PortfolioError("OWNER_PUBLICATION_REQUIRED", "Owner Studio commit is required")
            return await self._commit(db, user_id, ai_id, parse(CommitRequest, p))
        if action == "asset_delete":
            if set(p) != {"asset_id"}:
                invalid("asset_delete requires only asset_id")
            asset = await self._asset(db, user_id, ai_id, p["asset_id"])
            contents = (
                (
                    await db.execute(
                        select(PortfolioWork.content).where(
                            PortfolioWork.ai_instance_id == ai_id, PortfolioWork.user_id == user_id
                        )
                    )
                )
                .scalars()
                .all()
            )
            history = (
                (
                    await db.execute(
                        select(PortfolioRevision.snapshot)
                        .join(PortfolioWork, PortfolioWork.id == PortfolioRevision.work_id)
                        .where(PortfolioWork.ai_instance_id == ai_id, PortfolioWork.user_id == user_id)
                    )
                )
                .scalars()
                .all()
            )
            for c in [*contents, *history]:
                if c.get("cover_asset_id") == str(asset.id) or any(
                    a.get("asset_id") == str(asset.id) for a in c.get("artifacts", [])
                ):
                    invalid("Asset retained by work or immutable history")
            await db.delete(asset)
            await db.flush()
            return {"removed": True, "asset_id": str(asset.id)}
        if action == "asset_get":
            if set(p) != {"asset_id"}:
                invalid("asset_get requires only asset_id")
            return await self._asset(db, user_id, ai_id, p["asset_id"])
        col = await self._collection(db, user_id, ai_id, create=action in MUTATIONS)
        if action in {"list", "preview"}:
            options = parse(ListRequest, p)
            return await self._list(db, user_id, ai_id, col, options, preview=action == "preview")
        if action in {"get", "revisions"}:
            work_id = p.pop("work_id", None)
            w = await self._work(db, user_id, ai_id, work_id)
            if action == "get":
                if p:
                    invalid("get accepts only work_id")
                return {"work": self.project(w, full=True), "version": col.version}
            opts = parse(ListRequest, p)
            rows = (
                (
                    await db.execute(
                        select(PortfolioRevision)
                        .where(PortfolioRevision.work_id == w.id)
                        .order_by(PortfolioRevision.revision.desc())
                        .offset(opts.offset)
                        .limit(opts.limit + 1)
                    )
                )
                .scalars()
                .all()
            )
            return {
                "revisions": [
                    {"revision": r.revision, "work": deepcopy(r.snapshot), "created_at": r.created_at.isoformat()}
                    for r in rows[: opts.limit]
                ],
                "has_more": len(rows) > opts.limit,
                "offset": opts.offset,
            }
        if action == "asset_upload":
            result = await self._upload(db, user_id, ai_id, parse(AssetUpload, p))
            return result
        if action == "create":
            request = parse(CreateWork, p)
            normalized = request.model_dump(mode="json")
            fingerprint = hashlib.sha256(
                json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            existing = (
                await db.execute(
                    select(PortfolioWork).where(
                        PortfolioWork.ai_instance_id == ai_id, PortfolioWork.idempotency_key == request.idempotency_key
                    )
                )
            ).scalar_one_or_none()
            if existing:
                if existing.request_hash != fingerprint:
                    raise PortfolioError("IDEMPOTENCY_CONFLICT", "Idempotency key belongs to a different work request")
                return {"work": self.project(existing, full=True), "version": col.version, "idempotent_replay": True}
            count = (
                await db.execute(
                    select(func.count()).select_from(PortfolioWork).where(PortfolioWork.ai_instance_id == ai_id)
                )
            ).scalar_one()
            if count >= 200:
                invalid("Portfolio is limited to 200 works including archived history")
            await self._validate_references(db, user_id, ai_id, request)
            content = {
                k: v for k, v in normalized.items() if k not in {"title", "summary", "category", "idempotency_key"}
            }
            max_order = (
                await db.execute(select(func.max(PortfolioWork.order)).where(PortfolioWork.ai_instance_id == ai_id))
            ).scalar_one()
            w = PortfolioWork(
                ai_instance_id=ai_id,
                user_id=user_id,
                title=request.title,
                summary=request.summary,
                category=request.category,
                content=content,
                idempotency_key=request.idempotency_key,
                request_hash=fingerprint,
                order=(max_order or 0) + 1,
                visibility="private",
                revision=1,
                archived=False,
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
            db.add(w)
            col.version += 1
            await db.flush()
            self._snapshot(db, w)
            await db.flush()
            return {"work": self.project(w, full=True), "version": col.version, "idempotent_replay": False}
        if action in {"settings", "reorder"}:
            req = parse(Settings if action == "settings" else Reorder, p)
            if req.expected_version != col.version:
                raise PortfolioError("VERSION_CONFLICT", "Portfolio changed; reread its version")
            if action == "settings":
                if "enabled" in req.model_fields_set:
                    if req.enabled is None:
                        invalid("enabled must be boolean")
                    if req.enabled and not owner_publication:
                        raise PortfolioError("OWNER_PUBLICATION_REQUIRED", "Owner explicit publication is required")
                    col.enabled = req.enabled
                if "featured_work_id" in req.model_fields_set:
                    if req.featured_work_id:
                        w = await self._work(db, user_id, ai_id, req.featured_work_id)
                        if w.archived or w.visibility != "published":
                            invalid("Featured work must be published and unarchived")
                    col.featured_work_id = req.featured_work_id
            else:
                works = (
                    (
                        await db.execute(
                            select(PortfolioWork).where(
                                PortfolioWork.ai_instance_id == ai_id,
                                PortfolioWork.user_id == user_id,
                                PortfolioWork.archived.is_(False),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                if len(set(req.work_ids)) != len(req.work_ids) or set(req.work_ids) != {w.id for w in works}:
                    invalid("Reorder requires every unarchived work ID exactly once")
                positions = {id: i for i, id in enumerate(req.work_ids)}
                for w in works:
                    w.order = positions[w.id]
            col.version += 1
            await db.flush()
            return await self._list(db, user_id, ai_id, col, ListRequest())
        work_id = p.pop("work_id", None)
        req = parse(
            {"update": UpdateWork, "archive": ArchiveRequest, "publish": RevisionRequest, "unpublish": RevisionRequest}[
                action
            ],
            p,
        )
        w = await self._work(db, user_id, ai_id, work_id)
        if req.expected_revision != w.revision:
            raise PortfolioError("VERSION_CONFLICT", "Work changed; reread its revision")
        if action == "publish" and not owner_publication:
            raise PortfolioError("OWNER_PUBLICATION_REQUIRED", "Owner explicit publication is required")
        unchanged_privacy = (
            (action == "unpublish" and w.visibility == "private")
            or (action == "archive" and w.archived == req.archived and w.visibility == "private")
        )
        if unchanged_privacy or (action == "publish" and w.visibility == "published" and not w.archived):
            return {"work": self.project(w, full=True), "version": col.version}
        privacy_reducing = (
            action == "unpublish"
            or (action == "archive" and req.archived)
            or (action == "update" and w.visibility == "published")
        )
        # 500 ordinary revisions plus at most two terminal privacy transitions:
        # publish->private (also an edit revoking publication), then archive.
        # This also permits atomic Save combining a final edit and unpublish.
        # Existing snapshots stay immutable; privacy cannot be held hostage by quota.
        if w.revision >= 500 and not privacy_reducing:
            invalid("Work content revision quota is 500; unpublish or archive remains available")
        if w.revision >= 502:
            invalid("Work is at its terminal revision limit")
        if action == "update":
            changes = req.model_dump(mode="json", exclude_unset=True)
            changes.pop("expected_revision")
            if not changes:
                invalid("No work changes supplied")
            current = {"title": w.title, "summary": w.summary, "category": w.category, **deepcopy(w.content)}
            current.update(changes)
            fields = parse(WorkFields, current)
            await self._validate_references(db, user_id, ai_id, fields)
            value = fields.model_dump(mode="json")
            w.title = value.pop("title")
            w.summary = value.pop("summary")
            w.category = value.pop("category")
            w.content = value
            # A self edit never inherits a human publication grant to changed content.
            w.visibility = "private"
        elif action == "archive":
            w.archived = req.archived
            w.visibility = "private"
        elif action == "publish":
            if not owner_publication:
                raise PortfolioError("OWNER_PUBLICATION_REQUIRED", "Owner explicit publication is required")
            if w.archived:
                invalid("Restore archived work before publishing")
            await self._validate_references(
                db,
                user_id,
                ai_id,
                parse(WorkFields, {"title": w.title, "summary": w.summary, "category": w.category, **w.content}),
            )
            w.visibility = "published"
        else:
            w.visibility = "private"
        if w.visibility != "published" and col.featured_work_id == w.id:
            col.featured_work_id = None
        w.revision += 1
        w.updated_at = datetime.now(UTC)
        col.version += 1
        await db.flush()
        self._snapshot(db, w)
        await db.flush()
        return {"work": self.project(w, full=True), "version": col.version}

    def _snapshot(self, db, w):
        db.add(PortfolioRevision(work_id=w.id, revision=w.revision, snapshot=self.project(w, full=True)))

    async def _list(self, db, user_id, ai_id, col, opts, preview=False, public=False):
        where = [PortfolioWork.ai_instance_id == ai_id, PortfolioWork.user_id == user_id]
        if not opts.include_archived or preview or public:
            where.append(PortfolioWork.archived.is_(False))
        if public:
            where.append(PortfolioWork.visibility == "published")
        if opts.query:
            pattern = "%" + opts.query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append(
                or_(
                    PortfolioWork.title.ilike(pattern, escape="\\"),
                    PortfolioWork.summary.ilike(pattern, escape="\\"),
                    PortfolioWork.category.ilike(pattern, escape="\\"),
                )
            )
        total = (await db.execute(select(func.count()).select_from(PortfolioWork).where(*where))).scalar_one()
        rows = (
            (
                await db.execute(
                    select(PortfolioWork)
                    .where(*where)
                    .order_by(PortfolioWork.order, PortfolioWork.id)
                    .offset(opts.offset)
                    .limit(opts.limit)
                )
            )
            .scalars()
            .all()
        )
        featured = str(col.featured_work_id) if col and col.featured_work_id else None
        return {
            "version": col.version if col else 1,
            "enabled": bool(col and col.enabled),
            "featured_work_id": featured,
            "works": [self.project(w, full=preview, public=public, sanitized=preview or public) for w in rows],
            "total": total,
            "has_more": opts.offset + len(rows) < total,
            "offset": opts.offset,
            "limit": opts.limit,
            **({"preview_only": True} if preview else {}),
        }

    async def public(self, db, ai_id, work_id=None, *, limit=20, offset=0):
        ai_id = uid(ai_id)
        found = (
            await db.execute(
                select(PortfolioCollection)
                .join(AIInstance, AIInstance.ai_instance_id == PortfolioCollection.ai_instance_id)
                .where(
                    PortfolioCollection.ai_instance_id == ai_id,
                    PortfolioCollection.enabled.is_(True),
                    AIInstance.is_active.is_(True),
                    AIInstance.user_id == PortfolioCollection.user_id,
                )
            )
        ).scalar_one_or_none()
        if not found:
            raise PortfolioError("NOT_FOUND", "Public portfolio not found")
        if work_id:
            w = await self._work(db, found.user_id, ai_id, work_id)
            if w.archived or w.visibility != "published":
                raise PortfolioError("NOT_FOUND", "Public work not found")
            return {"work": self.project(w, full=True, public=True), "version": found.version}
        return await self._list(db, found.user_id, ai_id, found, ListRequest(limit=limit, offset=offset), public=True)

    async def _asset(self, db, user_id, ai_id, asset_id):
        a = (
            await db.execute(
                select(PortfolioAsset).where(
                    PortfolioAsset.id == uid(asset_id),
                    PortfolioAsset.user_id == user_id,
                    PortfolioAsset.ai_instance_id == ai_id,
                )
            )
        ).scalar_one_or_none()
        if a is None:
            raise PortfolioError("NOT_FOUND", "Portfolio asset not found")
        return a

    async def public_asset(self, db, ai_id, asset_id):
        # Publication is revocable; no bearer tokens or globally public originals.
        ai_id, asset_id = uid(ai_id), uid(asset_id)
        col = (
            await db.execute(
                select(PortfolioCollection)
                .join(AIInstance, AIInstance.ai_instance_id == PortfolioCollection.ai_instance_id)
                .where(
                    PortfolioCollection.ai_instance_id == ai_id,
                    PortfolioCollection.enabled.is_(True),
                    AIInstance.is_active.is_(True),
                    AIInstance.user_id == PortfolioCollection.user_id,
                )
            )
        ).scalar_one_or_none()
        if col is None:
            raise PortfolioError("NOT_FOUND", "Public asset not found")
        rows = (
            (
                await db.execute(
                    select(PortfolioWork.content).where(
                        PortfolioWork.ai_instance_id == ai_id,
                        PortfolioWork.user_id == col.user_id,
                        PortfolioWork.visibility == "published",
                        PortfolioWork.archived.is_(False),
                    )
                )
            )
            .scalars()
            .all()
        )
        target = str(asset_id)
        if not any(
            c.get("cover_asset_id") == target
            or any(a.get("kind") == "asset" and a.get("asset_id") == target for a in c.get("artifacts", []))
            for c in rows
        ):
            raise PortfolioError("NOT_FOUND", "Public asset not found")
        return await self._asset(db, col.user_id, ai_id, asset_id)

    async def _upload(self, db, user_id, ai_id, req):
        if any(c in req.filename for c in ("/", "\\", "\x00", "\r", "\n")) or req.filename in {".", ".."}:
            invalid("Upload filename must be a plain filename")
        try:
            body = base64.b64decode(req.content_base64, validate=True)
        except ValueError:
            invalid("Invalid base64 upload")
        if not body or len(body) > 8388608:
            invalid("Upload must be 1..8MiB")
        mime = req.mime_type
        if mime.startswith("image/"):
            from PIL import Image, UnidentifiedImageError

            try:
                with Image.open(io.BytesIO(body)) as image:
                    if image.width * image.height > 16000000:
                        invalid("Image is limited to 16 megapixels")
                    image.load()
                    image = image.convert("RGBA")
                    output = io.BytesIO()
                    image.save(output, format="PNG")
                    body = output.getvalue()
                    mime = "image/png"
            except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
                invalid("Invalid raster image")
        elif mime == "application/zip":
            if not body.startswith(b"PK\x03\x04"):
                invalid("ZIP must have a normal archive header")
            import zipfile

            try:
                with zipfile.ZipFile(io.BytesIO(body)) as archive:
                    entries = archive.infolist()
                    if len(entries) > 2000 or sum(e.file_size for e in entries) > 268435456:
                        invalid("Archive exceeds 2000 entries or 256MiB expanded size")
                    for e in entries:
                        name = e.filename.replace("\\", "/")
                        if name.startswith("/") or ":" in name or ".." in name.split("/") or e.flag_bits & 1:
                            invalid("Unsafe archive paths or encryption")
            except (zipfile.BadZipFile, OSError, ValueError):
                invalid("Invalid ZIP archive")
        elif mime == "application/pdf":
            import fitz

            try:
                with fitz.open(stream=body, filetype="pdf") as document:
                    if (
                        document.is_repaired
                        or document.is_encrypted
                        or document.page_count < 1
                        or document.page_count > 500
                        or document.xref_length() > 20000
                    ):
                        invalid("Invalid, repaired, encrypted, or oversized PDF")
                    if document.embfile_count():
                        invalid("Embedded PDF attachments are forbidden")
                    for xref in range(1, document.xref_length()):
                        obj = document.xref_object(xref)
                        if any(
                            token in obj
                            for token in ("/JavaScript", "/JS", "/Launch", "/OpenAction", "/AA", "/RichMedia")
                        ):
                            invalid("Active PDF content is forbidden")
            except (RuntimeError, ValueError) as e:
                invalid("Invalid PDF")
            # PDFs are attachment-only with CSP sandbox, never inline execution.
        else:
            try:
                decoded = body.decode("utf-8")
            except UnicodeDecodeError:
                invalid("Text must be UTF-8")
            if (
                "\x00" in decoded
                or "<html" in decoded.lower()
                or "<script" in decoded.lower()
                or "<svg" in decoded.lower()
            ):
                invalid("Active HTML/SVG payloads are not accepted")
        if len(body) > 8388608:
            invalid("Sanitized upload exceeds 8MiB")
        account_count, account_size = (
            await db.execute(
                select(func.count(), func.coalesce(func.sum(PortfolioAsset.byte_size), 0)).where(
                    PortfolioAsset.user_id == user_id
                )
            )
        ).one()
        if account_count >= 500 or account_size + len(body) > 536870912:
            invalid("Account Portfolio upload quota is 500 files and 512MiB")
        count, size = (
            await db.execute(
                select(func.count(), func.coalesce(func.sum(PortfolioAsset.byte_size), 0)).where(
                    PortfolioAsset.ai_instance_id == ai_id
                )
            )
        ).one()
        if count >= 50 or size + len(body) > 67108864:
            invalid("Portfolio upload quota is 50 files and 64MiB per AI")
        a = PortfolioAsset(
            user_id=user_id,
            ai_instance_id=ai_id,
            filename=req.filename,
            mime_type=mime,
            byte_size=len(body),
            body=body,
            sha256=hashlib.sha256(body).hexdigest(),
        )
        db.add(a)
        await db.flush()
        return {
            "asset_id": str(a.id),
            "url": self._asset_url(ai_id, a.id),
            "mime_type": mime,
            "filename": a.filename,
            "byte_size": a.byte_size,
        }

    async def _commit(self, db, user_id, ai_id, req):
        col = await self._collection(db, user_id, ai_id, create=True)
        if col.version != req.expected_version:
            raise PortfolioError("VERSION_CONFLICT", "Portfolio changed; reread its version")
        current = (
            (
                await db.execute(
                    select(PortfolioWork).where(PortfolioWork.ai_instance_id == ai_id, PortfolioWork.user_id == user_id)
                )
            )
            .scalars()
            .all()
        )
        entries = req.works
        ids = [e.id for e in entries if e.id]
        clients = [e.client_id for e in entries]
        if len(set(ids)) != len(ids) or len(set(clients)) != len(clients):
            invalid("Duplicate work id or client_id in commit")
        if set(ids) != {w.id for w in current}:
            invalid("Commit must include every existing work, including archived works")
        by_id = {w.id: w for w in current}
        publication = req.enabled and not col.enabled
        excluded = {"client_id", "id", "expected_revision", "visibility", "archived"}
        for e in entries:
            if e.id:
                w = by_id[e.id]
                if e.expected_revision != w.revision:
                    raise PortfolioError("VERSION_CONFLICT", "Work changed; reread its revision")
                content = e.model_dump(mode="json", exclude=excluded | {"title", "summary", "category"})
                publication = publication or (
                    e.visibility == "published"
                    and (
                        w.visibility != "published"
                        or any(getattr(w, k) != getattr(e, k) for k in ("title", "summary", "category"))
                        or w.content != content
                    )
                )
            else:
                publication = publication or e.visibility == "published"
        if publication and not req.confirm_publication:
            raise PortfolioError("OWNER_PUBLICATION_REQUIRED", "Owner explicit publication confirmation is required")
        mapping = {}
        ordered = []
        for e in entries:
            fields = e.model_dump(mode="json", exclude=excluded)
            if e.id:
                w = by_id[e.id]
                same = all(getattr(w, k) == getattr(e, k) for k in ("title", "summary", "category")) and w.content == {
                    k: v for k, v in fields.items() if k not in {"title", "summary", "category"}
                }
                if not same:
                    await self.execute(
                        db,
                        user_id=user_id,
                        ai_instance_id=ai_id,
                        action="update",
                        payload={"work_id": str(w.id), "expected_revision": w.revision, **fields},
                        owner_publication=True,
                    )
            else:
                result = await self.execute(
                    db,
                    user_id=user_id,
                    ai_instance_id=ai_id,
                    action="create",
                    payload={"idempotency_key": e.client_id, **fields},
                    owner_publication=True,
                )
                w = await self._work(db, user_id, ai_id, result["work"]["id"])
            if w.archived != e.archived:
                await self.execute(
                    db,
                    user_id=user_id,
                    ai_instance_id=ai_id,
                    action="archive",
                    payload={"work_id": str(w.id), "expected_revision": w.revision, "archived": e.archived},
                    owner_publication=True,
                )
            if w.visibility != e.visibility:
                await self.execute(
                    db,
                    user_id=user_id,
                    ai_instance_id=ai_id,
                    action="publish" if e.visibility == "published" else "unpublish",
                    payload={"work_id": str(w.id), "expected_revision": w.revision},
                    owner_publication=True,
                )
            mapping[e.client_id] = str(w.id)
            if not e.archived:
                ordered.append(str(w.id))
        col = await self._collection(db, user_id, ai_id)
        await self.execute(
            db,
            user_id=user_id,
            ai_instance_id=ai_id,
            action="reorder",
            payload={"expected_version": col.version, "work_ids": ordered},
            owner_publication=True,
        )
        col = await self._collection(db, user_id, ai_id)
        featured = mapping.get(req.featured_work_id, req.featured_work_id)
        result = await self.execute(
            db,
            user_id=user_id,
            ai_instance_id=ai_id,
            action="settings",
            payload={"expected_version": col.version, "enabled": req.enabled, "featured_work_id": featured},
            owner_publication=True,
        )
        result["client_ids"] = mapping
        return result

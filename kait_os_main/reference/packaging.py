import base64
import io
import json
import logging
import os
import sqlite3
import tempfile
import zipfile
from collections.abc import Mapping
from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

from sqlalchemy import and_, or_, select

from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.db_models.chat_memory import ChatMessage as ChatMessageModel
from kait_os_main.db_models.chat_session import ChatSession as ChatSessionModel
from kait_os_main.db_models.corpus import NeuralImprint as NeuralImprintModel
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.session_image import SessionImage as SessionImageModel
from kait_os_main.services.system.authn import get_current_active_user

router = APIRouter()


def _strip_secrets(config: dict) -> dict:
    if not isinstance(config, dict):
        return {}
    redacted = dict(config)
    for k in ["api_key", "api_base", "bearer", "authorization"]:
        if k in redacted:
            redacted[k] = None
    return redacted


async def _build_manifest(db: AsyncSession, ai_instance_id: UUID) -> dict:
    ai = await crud_cognitive_architecture.get_ai_instance_with_processors(db, ai_instance_id)
    if not ai or not ai.get("processors"):
        raise HTTPException(status_code=404, detail="AI 인스턴스를 찾을 수 없거나 파이프라인이 비어 있습니다.")
    processors = []
    for p in ai["processors"]:
        processors.append(
            {
                "id": str(p.processor_id),
                "name": p.name,
                "type": p.processor_type,
                "config": _strip_secrets(getattr(p, "config", {}) or {}),
                "perception_pipeline": [str(x) for x in (p.perception_pipeline or [])],
                "allowed_tools": list(getattr(p, "allowed_tools", []) or []),
            }
        )
    manifest = {
        "schema_version": "1.0.0",
        "package_meta": {
            "created_at": datetime.utcnow().isoformat() + "Z",
            "kait_os_main_version": os.getenv("KAIT_OS_MAIN_VERSION", "unknown"),
        },
        "ai_instance": {
            "id": str(ai_instance_id),
            "name": ai["instance"].name if ai.get("instance") else "AI",
            "description": ai["instance"].description if ai.get("instance") else None,
            "cognitive_pipeline": ai["instance"].cognitive_pipeline if ai.get("instance") else {},
        },
        "processors": processors,
    }
    return manifest


def _write_sqlite(rows: list[dict], schema_sql: str) -> bytes:
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "db.sqlite")
        conn = sqlite3.connect(path)
        cur = conn.cursor()
        cur.executescript(schema_sql)
        if rows:
            # assume table name 'items' with generic columns (key/value JSON)
            cur.execute("CREATE TABLE IF NOT EXISTS items (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            for r in rows:
                _id = r.get("id") or r.get("session_id") or r.get("imprint_id") or r.get("message_id") or str(len(rows))
                cur.execute("INSERT INTO items (id, payload) VALUES (?, ?)", (_id, json.dumps(r)))
        conn.commit()
        conn.close()
        return open(path, "rb").read()


async def _build_corpus_sqlite(
    db: AsyncSession, ai_instance_id: UUID, user_id: UUID, pipeline_processor_ids: list[str]
) -> bytes:
    schema_sql = """
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS imprints (
      imprint_id TEXT PRIMARY KEY,
      user_id TEXT,
      processor_id TEXT,
      name TEXT,
      imprint_type TEXT,
      content TEXT,
      is_on INTEGER,
      created_at TEXT
    );
    """
    # 관련 프로세서에 소속된 인프린트만 덤프
    rows = []
    try:
        q = select(NeuralImprintModel).where(
            and_(
                NeuralImprintModel.user_id == user_id,
                or_(
                    NeuralImprintModel.processor_id == None, NeuralImprintModel.processor_id.in_(pipeline_processor_ids)
                ),
            )
        )
        res = await db.execute(q)
        for n in res.scalars().all():
            rows.append(
                {
                    "imprint_id": str(getattr(n, "imprint_id", "")),
                    "user_id": str(getattr(n, "user_id", "")) if getattr(n, "user_id", None) else None,
                    "processor_id": str(getattr(n, "processor_id", "")) if getattr(n, "processor_id", None) else None,
                    "name": getattr(n, "name", ""),
                    "imprint_type": getattr(n, "imprint_type", ""),
                    "content": getattr(n, "content", ""),
                    "is_on": 1 if getattr(n, "is_on", False) else 0,
                    "created_at": getattr(n, "created_at", None).isoformat()
                    if getattr(n, "created_at", None)
                    else None,
                }
            )
    except Exception as e:
        logger.warning(f"Failed to export corpus imprints: {e}")

    # build sqlite
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "corpus.sqlite")
        conn = sqlite3.connect(path)
        cur = conn.cursor()
        cur.executescript(schema_sql)
        for r in rows:
            cur.execute(
                "INSERT OR REPLACE INTO imprints (imprint_id,user_id,processor_id,name,imprint_type,content,is_on,created_at) VALUES (?,?,?,?,?,?,?,?)",
                (
                    r.get("imprint_id"),
                    r.get("user_id"),
                    r.get("processor_id"),
                    r.get("name"),
                    r.get("imprint_type"),
                    r.get("content"),
                    r.get("is_on"),
                    r.get("created_at"),
                ),
            )
        conn.commit()
        conn.close()
        return open(path, "rb").read()


async def _build_memory_sqlite(
    db: AsyncSession, ai_instance_id: UUID, user_id: UUID
) -> tuple[bytes, list[tuple[str, bytes]]]:
    schema = """
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS sessions (
      session_id TEXT PRIMARY KEY,
      name TEXT,
      summary TEXT,
      created_at TEXT,
      updated_at TEXT
    );
    CREATE TABLE IF NOT EXISTS messages (
      message_id TEXT PRIMARY KEY,
      session_id TEXT,
      sender_type TEXT,
      content TEXT,
      message_order INTEGER,
      processing_time_ms INTEGER,
      timestamp TEXT
    );
    CREATE TABLE IF NOT EXISTS message_attachments (
      id TEXT PRIMARY KEY,
      message_id TEXT,
      filename TEXT,
      mime TEXT,
      file_path TEXT
    );
    CREATE TABLE IF NOT EXISTS session_images (
      image_id TEXT PRIMARY KEY,
      session_id TEXT NOT NULL,
      user_id TEXT,
      filename TEXT,
      mime TEXT,
      image_base64 TEXT NOT NULL,
      created_at TEXT
    );
    """
    attachments_to_write: list[tuple[str, bytes]] = []

    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "memory.sqlite")
        conn = sqlite3.connect(path)
        cur = conn.cursor()
        cur.executescript(schema)
        # 세션
        sess_q = select(ChatSessionModel).where(
            and_(ChatSessionModel.ai_instance_id == ai_instance_id, ChatSessionModel.user_id == user_id)
        )
        sess_res = await db.execute(sess_q)
        sessions = sess_res.scalars().all()
        for s in sessions:
            cur.execute(
                "INSERT OR REPLACE INTO sessions (session_id,name,summary,created_at,updated_at) VALUES (?,?,?,?,?)",
                (
                    str(getattr(s, "session_id", "")),
                    getattr(s, "name", None),
                    getattr(s, "summary", None),
                    getattr(s, "created_at", None).isoformat() if getattr(s, "created_at", None) else None,
                    getattr(s, "updated_at", None).isoformat() if getattr(s, "updated_at", None) else None,
                ),
            )
        # 메시지
        for s in sessions:
            msg_q = select(ChatMessageModel).where(and_(ChatMessageModel.session_id == s.session_id))
            msg_res = await db.execute(msg_q)
            messages = msg_res.scalars().all()
            for m in messages:
                cur.execute(
                    "INSERT OR REPLACE INTO messages (message_id,session_id,sender_type,content,message_order,processing_time_ms,timestamp) VALUES (?,?,?,?,?,?,?)",
                    (
                        str(getattr(m, "message_id", "")),
                        str(getattr(m, "session_id", "")),
                        getattr(m, "sender_type", ""),
                        getattr(m, "content", ""),
                        getattr(m, "message_order", 0),
                        getattr(m, "processing_time_ms", None),
                        getattr(m, "created_at", None).isoformat() if getattr(m, "created_at", None) else None,
                    ),
                )
                # 첨부 파일(메시지 메타 내 attachments)
                atts = getattr(m, "attachments", None) or []
                for idx, att in enumerate(atts):
                    try:
                        filename = att.get("filename") or f"att-{m.message_id}-{idx}"
                        mime = att.get("mime") or "application/octet-stream"
                        b64 = att.get("content_base64")
                        if b64:
                            raw = base64.b64decode(b64)
                            rel = f"files/attachments/{m.session_id}/{str(m.message_id)}-{idx}-{filename}"
                            cur.execute(
                                "INSERT OR REPLACE INTO message_attachments (id,message_id,filename,mime,file_path) VALUES (?,?,?,?,?)",
                                (f"{m.message_id}-{idx}", str(m.message_id), filename, mime, rel),
                            )
                            attachments_to_write.append((rel, raw))
                    except Exception as e:
                        logger.debug(f"Skipping attachment {idx} in message {m.message_id}: {e}")
                        continue
        # 세션 이미지(영구 이미지)
        img_q = select(SessionImageModel).where(
            and_(
                SessionImageModel.user_id == user_id, SessionImageModel.session_id.in_([s.session_id for s in sessions])
            )
        )
        img_res = await db.execute(img_q)
        for img in img_res.scalars().all():
            try:
                filename = getattr(img, "filename", None)
                image_base64 = str(getattr(img, "image_base64", "") or "")
                if not image_base64:
                    raise ValueError("SessionImage.image_base64 is required")
                cur.execute(
                    "INSERT OR REPLACE INTO session_images "
                    "(image_id,session_id,user_id,filename,mime,image_base64,created_at) VALUES (?,?,?,?,?,?,?)",
                    (
                        str(getattr(img, "image_id", "")),
                        str(getattr(img, "session_id", "")),
                        str(getattr(img, "user_id", "")) if getattr(img, "user_id", None) else None,
                        filename,
                        getattr(img, "mime", None),
                        image_base64,
                        getattr(img, "created_at", None).isoformat() if getattr(img, "created_at", None) else None,
                    ),
                )
                try:
                    raw = base64.b64decode(image_base64, validate=True)
                except Exception:
                    raw = None
                if raw:
                    archive_name = filename or "image"
                    rel = f"files/attachments/{str(img.session_id)}/image-{str(img.image_id)}-{archive_name}"
                    attachments_to_write.append((rel, raw))
            except Exception as e:
                logger.debug(f"Skipping session image {getattr(img, 'image_id', 'unknown')}: {e}")
                continue
        conn.commit()
        conn.close()
        with open(path, "rb") as archive_file:
            return archive_file.read(), attachments_to_write


def _parse_archive_datetime(value: object) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


async def restore_session_images_from_memory_sqlite(
    db: AsyncSession,
    memory_sqlite: bytes,
    *,
    target_user_id: UUID,
    session_id_map: Mapping[UUID | str, UUID | str] | None = None,
    preserve_image_ids: bool = True,
) -> list[SessionImageModel]:
    """Restore archived SessionImage rows without owning commit or rollback.

    The archive must use the canonical ORM column names ``image_base64`` and
    ``mime``. Session identities may be remapped by the caller, while every row
    is explicitly attributed to ``target_user_id`` rather than trusting an
    archived user identity.
    """
    normalized_session_map = {str(source): UUID(str(target)) for source, target in (session_id_map or {}).items()}
    restored: list[SessionImageModel] = []

    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "memory.sqlite")
        with open(path, "wb") as archive_file:
            archive_file.write(memory_sqlite)
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(session_images)").fetchall()}
            required = {"image_id", "session_id", "filename", "mime", "image_base64", "created_at"}
            missing = sorted(required - columns)
            if missing:
                raise ValueError(f"session_images archive is missing canonical columns: {', '.join(missing)}")
            rows = conn.execute(
                "SELECT image_id,session_id,filename,mime,image_base64,created_at FROM session_images ORDER BY image_id"
            ).fetchall()
        finally:
            conn.close()

    for image_id, source_session_id, filename, mime, image_base64, created_at in rows:
        source_session_key = str(source_session_id)
        mapped_session_id = normalized_session_map.get(source_session_key)
        target_session_id = mapped_session_id if mapped_session_id is not None else UUID(source_session_key)
        restored_image = SessionImageModel(
            image_id=UUID(str(image_id)) if preserve_image_ids else uuid4(),
            session_id=target_session_id,
            user_id=target_user_id,
            filename=filename,
            mime=mime,
            image_base64=image_base64,
        )
        parsed_created_at = _parse_archive_datetime(created_at)
        if parsed_created_at is not None:
            restored_image.created_at = parsed_created_at
        db.add(restored_image)
        restored.append(restored_image)

    if restored:
        await db.flush()
    return restored


@router.get("/ai-instances/{ai_instance_id}/package")
async def package_ai_instance(
    ai_instance_id: UUID, db: AsyncSession = Depends(get_db), current_user=Depends(get_current_active_user)
):
    # 소유권 검증은 crud에서 처리되었다고 가정(필요 시 보강)
    manifest = await _build_manifest(db, ai_instance_id)
    # 파이프라인 프로세서 ID 목록 추출 (그래프에서)
    pipeline_graph = manifest["ai_instance"].get("cognitive_pipeline") or {}
    pipeline_processor_ids = []
    if isinstance(pipeline_graph, dict):
        nodes = pipeline_graph.get("nodes", {})
        for node in nodes.values():
            if node.get("processor_id"):
                pipeline_processor_ids.append(node["processor_id"])
    corpus_bytes = await _build_corpus_sqlite(db, ai_instance_id, current_user.user_id, pipeline_processor_ids)
    memory_bytes, file_assets = await _build_memory_sqlite(db, ai_instance_id, current_user.user_id)

    def streamer():
        with io.BytesIO() as bio:
            with zipfile.ZipFile(bio, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
                zf.writestr("db/corpus.sqlite", corpus_bytes)
                zf.writestr("db/memory.sqlite", memory_bytes)
                # files/attachments/* 추가
                for rel, data in file_assets:
                    zf.writestr(rel, data)
            bio.seek(0)
            chunk = bio.read(8192)
            while chunk:
                yield chunk
                chunk = bio.read(8192)

    filename = f"{manifest['ai_instance']['name'] or 'ai'}.kaitai".replace(" ", "_")
    headers = {"Content-Disposition": f"attachment; filename={filename}"}
    return StreamingResponse(streamer(), media_type="application/zip", headers=headers)

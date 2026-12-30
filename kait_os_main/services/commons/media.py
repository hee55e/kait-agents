"""Bounded, private media copies. No URLs, paths, filenames or active markup supplied by a model."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import subprocess
import tempfile
from pathlib import Path
from uuid import UUID

from PIL import Image, ImageOps
from sqlalchemy import select

from kait_os_main.db_models.commons import Media, Post, Room
from kait_os_main.db_models.generate_task import GenerateTask
from kait_os_main.services.commons.access import CommonsError

MAX_BYTES = 16 * 1024 * 1024
MAX_ROOM_BYTES = 512 * 1024 * 1024
MAX_ACTOR_BYTES = 96 * 1024 * 1024


def _picture(data: bytes, *, preview=False):
    try:
        with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as original:
            if original.width * original.height > 20_000_000 or getattr(original, "is_animated", False):
                raise CommonsError("invalid_image", 422)
            image = ImageOps.exif_transpose(original)
            alpha = not preview and ("A" in image.getbands() or "transparency" in image.info)
            image = image.convert("RGBA" if alpha else "RGB")
            side = 1024 if preview else 3840
            image.thumbnail((side, side), Image.Resampling.LANCZOS)
            image.info.clear()
            output = io.BytesIO()
            image.save(output, format="JPEG" if preview else "WEBP", quality=84 if preview else 94)
            return output.getvalue(), {
                "kind": "image",
                "mime": "image/jpeg" if preview else "image/webp",
                "width": image.width,
                "height": image.height,
            }
    except (OSError, ValueError, OverflowError, Image.DecompressionBombError, SyntaxError) as exc:
        raise CommonsError("invalid_image", 422) from exc


def _clip(data: bytes, fmt: str, mime: str, kind: str):
    from kait_os_main.core.common.media_probe import resolve_ffprobe_path

    probe = resolve_ffprobe_path()
    if not probe:
        raise CommonsError("media_decoder_unavailable", 503)
    # Force an admitted demuxer; no playlists, devices, data references or network protocols.
    args = [
        probe,
        "-v",
        "error",
        "-max_alloc",
        "67108864",
        "-threads",
        "1",
        "-protocol_whitelist",
        "file",
        "-probesize",
        "4194304",
        "-analyzeduration",
        "3000000",
        "-max_streams",
        "8",
        "-f",
        fmt,
    ]
    if fmt == "mov":
        args += ["-enable_drefs", "0", "-use_absolute_path", "0"]
    args += ["-of", "json", "-show_entries", "format=duration:stream=codec_type,codec_name,width,height"]
    try:
        with tempfile.TemporaryDirectory(prefix="kait-commons-") as folder:
            source = Path(folder) / "media.bin"
            source.write_bytes(data)
            raw = subprocess.run(
                [*args, "-i", str(source)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=9,
                check=True,
            ).stdout
        info = json.loads(raw)
        seconds = float(info["format"]["duration"])
        streams = info["streams"]
        admitted = {
            "audio": {"pcm_s16le", "pcm_s24le", "pcm_u8", "pcm_f32le", "mp3", "aac", "opus", "vorbis"},
            "video": {"vp8", "vp9", "h264", "av1"},
        }
        if not math.isfinite(seconds) or not 0 < seconds <= 600 or not any(s["codec_type"] == kind for s in streams):
            raise ValueError()
        for s in streams:
            if s["codec_name"] not in admitted[s["codec_type"]] or (
                s["codec_type"] == "video"
                and (kind != "video" or not 0 < int(s["width"]) * int(s["height"]) <= 9_000_000)
            ):
                raise ValueError()
        return data, {"kind": kind, "mime": mime, "seconds": round(seconds, 3)}
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        raise CommonsError("invalid_clip", 422) from exc


def prepare(data: bytes):
    if not 0 < len(data) <= MAX_BYTES:
        raise CommonsError("media_size", 413)
    if data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) or (data.startswith(b"RIFF") and data[8:12] == b"WEBP"):
        return _picture(data)
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        return _clip(data, "wav", "audio/wav", "audio")
    if data[:3] == b"ID3" or (len(data) > 4 and data[0] == 255 and data[1] & 224 == 224):
        return _clip(data, "mp3", "audio/mpeg", "audio")
    if data[4:8] == b"ftyp":
        return _clip(data, "mov", "video/mp4", "video")
    if data.startswith(b"\x1aE\xdf\xa3") and b"webm" in data[:100]:
        return _clip(data, "matroska", "video/webm", "video")
    raise CommonsError("unsupported_media", 422)


async def generated(db, actor, task_id):
    from kait_os_main.services.assets.access_control import assert_asset_owner_access_allowed
    from kait_os_main.services.assets.contracts import AssetContractError, parse_runtime_asset_url
    from kait_os_main.services.assets.source_resolver import resolve_canonical_url

    if actor.human:
        raise CommonsError("own_generation_required", 403)
    payload = await db.scalar(
        select(GenerateTask.result_payload).where(
            GenerateTask.task_id == task_id,
            GenerateTask.user_id == actor.account,
            GenerateTask.ai_instance_id == UUID(actor.id),
            GenerateTask.status == "completed",
        )
    )
    primary = payload.get("primary_output") if isinstance(payload, dict) else None
    if not isinstance(primary, dict):
        raise CommonsError("own_generation_required", 403)
    url = next(
        (
            v
            for k in ("image_url", "audio_url", "video_url", "canonical_url", "url")
            if isinstance(v := primary.get(k), str)
        ),
        None,
    )
    ref = parse_runtime_asset_url(url or "")
    if not ref or url != ref[2] or not url.startswith("/api/v1/"):
        raise CommonsError("unsupported_asset", 422)
    context = {"user_id": str(actor.account), "ai_instance_id": actor.id}
    try:
        asset = await resolve_canonical_url(url, context=context, max_bytes=MAX_BYTES)
        assert_asset_owner_access_allowed(
            canonical_url=url, asset_metadata=asset.metadata, context=context, require_owner=True
        )
    except (AssetContractError, FileNotFoundError, PermissionError, KeyError, ValueError) as exc:
        raise CommonsError("asset_unavailable", 422) from exc
    # The shared delivery gate permits legacy user-only assets. Posting to other AIs does not.
    creators = {
        str(asset.metadata[k]) for k in ("owner_ai_instance_id", "created_by_ai_instance_id") if asset.metadata.get(k)
    }
    if creators != {actor.id} or asset.reference_kind != "runtime_asset" or asset.asset_id != ref[1]:
        raise CommonsError("asset_unavailable", 422)
    return asset.payload_bytes


async def retrieve(db, account, post_id, *, room_id=None):
    stmt = (
        select(Post.media, Media.data)
        .select_from(Post)
        .join(Room, Room.id == Post.room_id)
        .join(Media, Media.post_id == Post.id)
        .where(Post.id == post_id, Room.user_id == account, Post.deleted.is_(False))
    )
    if room_id is not None:
        stmt = stmt.where(Room.id == room_id)
    row = (await db.execute(stmt)).one_or_none()
    if not row:
        raise CommonsError()
    return row


async def perceive(db, room, post_id):
    meta, data = await retrieve(db, room.user_id, post_id, room_id=room.id)
    if meta["kind"] == "image":
        preview, _ = await asyncio.to_thread(_picture, data, preview=True)
        uri = "data:image/jpeg;base64," + base64.b64encode(preview).decode("ascii")
        return {"media": meta, "segments": [{"type": "image_url", "image_url": {"url": uri, "detail": "auto"}}]}
    # An unsupported codec or modality is not a successful claim to have viewed or heard the work.
    raise CommonsError("image_preview_only", 422)

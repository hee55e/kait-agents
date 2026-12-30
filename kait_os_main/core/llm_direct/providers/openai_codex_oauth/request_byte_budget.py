"""Codex-local outgoing JSON budget; not an assertion of an upstream limit.

Preserve all audio samples and prefer full image resolution on the wire copy.
Resize from originals without another generation of lossy JPEG compression.
Only when compression cannot suffice may verified replayable media become references.
Never mutate stored history or shared provider configuration.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import math
import os
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from io import BytesIO
from threading import Lock, Semaphore
from typing import Any

from kait_os_main.utils.json_utils import safe_json_dumps

from .lossless_audio import WAV_PREFIX, reduce_wav_slots
from .media_replay import latest_owner_image_sources, project_replay
from .wire_images import WireImages


def _env_positive_int(name: str, default: int) -> int:
    """Read a positive integer override, ignoring unset or unusable values."""
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        value = int(raw.strip())
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


# Local conservative envelope below the observed successful 16,048,312-byte
# request. This is independent of receive max_size and model token capacity.
# Overridable per deployment: the default is a measured envelope, not a fact
# about the provider, so it must not require a source edit to retune.
CODEX_REQUEST_BYTE_BUDGET = _env_positive_int(
    "KAIT_OPENAI_CODEX_OAUTH_WEBSOCKET_REQUEST_BYTE_BUDGET", 15 * 1024 * 1024
)
# The managed image reader can preserve 30,000 32x32 patches. Do not skip
# those sources when they most need resizing. Above 16 MP allow only serial
# downscaling, not a full-size WebP encode plus pixel comparison or fan-out.
_MAX_FULL_ENCODE_PIXELS = 16_777_216
_MAX_IMAGE_PIXELS = 30_000 * 32**2
_MAX_REQUEST_IMAGE_PIXELS = 67_108_864
_MAX_UNIQUE_IMAGES = 128
# Keep the existing encoded-input bound independent of the resize allowance.
_MAX_INLINE_IMAGE_CHARS = _MAX_FULL_ENCODE_PIXELS * 4 * 4 // 3 + 4096
_BUDGET_DOWNSCALE_LADDER = (2048, 1600, 1280, 1024, 768, 512)
# Only older tool observations may cross the normal floor, and only if
# the full normal pass would otherwise reject the entire conversation.
_HISTORY_PREVIEW_EDGES = (448, 384, 320, 256)
# Round required savings, not the admission ceiling. A 1/64 band absorbs
# modest tool/text growth without preemptively stepping down a resolution.
_HISTORY_PREVIEW_BANDS = 64
# Growth arrives at the tail, so a resize that stops exactly at the ceiling is
# re-triggered by the very next iteration -- and every re-trigger rewrites an
# item inside the cached prefix. Once a step-down is unavoidable, take enough
# room for the next few steps instead of one.
_STICKY_HEADROOM_BANDS = 16
_PNG = "data:image/png;base64,"
_JPEG = "data:image/jpeg;base64,"
# Ordinary optimized tool observations carry JFIF container fields. Do not
# silently strip EXIF orientation, ICC profiles or other embedded metadata.
_JPEG_CONTAINER_FIELDS = frozenset({"jfif", "jfif_version", "jfif_unit", "jfif_density", "progressive", "progression"})
_IMAGE_ERRORS = (ImportError, OSError, ValueError, KeyError, binascii.Error, Warning)


# In a long media loop the same JPEG can be larger after lossless encoding at
# every intermediate size. Remember only *proven misses* for the same scoped
# source/edge. No pixels, URLs, request identity or derivatives survive here.
_MISS_CAP = 4096
_resize_misses: OrderedDict[tuple[bytes, int], None] = OrderedDict()
_miss_lock = Lock()

# A derivative chosen once must stay byte-identical on later requests. The
# cached prefix is every item before the newest one, so re-deriving an older
# image at another edge (or reverting it to its original) rewrites an item
# inside that prefix and drops every cached token after it. Remember only the
# chosen edge per scoped source; never the URL, pixels or derivative bytes.
_STICKY_CAP = 4096
_sticky_edges: OrderedDict[bytes, int] = OrderedDict()
_sticky_lossless: OrderedDict[bytes, int] = OrderedDict()
_sticky_lock = Lock()


def _lossless_method(fingerprint: bytes, *, read_only: bool = False) -> int | None:
    with _sticky_lock:
        if fingerprint in _sticky_lossless:
            if not read_only:
                _sticky_lossless.move_to_end(fingerprint)
            return _sticky_lossless[fingerprint] or 0
        return None


def _remember_sticky_lossless(fingerprint: bytes, method: int) -> None:
    with _sticky_lock:
        _sticky_lossless[fingerprint] = method
        _sticky_lossless.move_to_end(fingerprint)
        if len(_sticky_lossless) > _STICKY_CAP:
            _sticky_lossless.popitem(last=False)


def _sticky_edge(fingerprint: bytes, *, read_only: bool = False) -> int | None:
    with _sticky_lock:
        edge = _sticky_edges.get(fingerprint)
        if edge is not None and not read_only:
            _sticky_edges.move_to_end(fingerprint)
        return edge


def _remember_sticky_edge(fingerprint: bytes, edge: int) -> None:
    with _sticky_lock:
        _sticky_edges[fingerprint] = edge
        _sticky_edges.move_to_end(fingerprint)
        if len(_sticky_edges) > _STICKY_CAP:
            _sticky_edges.popitem(last=False)


def _source_fingerprints(scope: object) -> dict[str, bytes] | None:
    """Scoped identity for one conversation; no affinity without a scope."""
    if not isinstance(scope, str) or not (0 < len(scope) <= 128):
        return None
    return _Fingerprints(hashlib.sha256(scope.encode("utf-8")).digest())


class _Fingerprints(dict):
    def __init__(self, seed: bytes) -> None:
        super().__init__()
        self._seed = seed

    def for_source(self, source: str) -> bytes:
        known = self.get(source)
        if known is None:
            known = hashlib.sha256(self._seed + source.encode("ascii")).digest()
            self[source] = known
        return known


def _known_miss(key: tuple[bytes, int], *, record: bool = False, read_only: bool = False) -> bool:
    with _miss_lock:
        if key in _resize_misses:
            if not read_only:
                _resize_misses.move_to_end(key)
            return True
        if record:
            _resize_misses[key] = None
            if len(_resize_misses) > _MISS_CAP:
                _resize_misses.popitem(last=False)
        return False


class CodexRequestByteBudgetExceeded(ValueError):  # noqa: N818 - names the admission outcome
    """Nothing was sent; the required context could not fit the local policy."""

    def __init__(self, receipt: dict[str, int]) -> None:
        self.receipt = receipt
        super().__init__(
            "Codex request exceeds local outgoing byte budget after bounded media preparation "
            f"({receipt['codex_websocket_request_bytes']} > {receipt['codex_websocket_request_byte_budget']} bytes); "
            "required context preserved, request not sent."
        )


def _serialize(body: dict[str, Any]) -> str:
    return safe_json_dumps(body, ensure_ascii=False, separators=(",", ":"))


def _eligible_pixels(image: Any, raw: bytes, *, png: bool, remaining: int) -> int:
    """Use the same pre-decode guard at full size and on every resize pass."""
    pixels = image.width * image.height
    if not 0 < pixels <= min(_MAX_IMAGE_PIXELS, remaining) or getattr(image, "n_frames", 1) != 1:
        return 0
    if png:
        # Pillow can expose a 16-bit RGB PNG as RGB at reduced precision.
        if (image.format != "PNG" or image.mode not in {"RGB", "RGBA"} or image.info
                or raw[24:26] not in {b"\x08\x02", b"\x08\x06"}):
            return 0
    elif (image.format != "JPEG" or image.mode not in {"L", "RGB"}
          or not _JPEG_CONTAINER_FIELDS.issuperset(image.info)):
        return 0
    return pixels


def _png_input(url: str, remaining: int) -> tuple[bytes, int]:
    """Reserve the current original, in order, before lookup or parallel decode."""
    if not url.startswith(_PNG) or len(url) > _MAX_INLINE_IMAGE_CHARS:
        return b"", 0
    try:
        from PIL import Image

        raw = base64.b64decode(url[len(_PNG):], validate=True)
        if raw[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" or raw[24:26] not in {b"\x08\x02", b"\x08\x06"}:
            return b"", 0
        # Reject even before Pillow opens a large IHDR. Do not mutate global
        # warnings filters in concurrent workers.
        pixels = int.from_bytes(raw[16:20], "big") * int.from_bytes(raw[20:24], "big")
        if (not 0 < pixels <= min(_MAX_IMAGE_PIXELS, remaining)
                or Image.MAX_IMAGE_PIXELS is not None and pixels > Image.MAX_IMAGE_PIXELS):
            return b"", 0
        with Image.open(BytesIO(raw), formats=("PNG",)) as image:
            if _eligible_pixels(image, raw, png=True, remaining=remaining) == pixels:
                return raw, pixels
    except _IMAGE_ERRORS:
        pass
    return b"", 0


def _encode_png(raw: bytes, limit: int, methods: tuple[int, ...]) -> tuple[str | None, int]:
    """Only the smallest pixel-exact candidate wins. Quality controls effort."""
    best, selected = None, 0
    try:
        from PIL import Image

        with Image.open(BytesIO(raw), formats=("PNG",)) as image:
            if image.width * image.height > _MAX_FULL_ENCODE_PIXELS:
                return None, 0
            image.load()
            if image.info:  # Includes metadata after IDAT.
                return None, 0
            for method in methods:
                encoded = BytesIO()
                try:
                    image.save(encoded, format="WEBP", lossless=True, exact=True, method=method,
                               quality=75 if method == 3 else 80)
                    data = encoded.getvalue()
                    prefix = "data:image/webp;base64,"
                    if len(prefix) + 4 * ((len(data) + 2) // 3) >= limit:
                        continue
                    with Image.open(BytesIO(data), formats=("WEBP",)) as decoded:
                        if decoded.size != image.size or decoded.convert(image.mode).tobytes() != image.tobytes():
                            continue
                    best = prefix + base64.b64encode(data).decode("ascii")
                    limit, selected = len(best), method
                except _IMAGE_ERRORS:
                    continue
    except _IMAGE_ERRORS:
        pass
    return best, selected


def _smaller_lossless_png(url: str, remaining_pixels: int) -> tuple[str | None, int]:
    raw, pixels = _png_input(url, remaining_pixels)
    return (_encode_png(raw, len(url), (0,))[0] if pixels else None), pixels


# No persistent queue of originals. Only one caller can fan out; the others
# retain the normal single decode path. Four small jobs together can decode
# no more source pixels than one ordinary large image.
_IMAGE_LANES = 4
_IMAGE_FANOUT = Semaphore(1)
_PNG_BATCH_MIN = 256 * 1024


def _small_job(pixels: int, raw_bytes: int) -> bool:
    return pixels <= min(_MAX_IMAGE_PIXELS, _MAX_FULL_ENCODE_PIXELS) // _IMAGE_LANES and raw_bytes <= 8 * 1024 * 1024


def _image_batch(encode, jobs):
    """Evaluate only already-admitted work. Apply results later, in order."""
    if len(jobs) < 2 or not _IMAGE_FANOUT.acquire(blocking=False):
        return [encode(*args) for args in jobs]
    try:
        futures = []
        try:
            with ThreadPoolExecutor(max_workers=len(jobs), thread_name_prefix="codex-image") as pool:
                for args in jobs:
                    futures.append(pool.submit(encode, *args))
        except (OSError, RuntimeError):
            # An optional worker could not start. Drain submitted work before
            # continuing inline. Never silently retry a failure IN a codec.
            pass
        results = [future.result() for future in futures]
        results.extend(encode(*args) for args in jobs[len(futures):])
        return results
    finally:
        _IMAGE_FANOUT.release()


def _compress_png_slots(slots, unpinnable, fingerprints, wire_images, receipt):
    """Admit in serial order. Only pixel-exact encoding can run out of order."""
    remaining = _MAX_REQUEST_IMAGE_PIXELS
    admitted, converted = [], {}
    saved = 0
    memo = wire_images if wire_images and wire_images.enabled and fingerprints is not None else None
    pngs = [s for s in slots if s.startswith(_PNG)]
    pins = {}
    if fingerprints is not None:
        for source in pngs:
            if source not in unpinnable:
                method = _lossless_method(fingerprints.for_source(source), read_only=getattr(wire_images, 'read_only', False))
                if method is not None:
                    pins[source] = method
    # Try both efforts only for substantial batches in a verified loop. Never
    # replace an established encoding or accept a larger form to gain speed.
    dense = bool(memo and sum(len(s) >= _PNG_BATCH_MIN and s not in unpinnable for s in pngs) >= 2)
    jobs = []

    def apply(source, candidate, method):
        nonlocal saved
        if candidate is not None and len(candidate) < len(source):
            parts = slots[source]
            for part in parts:
                part["image_url"] = candidate
            saved += (len(source) - len(candidate)) * len(parts)
            receipt["codex_websocket_lossless_image_replacements"] += len(parts)
            converted[source] = method

    def flush():
        if not jobs:
            return
        results = _image_batch(_encode_png, [(raw, len(s), methods) for s, raw, methods in jobs])
        for (source, _, _), (candidate, method) in zip(jobs, results, strict=True):
            apply(source, candidate, method)
        jobs.clear()

    # Previously accepted full-resolution conversions are restored under the
    # single-image cap. New sources spend the request cap in reverse order.
    for source in (*pins, *(s for s in reversed(pngs) if s not in pins)):
        method = pins.get(source)
        room = _MAX_IMAGE_PIXELS if method is not None else remaining
        if not room:
            break
        if (not memo or source in unpinnable) and not method:
            candidate, pixels = _smaller_lossless_png(source, room)
            if pixels:
                admitted.append(source)
                if method is None:
                    remaining -= pixels
                apply(source, candidate, 0)
            continue
        raw, pixels = _png_input(source, room)
        if not pixels:
            continue
        admitted.append(source)
        if method is None:
            remaining -= pixels
        elif memo:
            candidate = memo.lookup(fingerprints[source], -method)
            if candidate is not None:
                apply(source, candidate, method)
                continue
        small = _small_job(pixels, len(raw))
        methods = (method,) if method is not None else ((0, 3) if dense and small and len(source) >= _PNG_BATCH_MIN else (0,))
        if dense and small:
            jobs.append((source, raw, methods))
            if len(jobs) == _IMAGE_LANES:
                flush()
        else:
            flush()
            apply(source, *_encode_png(raw, len(source), methods))
    flush()
    return admitted, converted, remaining, saved


def _publish_pins(lossless, edges):
    for fingerprint, method in lossless:
        _remember_sticky_lossless(fingerprint, method)
    for fingerprint, edge in edges:
        _remember_sticky_edge(fingerprint, edge)


def _open_raster(raw: bytes, *, png: bool):
    """Respect the deployment's stricter pillow limit without changing global warning filters."""
    from PIL import Image

    try:
        image = Image.open(BytesIO(raw), formats=("PNG" if png else "JPEG",))
    except Image.DecompressionBombError as exc:
        raise ValueError("Image exceeds the decoder limit") from exc
    if Image.MAX_IMAGE_PIXELS is not None and image.width * image.height > Image.MAX_IMAGE_PIXELS:
        image.close()
        raise ValueError("Image exceeds the decoder limit")
    return image


def _jpeg_pixels(url: str, remaining_pixels: int) -> int:
    """Reserve a JPEG's source pixels before the first resize, without loading it."""
    try:
        raw = base64.b64decode(url[len(_JPEG):], validate=True)
        with _open_raster(raw, png=False) as image:
            return _eligible_pixels(image, raw, png=False, remaining=remaining_pixels)
    except _IMAGE_ERRORS:
        return 0


def _page_preview_edge(source: str) -> int | None:
    """One extra rung for already admitted tall/wide PNGs; keep the 2048² area budget."""
    if not source.startswith(_PNG):
        return None
    # Re-read just the IHDR, not a second full raster. An edge is a cache key;
    # never reuse a historical preview rung for a higher-resolution page.
    try:
        header = base64.b64decode(source[len(_PNG):len(_PNG) + 32], validate=True)
    except (ValueError, binascii.Error):
        return None
    if len(header) != 24 or header[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
        return None
    short, long = sorted((int.from_bytes(header[16:20], 'big'), int.from_bytes(header[20:24], 'big')))
    if not short or long < 3 * short:
        return None
    area = _BUDGET_DOWNSCALE_LADDER[0] ** 2
    edge = min(8192, math.isqrt(area * long // short))
    # Bound rounding up of the dependent axis by thumbnail().
    edge = min(edge, area // ((short * edge + long - 1) // long))
    return edge if _BUDGET_DOWNSCALE_LADDER[0] < edge < long else None


def _reduced_image(url: str, max_long_edge: int) -> tuple[str | None, int]:
    """Resize only an admitted original. Keep the resized raster lossless."""
    if not url.startswith((_PNG, _JPEG)) or len(url) > _MAX_INLINE_IMAGE_CHARS:
        return None, 0
    try:
        from PIL import Image

        raw = base64.b64decode(url.split(",", 1)[1], validate=True)
        png = url.startswith(_PNG)
        with _open_raster(raw, png=png) as image:
            pixels = _eligible_pixels(image, raw, png=png, remaining=_MAX_IMAGE_PIXELS)
            if not pixels or max(image.size) <= max_long_edge:
                return None, pixels
            image.load()
            if png and image.info:  # Late ancillary chunks are visible only after decoding.
                return None, pixels
            image.thumbnail((max_long_edge, max_long_edge), Image.Resampling.LANCZOS)
            # In lossless mode quality controls encoding effort, not pixels.
            # Keep the original high-compression PNG/WebP comparison at the
            # normal floor even when more historical preview sizes exist.
            at_floor = max_long_edge in (_BUDGET_DOWNSCALE_LADDER[-1], _HISTORY_PREVIEW_EDGES[-1])
            formats = (
                ("WEBP", {"lossless": True, "exact": True, "method": 4, "quality": 80}
                 if at_floor else {"lossless": True, "exact": True, "method": 0, "quality": 10}),
                ("PNG", {"optimize": at_floor}),
            )
            best: str | None = None
            codec_error = False
            for fmt, options in formats:
                buffer = BytesIO()
                try:
                    image.save(buffer, format=fmt, **options)
                except (KeyError, OSError, ValueError):
                    codec_error = True
                    continue
                data = buffer.getvalue()
                prefix = f"data:image/{fmt.lower()};base64,"
                if len(prefix) + 4 * ((len(data) + 2) // 3) < len(best or url):
                    best = prefix + base64.b64encode(data).decode("ascii")
                if best and not at_floor:
                    break
            # A transient failure is not evidence that this size cannot
            # save bytes. Source pixels were already charged at admission.
            if best is None and codec_error:
                return None, 0
            return best, pixels
    except _IMAGE_ERRORS:
        return None, 0


def _projection_field(item: Any) -> str | None:
    """Return the payload field this transport may rewrite, else None.

    No recursive string matching: arguments, text, reasoning, file payloads and
    tool schemas stay opaque at this boundary.
    """
    if not isinstance(item, dict):
        return None
    if item.get("type") == "function_call_output":
        return "output"
    if item.get("type") in (None, "message") and item.get("role") in ("user", "assistant", "system", "developer"):
        return "content"
    return None


def _media_slots(
    items: list[Any], receipt: dict[str, int],
) -> tuple[dict[str, list[dict[str, Any]]], set[str], set[str], set[str], dict[str, list[dict[str, Any]]]]:
    """Detach typed slots. The strictest use of a shared source wins."""
    slots: dict[str, list[dict[str, Any]]] = {}
    wavs: dict[str, list[dict[str, Any]]] = {}
    protected: set[str] = set()
    unpinnable: set[str] = set()
    recent: set[str] = set()
    # Parallel function outputs form one observation. An unrelated text-only
    # call must not age the last visual evidence out of protection.
    new_batch = True
    for index, item in enumerate(items):
        field = _projection_field(item)
        if field != "output":
            new_batch = True
        if field is None or not isinstance(item.get(field), list):
            continue
        parts = item[field]
        for offset, part in enumerate(parts):
            if not isinstance(part, dict):
                continue
            if part.get("type") == "input_audio":
                audio = part.get("audio_url")
                if isinstance(audio, str) and audio.startswith("data:audio/") and audio.isascii():
                    receipt["codex_websocket_original_inline_audio_bytes"] += len(audio)
                    if (field == "content" and item.get("role") == "user" and audio.startswith(WAV_PREFIX)
                            and "file_id" not in part and "format" not in part):
                        if items[index] is item:
                            items[index] = {**item, field: list(parts)}
                        detached = dict(part)
                        items[index][field][offset] = detached
                        wavs.setdefault(audio, []).append(detached)
                continue
            if part.get("type") != "input_image":
                continue
            url = part.get("image_url")
            if isinstance(url, str) and url.startswith("data:image/") and url.isascii():
                receipt["codex_websocket_original_inline_image_bytes"] += len(url)
            if (not isinstance(url, str) or len(url) > _MAX_INLINE_IMAGE_CHARS
                    or not url.startswith((_PNG, _JPEG)) or not url.isascii()):
                continue
            if len(slots) >= _MAX_UNIQUE_IMAGES and url not in slots:
                continue
            if field == "output":
                if new_batch:
                    recent.clear()
                    new_batch = False
                recent.add(url)
            if field != "output" or part.get("detail") == "original":
                protected.add(url)
            if part.get("detail") == "original":
                # An explicit original-detail use protects every alias. Only
                # the body-only compatibility path may use the normal ladder.
                unpinnable.add(url)
            if items[index] is item:
                items[index] = {**item, field: list(parts)}
            detached = dict(part)
            items[index][field][offset] = detached
            slots.setdefault(url, []).append(detached)
    return slots, slots.keys() - protected - recent, protected, unpinnable, wavs


def prepare_codex_websocket_wire_body(
    body: dict[str, Any], *, source_messages: list[Any] | None = None, provider_config: object = None,
    wire_images: WireImages | None = None, read_only: bool = False,
) -> tuple[str, dict[str, int]]:
    """Count the exact UTF-8 string sent; never alter the canonical request."""
    if read_only is not getattr(wire_images, 'read_only', False):
        raise ValueError('Request measurement requires a read-only image transaction')
    wire = _serialize(body)
    original_bytes = len(wire.encode("utf-8"))
    receipt = {
        "codex_websocket_original_request_bytes": original_bytes,
        "codex_websocket_request_bytes": original_bytes,
        "codex_websocket_request_byte_budget": CODEX_REQUEST_BYTE_BUDGET,
        "codex_websocket_lossless_image_replacements": 0,
        "codex_websocket_resized_image_replacements": 0,
        "codex_websocket_resized_jpeg_replacements": 0,
    }
    if original_bytes <= CODEX_REQUEST_BYTE_BUDGET:
        return wire, receipt
    if not isinstance(body.get("input"), list):
        raise CodexRequestByteBudgetExceeded(receipt)

    items = list(body["input"])
    receipt.update(
        codex_websocket_original_inline_audio_bytes=0,
        codex_websocket_lossless_audio_replacements=0,
        codex_websocket_audio_preparation_errors=0,
        codex_websocket_original_inline_image_bytes=0,
        codex_websocket_history_preview_replacements=0,
    )
    slots, older_tools, protected, unpinnable, wavs = _media_slots(items, receipt)
    saved = reduce_wav_slots(wavs, original_bytes - CODEX_REQUEST_BYTE_BUDGET, receipt)
    receipt["codex_websocket_inline_audio_bytes"] = receipt["codex_websocket_original_inline_audio_bytes"] - saved
    estimated = original_bytes - saved
    # If audio alone exceeds the envelope, even removing every pixel could
    # not help. Resolve only the unavoidable audio excess before changing
    # artwork or pinning derivatives. User uploads stay out of this pass.
    audio_excess = receipt["codex_websocket_inline_audio_bytes"] - CODEX_REQUEST_BYTE_BUDGET
    if audio_excess > 0 and source_messages:
        savings = project_replay(
            body["input"], items, source_messages, provider_config, audio_excess, receipt, tool_audio_only=True,
        )
        receipt["codex_websocket_replay_bytes_saved"] = savings
        estimated -= savings
        if estimated <= CODEX_REQUEST_BYTE_BUDGET:
            wire = _serialize({**body, "input": items})
            receipt["codex_websocket_request_bytes"] = estimated = len(wire.encode("utf-8"))
            if estimated <= CODEX_REQUEST_BYTE_BUDGET:
                return wire, receipt
    slots_order = {url: index for index, url in enumerate(slots)}
    scope = body.get("prompt_cache_key")
    fingerprints = _source_fingerprints(scope)
    # Convert the entire eligible set, not just enough to fit this suffix.
    admitted, converted, remaining, png_saved = _compress_png_slots(
        slots, unpinnable, fingerprints, wire_images, receipt,
    )
    estimated -= png_saved

    small_jpegs = set()
    for source in slots:
        if estimated <= CODEX_REQUEST_BYTE_BUDGET or not remaining:
            break
        if source.startswith(_JPEG) and (pixels := _jpeg_pixels(source, remaining)):
            remaining -= pixels
            admitted.append(source)
            if wire_images and wire_images.enabled and _small_job(pixels, len(source) * 3 // 4):
                small_jpegs.add(source)

    # At each resolution, prefer older observations over changing newer
    # evidence. Grouping by source avoids alias collisions after conversion.
    admitted.sort(key=slots_order.__getitem__)
    if fingerprints is not None:
        # This transport strips caller affinity and binds it to the verified
        # principal/session. Without a scope, repeat the normal preparation.
        for source in admitted:
            fingerprints.for_source(source)
    resized: set[str] = set()
    previews: set[str] = set()
    # The edge a source ends this request at is what later requests must
    # reproduce. Recording it mid-ladder would freeze a size the request then
    # had to undercut, so the step-down would repeat on every later call.
    final_edges: dict[str, int] = {}
    # A source that already has a derivative keeps it. Re-deriving an older
    # image at a smaller edge rewrites an item inside the cached prefix, so
    # every cached token after it is lost; the growth that forced the step is
    # at the tail and must be paid for from sources that have no edge yet.
    # A user-message image is part of the authored request, so it never steps
    # down voluntarily -- but once the ladder has resized it, the next request
    # must reproduce the same bytes. It sits at the head of the cached prefix
    # (measured 2026-12-21 KST turn b073219c: wire item 2 rewritten on every
    # growth step, reported_read 213632 -> 44928 seven times in one turn).
    # An old preview is not permission to shrink a newly active occurrence
    # of the same bytes. Replay provenance takes precedence over cache affinity.
    pinned = {}
    if fingerprints is not None:
        for source in admitted:
            if source not in unpinnable and (not source_messages or source in older_tools):
                edge = _sticky_edge(fingerprints[source], read_only=read_only)
                if edge is not None:
                    pinned[source] = edge

    def reduce_image(source, edge):
        # The caller has already checked source pixels, the current role and
        # this exact rung. Never decide admission from a previous render.
        if wire_images and wire_images.enabled and source not in unpinnable and fingerprints is not None:
            candidate = wire_images.lookup(fingerprints[source], edge)
            if candidate is not None:
                return candidate, 0
        return _reduced_image(source, edge)

    for source, sticky in pinned.items():
        preview = sticky in _HISTORY_PREVIEW_EDGES
        band = max(1, CODEX_REQUEST_BYTE_BUDGET // _HISTORY_PREVIEW_BANDS) if preview else 1
        parts = slots[source]
        current = parts[0]["image_url"]
        candidate, _ = reduce_image(source, sticky)
        if candidate is None or len(candidate) >= len(current):
            continue
        saving = (len(current) - len(candidate)) * len(parts)
        # Same accounting as the ladder: a change made after the request already
        # fits is an optional grouped step. Every pinned source is still
        # restored -- skipping one would rewrite that prefix item back to its
        # original URL.
        if estimated <= CODEX_REQUEST_BYTE_BUDGET:
            if estimated - saving >= CODEX_REQUEST_BYTE_BUDGET - 2 * band:
                receipt["codex_websocket_grouped_preview_replacements"] = (
                    receipt.get("codex_websocket_grouped_preview_replacements", 0) + len(parts)
                )
        estimated -= saving
        for part in parts:
            part["image_url"] = candidate
        resized.add(source)
        final_edges[source] = sticky
        if current != source:
            receipt["codex_websocket_lossless_image_replacements"] -= len(parts)
        receipt["codex_websocket_resized_image_replacements"] += len(parts)
        if source.startswith(_JPEG):
            receipt["codex_websocket_resized_jpeg_replacements"] += len(parts)
        if preview:
            previews.add(source)
            receipt["codex_websocket_history_preview_replacements"] += len(parts)
        receipt["codex_websocket_budget_long_edge"] = sticky
    # Spend historical tool resolution first. Protect the current user and
    # latest observation together: even a tiny old frame can otherwise cause
    # all the new references to be resized before replay is considered.
    def reductions(edge, candidates):
        # Parallelize only work the serial ladder must do. Even if every
        # earlier candidate vanished, would this request still exceed the cap?
        # Re-read estimated after each batch. Never speculate past first fit.
        jobs, possible = [], 0
        for source in candidates:
            if source in pinned or (fingerprints is not None and _known_miss((fingerprints[source], edge), read_only=read_only)):
                continue
            if source not in small_jpegs and jobs:
                yield from zip(jobs, _image_batch(reduce_image, jobs), strict=True)
                jobs, possible = [], 0
            jobs.append((source, edge))
            possible += len(slots[source][0]["image_url"]) * len(slots[source])
            if source not in small_jpegs or len(jobs) == _IMAGE_LANES or estimated - possible <= CODEX_REQUEST_BYTE_BUDGET:
                yield from zip(jobs, _image_batch(reduce_image, jobs), strict=True)
                jobs, possible = [], 0
        if jobs:
            yield from zip(jobs, _image_batch(reduce_image, jobs), strict=True)

    def resize(edge: int, candidates: list[str]) -> None:
        nonlocal estimated
        preview = edge in _HISTORY_PREVIEW_EDGES
        # A new text suffix used to change an earlier image every time the
        # preceding call just barely fit. Group nearby deficits only on the
        # historical pass with verified conversation affinity. The outer loop
        # and the reference fallback always use the actual byte ceiling.
        band = max(1, CODEX_REQUEST_BYTE_BUDGET // _HISTORY_PREVIEW_BANDS) if preview and fingerprints else 1
        target = CODEX_REQUEST_BYTE_BUDGET - (CODEX_REQUEST_BYTE_BUDGET - estimated) % band
        for (source, _), (candidate, checked_pixels) in reductions(edge, candidates):
            parts = slots[source]
            current = parts[0]["image_url"]
            if fingerprints is not None and candidate is None and checked_pixels and not read_only:
                _known_miss((fingerprints[source], edge), record=True)
            if candidate is None or len(candidate) >= len(current):
                continue
            # Both URLs are unescaped ASCII. Never increase size on a later
            # step or spend CPU/resolution once this step already fits.
            saving = (len(current) - len(candidate)) * len(parts)
            if estimated <= CODEX_REQUEST_BYTE_BUDGET:
                # This extra same-tier change is optional; never spend a large
                # image or alias group just to fill a small remainder.
                if estimated - saving < CODEX_REQUEST_BYTE_BUDGET - 2 * band:
                    break
                receipt["codex_websocket_grouped_preview_replacements"] = (
                    receipt.get("codex_websocket_grouped_preview_replacements", 0) + len(parts)
                )
            estimated -= saving
            for part in parts:
                part["image_url"] = candidate
            final_edges[source] = edge
            if source not in resized:
                resized.add(source)
                if current != source:
                    receipt["codex_websocket_lossless_image_replacements"] -= len(parts)
                receipt["codex_websocket_resized_image_replacements"] += len(parts)
                if source.startswith(_JPEG):
                    receipt["codex_websocket_resized_jpeg_replacements"] += len(parts)
            if preview and source not in previews:
                previews.add(source)
                receipt["codex_websocket_history_preview_replacements"] += len(parts)
            receipt["codex_websocket_budget_long_edge"] = edge
            if estimated <= target:
                break

    # If the latest owner images alone exceed the cap, removing every tool
    # observation cannot help. Pay only the unavoidable page rungs first:
    # otherwise successive inspections lose sight of each other on every call.
    # Count each matched URL once, even when it has aliases elsewhere.
    tried_pages = set()
    if source_messages and estimated > CODEX_REQUEST_BYTE_BUDGET:
        required = protected.intersection(latest_owner_image_sources(source_messages))
        owner_bytes = sum(len(slots[s][0]['image_url']) for s in required)
        for source in admitted:
            if owner_bytes <= CODEX_REQUEST_BYTE_BUDGET:
                break
            if source not in required or source in unpinnable:
                continue
            if (page_edge := _page_preview_edge(source)) is not None:
                tried_pages.add(source)
                before = len(slots[source][0]['image_url'])
                resize(page_edge, [source])
                owner_bytes -= before - len(slots[source][0]['image_url'])
    historical = [source for source in admitted if source in older_tools]
    for edge in (*_BUDGET_DOWNSCALE_LADDER, *_HISTORY_PREVIEW_EDGES):
        if estimated <= CODEX_REQUEST_BYTE_BUDGET:
            break
        resize(edge, historical if source_messages or edge in _HISTORY_PREVIEW_EDGES else admitted)

    # Step down pinned history only after exhausting fresh candidates. Once
    # the request fits, optional headroom must not move the cut farther back
    # in history. The first slot of each source also covers all its aliases.
    if estimated > CODEX_REQUEST_BYTE_BUDGET:
        ceiling = CODEX_REQUEST_BYTE_BUDGET - max(1, CODEX_REQUEST_BYTE_BUDGET // _STICKY_HEADROOM_BANDS)
        # With provenance, never push an active user reference through the
        # historical preview floor. Preserve the legacy body-only contract.
        stepdownable = older_tools if source_messages else older_tools | (protected - unpinnable)
        first_step = len(slots)
        for rung in _HISTORY_PREVIEW_EDGES:
            if estimated <= ceiling:
                break
            for source in admitted:
                if estimated <= ceiling:
                    break
                if source not in stepdownable:
                    continue
                sticky = pinned.get(source)
                if sticky is None or sticky <= rung:
                    continue
                if estimated <= CODEX_REQUEST_BYTE_BUDGET and slots_order[source] < first_step:
                    ceiling = CODEX_REQUEST_BYTE_BUDGET
                    break
                candidate, _ = reduce_image(source, rung)
                if candidate is None:
                    continue
                parts = slots[source]
                current = parts[0]["image_url"]
                if len(candidate) >= len(current):
                    continue
                first_step = min(first_step, slots_order[source])
                estimated -= (len(current) - len(candidate)) * len(parts)
                for part in parts:
                    part["image_url"] = candidate
                final_edges[source] = rung
                receipt["codex_websocket_sticky_stepdown_replacements"] = (
                    receipt.get("codex_websocket_sticky_stepdown_replacements", 0) + len(parts)
                )

    if estimated > CODEX_REQUEST_BYTE_BUDGET and source_messages:
        savings = project_replay(
            body["input"], items, source_messages, provider_config, estimated - CODEX_REQUEST_BYTE_BUDGET, receipt,
        )
        receipt["codex_websocket_replay_bytes_saved"] = receipt.get("codex_websocket_replay_bytes_saved", 0) + savings
        estimated -= savings
        if estimated > CODEX_REQUEST_BYTE_BUDGET:
            # No more verified history. Retain the normal resolution ladder
            # for an otherwise indivisible request. A referenced upload is no
            # longer a live slot and cannot be charged a second time.
            live = {id(part) for item in items if (field := _projection_field(item)) and isinstance(item.get(field), list)
                    for part in item[field] if isinstance(part, dict) and part.get("type") == "input_image"}
            active = [source for source in admitted if source not in older_tools and source not in unpinnable
                      and all(id(part) in live for part in slots[source])]
            for source in active:
                if estimated <= CODEX_REQUEST_BYTE_BUDGET:
                    break
                if source not in tried_pages and (page_edge := _page_preview_edge(source)) is not None:
                    resize(page_edge, [source])
            for edge in _BUDGET_DOWNSCALE_LADDER:
                if estimated <= CODEX_REQUEST_BYTE_BUDGET:
                    break
                resize(edge, active)

    if estimated != original_bytes:
        wire = _serialize({**body, "input": items})
        receipt["codex_websocket_request_bytes"] = len(wire.encode("utf-8"))
    if receipt["codex_websocket_request_bytes"] > CODEX_REQUEST_BYTE_BUDGET:
        raise CodexRequestByteBudgetExceeded(receipt)

    # Publish only derivatives still inline after historical reference replay.
    # The delayed callback retains fingerprints and integers, never the slots.
    if not read_only and fingerprints is not None and (converted or final_edges):
        live = {id(part) for item in items if (field := _projection_field(item)) and isinstance(item.get(field), list)
                for part in item[field] if isinstance(part, dict) and part.get("type") == "input_image"}
        lossless, edges = [], []
        for source in admitted:
            if source in unpinnable or not any(id(p) in live for p in slots[source]):
                continue
            fingerprint = fingerprints[source]
            if source in final_edges:
                transform = final_edges[source]
                edges.append((fingerprint, transform))
            elif source in converted:
                transform = -converted[source]
                lossless.append((fingerprint, -transform))
            else:
                continue
            if wire_images is not None:
                wire_images.keep(fingerprint, transform, slots[source][0]["image_url"], CODEX_REQUEST_BYTE_BUDGET)
        if wire_images is None:
            _publish_pins(lossless, edges)
        else:
            wire_images.defer_pins(partial(_publish_pins, tuple(lossless), tuple(edges)))

    return wire, receipt

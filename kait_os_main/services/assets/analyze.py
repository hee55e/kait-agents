from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from typing import Any

from PIL import Image, UnidentifiedImageError

from .contracts import (
    ANALYSIS_PROFILE_BASIC,
    ANALYSIS_PROFILE_LAYOUT_GRID,
    ANALYSIS_PROFILE_PALETTE,
    ASSET_KIND_IMAGE,
    AssetContractError,
    ResolvedAssetSource,
    format_aspect_ratio,
)
from .source_resolver import resolve_source

_MAX_IMAGE_WIDTH = 32_768
_MAX_IMAGE_HEIGHT = 32_768
_MAX_IMAGE_PIXELS = 64_000_000
_MAX_IMAGE_FRAMES = 512
_MAX_IMAGE_DECODED_BYTES = 256 * 1024 * 1024


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"


def _normalize_image(image: Image.Image, *, max_side: int = 64) -> Image.Image:
    rgb = image.convert("RGB")
    width, height = rgb.size
    if max(width, height) <= max_side:
        return rgb
    scale = max_side / max(width, height)
    target = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
    return rgb.resize(target, Image.BILINEAR)


def _dominant_color(pixels: list[tuple[int, int, int]]) -> str:
    if not pixels:
        return "#000000"
    return _rgb_to_hex(Counter(pixels).most_common(1)[0][0])


def _luma(pixel: tuple[int, int, int]) -> float:
    return ((0.299 * pixel[0]) + (0.587 * pixel[1]) + (0.114 * pixel[2])) / 255.0


def _flattened_pixels(image: Image.Image) -> list[tuple[int, int, int]]:
    """Return pixels without warning on current Pillow, preserving older compatibility."""
    get_flattened_data = getattr(image, "get_flattened_data", None)
    if callable(get_flattened_data):
        return list(get_flattened_data())
    return list(image.getdata())


def _estimated_image_channels(mode: str) -> int:
    normalized = str(mode or "").upper()
    if normalized in {"1", "L", "P"}:
        return 1
    if normalized in {"LA", "PA", "I;16", "I;16B", "I;16L"}:
        return 2
    if normalized in {"RGB", "YCbCr", "HSV", "LAB"}:
        return 3
    return 4


def _admit_image_decode(image: Image.Image) -> None:
    width, height = (int(image.size[0]), int(image.size[1]))
    frames = int(getattr(image, "n_frames", 1) or 1)
    pixels = width * height
    decoded_bytes = pixels * _estimated_image_channels(str(getattr(image, "mode", "")))
    if (
        width > _MAX_IMAGE_WIDTH
        or height > _MAX_IMAGE_HEIGHT
        or pixels > _MAX_IMAGE_PIXELS
        or frames > _MAX_IMAGE_FRAMES
        or decoded_bytes > _MAX_IMAGE_DECODED_BYTES
    ):
        raise AssetContractError(
            "Image asset exceeds safe decode limits",
            error_code="asset_decode_too_large",
            detail={
                "width": width,
                "height": height,
                "pixel_count": pixels,
                "frame_count": frames,
                "estimated_decoded_bytes": decoded_bytes,
            },
            status_code=413,
        )


@contextmanager
def _open_image_checked(payload_bytes: bytes) -> Iterator[Image.Image]:
    image: Image.Image | None = None
    try:
        image = Image.open(BytesIO(payload_bytes))

        _admit_image_decode(image)
        image.load()
        yield image
    except AssetContractError:
        raise
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise AssetContractError(
            "Image asset could not be decoded",
            error_code="invalid_asset_content",
            detail={"expected_kind": ASSET_KIND_IMAGE},
        ) from exc
    finally:
        if image is not None:
            image.close()


def ensure_decodable_image_asset(resolved: ResolvedAssetSource) -> None:
    if resolved.asset_kind != ASSET_KIND_IMAGE:
        return
    with _open_image_checked(resolved.payload_bytes):
        return


def render_reference_sheet(inputs: list[bytes | None]) -> tuple[bytes, list[dict[str, Any]]]:
    """Contact print of public stills. Never put URLs or provider titles in derived pixels."""
    from PIL import ImageDraw, ImageFont, ImageOps

    columns = 2 if len(inputs) in (2, 4) else 3
    width, height = 336, 308
    rows = (len(inputs) + columns - 1) // columns
    sheet = Image.new('RGB', (columns * width, rows * height), '#1b2028')
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=17)
    cells: list[dict[str, Any]] = []
    seen: dict[bytes, int] = {}
    for index, raw in enumerate(inputs):
        number = index + 1
        x, y = index % columns * width, index // columns * height
        cell: dict[str, Any] = {'number': number}
        cells.append(cell)
        draw.rectangle((x + 5, y + 4, x + width - 6, y + height - 34), fill='#343940')
        draw.text((x + 9, y + height - 28), f'{number:02}', font=font, fill='#88ded1')
        if raw:
            try:
                with _open_image_checked(raw) as image:
                    if getattr(image, 'n_frames', 1) != 1:
                        raise AssetContractError('Still images only', error_code='not_a_still')
                    cell.update(width=image.width, height=image.height)
                    image.thumbnail((width - 14, height - 42), Image.Resampling.LANCZOS)
                    with ImageOps.exif_transpose(image).convert('RGBA') as tile:
                        tile.thumbnail((width - 14, height - 42), Image.Resampling.LANCZOS)
                        sheet.paste(tile, (x + (width - tile.width) // 2, y + (height - 30 - tile.height) // 2), tile)
                label = f"{cell['width']} x {cell['height']}"
                if raw in seen:
                    cell['same_as'] = seen[raw]
                    label += f'    = {seen[raw]:02}'
                else:
                    seen[raw] = number
                draw.text((x + 46, y + height - 28), label, font=font, fill='#eff3f6')
                continue
            except (AssetContractError, Image.DecompressionBombError) as exc:
                cell['error_code'] = getattr(exc, 'error_code', 'asset_decode_too_large')
        cell['unavailable'] = True
        draw.text((x + 46, y + height - 28), 'Unavailable', font=font, fill='#edbd9a')
    encoded = BytesIO()
    sheet.save(encoded, format='PNG')
    sheet.close()
    return encoded.getvalue(), cells


def render_gif_perception_sheet(payload_bytes: bytes, *, sample_limit: int) -> tuple[bytes, dict[str, Any]] | None:
    """Render a bounded, chronological sample of an animated GIF, not a motion claim."""
    if not payload_bytes.startswith((b"GIF87a", b"GIF89a")):
        return None
    from PIL import ImageDraw

    with _open_image_checked(payload_bytes) as image:
        count = image.n_frames
        if count <= 1:
            return None
        if image.width * image.height * count > 100_000_000:
            raise AssetContractError(
                "Animated GIF exceeds the frame-sheet decode budget",
                error_code="asset_decode_too_large",
                status_code=413,
            )
        sample_count = min(max(2, sample_limit), count)
        selected = {round(k * (count - 1) / (sample_count - 1)) for k in range(sample_count)}
        tile_width, tile_height = 384, 396
        columns = min(3, sample_count)
        rows = (sample_count + columns - 1) // columns
        sheet = Image.new("RGB", (columns * tile_width, rows * tile_height + 26), "#20232a")
        draw = ImageDraw.Draw(sheet)
        draw.text((8, 6), f"GIF: {sample_count} of {count} frames; left to right, top to bottom", fill="white")
        elapsed = 0
        samples = []
        for index in range(count):
            image.seek(index)
            duration = int(image.info.get("duration") or 0)
            if index in selected:
                with image.convert("RGBA") as frame:
                    frame.thumbnail((tile_width - 16, tile_height - 34), Image.Resampling.LANCZOS)
                    x = len(samples) % columns * tile_width
                    y = 26 + len(samples) // columns * tile_height
                    sheet.paste(frame, (x + (tile_width - frame.width) // 2, y + 6 + (tile_height - 34 - frame.height) // 2), frame)
                draw.text((x + 8, y + tile_height - 24), f"Frame {index + 1}/{count} | {elapsed} ms | hold {duration} ms", fill="white")
                samples.append({"frame_number": index + 1, "timestamp_ms": elapsed, "duration_ms": duration})
            elapsed += duration
        encoded = BytesIO()
        sheet.save(encoded, format="PNG")
        sheet.close()
    return encoded.getvalue(), {"frame_count": count, "duration_ms": elapsed, "sampled_frames": samples, "truncated": len(samples) < count}

def build_basic_analysis(resolved: ResolvedAssetSource) -> dict[str, Any]:
    payload: dict[str, Any] = {}

    if resolved.asset_kind != ASSET_KIND_IMAGE:
        return payload

    with _open_image_checked(resolved.payload_bytes) as image:
        width, height = image.size
        payload.update(
            {
                "width": int(width),
                "height": int(height),
                "aspect_ratio": format_aspect_ratio(int(width), int(height)),
            }
        )
    return payload


def build_palette_analysis(resolved: ResolvedAssetSource) -> list[dict[str, Any]]:
    if resolved.asset_kind != ASSET_KIND_IMAGE:
        raise AssetContractError(
            "palette analysis is only supported for image assets",
            error_code="unsupported_analysis_profile",
            detail={"asset_kind": resolved.asset_kind, "profile": ANALYSIS_PROFILE_PALETTE},
        )

    with _open_image_checked(resolved.payload_bytes) as image:
        sample = _normalize_image(image)
        pixels = _flattened_pixels(sample)

    if not pixels:
        return []

    counts = Counter(pixels)
    total = len(pixels)
    return [
        {
            "hex": _rgb_to_hex(color),
            "ratio": round(count / total, 4),
        }
        for color, count in counts.most_common(5)
    ]


def build_layout_grid_analysis(
    resolved: ResolvedAssetSource,
    *,
    rows: int = 3,
    cols: int = 3,
) -> dict[str, Any]:
    if resolved.asset_kind != ASSET_KIND_IMAGE:
        raise AssetContractError(
            "layout_grid analysis is only supported for image assets",
            error_code="unsupported_analysis_profile",
            detail={"asset_kind": resolved.asset_kind, "profile": ANALYSIS_PROFILE_LAYOUT_GRID},
        )

    with _open_image_checked(resolved.payload_bytes) as image:
        width, height = image.size
        rgb = _normalize_image(image, max_side=512)
        sample_width, sample_height = rgb.size
        effective_rows = max(1, min(rows, sample_height))
        effective_cols = max(1, min(cols, sample_width))
        global_pixels = _flattened_pixels(rgb)
        global_luma = sum(_luma(pixel) for pixel in global_pixels) / max(len(global_pixels), 1)
        cells: list[dict[str, Any]] = []
        hotspots: list[dict[str, Any]] = []

        for row in range(effective_rows):
            top = int(round((row * sample_height) / effective_rows))
            bottom = int(round(((row + 1) * sample_height) / effective_rows))
            for col in range(effective_cols):
                left = int(round((col * sample_width) / effective_cols))
                right = int(round(((col + 1) * sample_width) / effective_cols))
                crop = rgb.crop((left, top, max(left + 1, right), max(top + 1, bottom)))
                pixels = _flattened_pixels(crop)
                avg_luma = round(sum(_luma(pixel) for pixel in pixels) / max(len(pixels), 1), 4)
                dominant_hex = _dominant_color(pixels)
                cell = {
                    "row": row,
                    "col": col,
                    "avg_luma": avg_luma,
                    "dominant_hex": dominant_hex,
                }
                cells.append(cell)
                if abs(avg_luma - global_luma) >= 0.25:
                    hotspots.append({"row": row, "col": col, "avg_luma": avg_luma})

    payload: dict[str, Any] = {
        "width": width,
        "height": height,
        "aspect_ratio": format_aspect_ratio(width, height),
        "rows": effective_rows,
        "cols": effective_cols,
        "cells": cells,
    }
    if effective_rows != rows or effective_cols != cols:
        payload["insufficient_resolution"] = True
        payload["requested_rows"] = rows
        payload["requested_cols"] = cols
    if hotspots:
        payload["hotspots"] = hotspots
    return payload


async def analyze_asset(
    *,
    source_kind: str,
    source_value: str,
    profiles: list[str],
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    resolved = await resolve_source(
        source_kind=source_kind,
        source_value=source_value,
        context=context,
    )
    analysis: dict[str, Any] = {}
    for profile in profiles:
        if profile == ANALYSIS_PROFILE_BASIC:
            analysis[ANALYSIS_PROFILE_BASIC] = build_basic_analysis(resolved)
        elif profile == ANALYSIS_PROFILE_PALETTE:
            analysis[ANALYSIS_PROFILE_PALETTE] = build_palette_analysis(resolved)
        elif profile == ANALYSIS_PROFILE_LAYOUT_GRID:
            analysis[ANALYSIS_PROFILE_LAYOUT_GRID] = build_layout_grid_analysis(resolved)
        else:
            raise AssetContractError(
                f"Unsupported analysis profile: {profile}",
                error_code="unsupported_analysis_profile",
                detail={"profile": profile},
            )
    return {
        "asset": resolved.asset_payload(),
        "analysis": analysis,
    }


__all__ = [
    "analyze_asset",
    "build_basic_analysis",
    "build_layout_grid_analysis",
    "build_palette_analysis",
    "ensure_decodable_image_asset",
]

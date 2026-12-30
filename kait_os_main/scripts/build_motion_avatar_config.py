#!/usr/bin/env python3
"""Build a KAIT AiMotionAvatar config from a PetDex-style sprite atlas.

This is the "easy pet creation" glue on top of the sprite-gen skill: once
sprite-gen (or any tool) produces a transparent grid spritesheet, point this at
it and get a ready-to-use motion_avatar config with:

  * auto-detected content_rect (tight character crop, so the pet fills its window
    instead of floating in the sprite's transparent padding),
  * per-row frame counts detected from the sheet's alpha,
  * the codex pet state layout + per-frame breathing/reaction timing.

The standard PetDex v1 layout is an 8x9 grid (frame 192x208) with rows:
  0 idle · 1 running-right · 2 running-left · 3 waving · 4 jumping
  5 failed · 6 waiting · 7 running · 8 review

Hatch-pet v2 keeps those rows and adds rows 9-10 with the 16 clockwise
look-direction cells. Pass ``--rows 11 --sprite-version-number 2`` for v2.

Usage:
  python build_motion_avatar_config.py --sheet path/to/atlas.png \
      --asset-url /api/v1/assets/images/motion_avatars/atlas.png [--scale 1.3]

Prints the config JSON to stdout (paste into an AI instance's motion_avatar, or
into ariaMotionAvatarDefault.ts). Requires Pillow.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

try:
    from PIL import Image
except ImportError:  # pragma: no cover - dependency hint
    sys.stderr.write("Pillow is required: pip install pillow\n")
    raise

# Codex pet standard (tui/src/pets/model.rs default_animations).
STATE_ROWS = {
    "idle": 0,
    "running-right": 1,
    "running-left": 2,
    "waving": 3,
    "jumping": 4,
    "failed": 5,
    "waiting": 6,
    "running": 7,
    "review": 8,
}
CANONICAL_FRAME_COUNTS = {
    "idle": 6,
    "running-right": 8,
    "running-left": 8,
    "waving": 4,
    "jumping": 5,
    "failed": 8,
    "waiting": 6,
    "running": 6,
    "review": 6,
}
V2_ATLAS_SIZE = (1536, 2288)
V2_GRID = (8, 11, 192, 208)
V2_NEUTRAL_LOOK_FRAME = (0, 6)
MAX_FRAME_TRANSITION_MS = 250.0
# (base_ms, final_frame_ms) per state; idle is a bespoke breathing rhythm.
STATE_TIMING = {
    "running-right": (120, 220),
    "running-left": (120, 220),
    "waving": (140, 280),
    "jumping": (140, 280),
    "failed": (140, 240),
    "waiting": (150, 260),
    "running": (120, 220),
    "review": (150, 280),
}
IDLE_RHYTHM = [280, 110, 110, 140, 140, 320]
ALPHA_THRESHOLD = 10
MIN_CELL_PIXELS = 40
PAD = 4


def cell_has_content(px, cw, ch, cx, cy):
    count = 0
    for y in range(0, ch, 2):
        for x in range(0, cw, 2):
            if px[cx * cw + x, cy * ch + y][3] > ALPHA_THRESHOLD:
                count += 1
                if count >= MIN_CELL_PIXELS:
                    return True
    return count >= MIN_CELL_PIXELS


def validate_atlas_occupancy(sheet, cols, rows, cw, ch, *, sprite_version_number):
    """Validate required cells without weakening legacy v1 frame-count support."""
    px = sheet.load()
    for state, row in STATE_ROWS.items():
        if row >= rows:
            raise ValueError(f"standard row {state!r} is missing from the atlas")
        occupied = [cell_has_content(px, cw, ch, col, row) for col in range(cols)]
        if not any(occupied):
            raise ValueError(f"standard row {state!r} is blank")

        if sprite_version_number == 2:
            expected_count = CANONICAL_FRAME_COUNTS[state]
            expected_occupied = [col < expected_count for col in range(cols)]
            if state == "idle":
                # Hatch-pet v2 reserves row 0, column 6 as the neutral look
                # frame. It belongs to the atlas content crop, but it is not a
                # seventh idle animation frame.
                expected_occupied[V2_NEUTRAL_LOOK_FRAME[1]] = True
                if not occupied[V2_NEUTRAL_LOOK_FRAME[1]]:
                    raise ValueError("sprite version 2 neutral look frame (row 0, col 6) is blank")
            if any(not occupied[col] for col in range(expected_count)):
                raise ValueError(f"standard row {state!r} contains an interior frame gap")
            if occupied != expected_occupied:
                raise ValueError(
                    f"standard row {state!r} requires exactly {expected_count} frames for sprite version 2; "
                    f"found unexpected occupied cells"
                )
        else:
            frame_count = sum(occupied)
            expected_leading_run = [True] * frame_count + [False] * (cols - frame_count)
            if occupied != expected_leading_run:
                raise ValueError(f"standard row {state!r} contains an interior frame gap")

    if sprite_version_number != 2:
        return

    for row in (9, 10):
        for col in range(8):
            if not cell_has_content(px, cw, ch, col, row):
                direction_index = (row - 9) * 8 + col
                raise ValueError(
                    f"sprite version 2 look cell {direction_index} (row {row}, col {col}) is blank"
                )


def detect(sheet, cols, rows, cw, ch, *, sprite_version_number):
    px = sheet.load()
    frames_by_row = {}
    ux = uy = 10**9
    vx = vy = -1
    for name, r in STATE_ROWS.items():
        if r >= rows:
            continue
        count = 0
        for c in range(cols):
            has = False
            bx = [10**9, 10**9, -1, -1]
            for y in range(0, ch, 2):
                for x in range(0, cw, 2):
                    if px[c * cw + x, r * ch + y][3] > ALPHA_THRESHOLD:
                        has = True
                        bx[0] = min(bx[0], x)
                        bx[1] = min(bx[1], y)
                        bx[2] = max(bx[2], x)
                        bx[3] = max(bx[3], y)
            if has and (bx[2] - bx[0]) * (bx[3] - bx[1]) > 200:
                count += 1
                ux, uy = min(ux, bx[0]), min(uy, bx[1])
                vx, vy = max(vx, bx[2]), max(vy, bx[3])
        frames_by_row[name] = (
            CANONICAL_FRAME_COUNTS[name]
            if sprite_version_number == 2
            else max(1, count)
        )
    # V2 look rows do not participate in frames_by_row, but their silhouettes
    # still belong to the atlas-wide content crop.
    for r in range(len(STATE_ROWS), rows):
        for c in range(cols):
            bx = [10**9, 10**9, -1, -1]
            for y in range(0, ch, 2):
                for x in range(0, cw, 2):
                    if px[c * cw + x, r * ch + y][3] > ALPHA_THRESHOLD:
                        bx[0] = min(bx[0], x)
                        bx[1] = min(bx[1], y)
                        bx[2] = max(bx[2], x)
                        bx[3] = max(bx[3], y)
            if bx[2] >= bx[0] and bx[3] >= bx[1]:
                ux, uy = min(ux, bx[0]), min(uy, bx[1])
                vx, vy = max(vx, bx[2]), max(vy, bx[3])
    if vx < 0:
        content_rect = {"x": 0, "y": 0, "width": cw, "height": ch}
    else:
        x = max(0, ux - PAD)
        y = max(0, uy - PAD)
        content_rect = {
            "x": x,
            "y": y,
            "width": min(cw - x, vx - ux + 1 + PAD * 2),
            "height": min(ch - y, vy - uy + 1 + PAD * 2),
        }
    return frames_by_row, content_rect


def durations_for(state, count):
    if state == "idle":
        if count == len(IDLE_RHYTHM):
            return IDLE_RHYTHM[:]
        return [280] + [120] * max(0, count - 2) + [320] if count >= 2 else [280]
    base, final = STATE_TIMING.get(state, (150, 260))
    if count <= 1:
        return [base]
    return [base] * (count - 1) + [final]


def main():
    ap = argparse.ArgumentParser(description="Build a KAIT motion_avatar config from a sprite atlas.")
    ap.add_argument("--sheet", required=True)
    ap.add_argument("--cols", type=int, default=8)
    ap.add_argument("--rows", type=int, default=9)
    ap.add_argument("--sprite-version-number", type=int, choices=(1, 2), default=1)
    ap.add_argument("--frame-width", type=int, default=0)
    ap.add_argument("--frame-height", type=int, default=0)
    ap.add_argument("--asset-url", default="")
    ap.add_argument("--scale", type=float, default=1.3)
    ap.add_argument("--loop-ms", type=int, default=1100)
    ap.add_argument("--frame-transition-ms", type=float, default=0.0)
    ap.add_argument("--look-deadzone-px", type=float, default=56.0)
    args = ap.parse_args()

    sheet = Image.open(args.sheet).convert("RGBA")
    sw, sh = sheet.size
    if args.sprite_version_number == 2 and (sw, sh) != V2_ATLAS_SIZE:
        ap.error(
            f"sprite version 2 requires an exact {V2_ATLAS_SIZE[0]}x{V2_ATLAS_SIZE[1]} source atlas; "
            f"got {sw}x{sh}"
        )
    cw = args.frame_width or sw // args.cols
    ch = args.frame_height or sh // args.rows
    if cw * args.cols != sw or ch * args.rows != sh:
        sys.stderr.write(
            f"warning: grid {args.cols}x{args.rows} @ {cw}x{ch} does not tile {sw}x{sh} exactly\n"
        )
    if args.sprite_version_number == 2 and (args.cols, args.rows, cw, ch) != V2_GRID:
        ap.error("sprite version 2 requires --cols 8 --rows 11 with 192x208 cells")
    if args.look_deadzone_px < 0:
        ap.error("--look-deadzone-px must be non-negative")
    if not 0 <= args.frame_transition_ms <= MAX_FRAME_TRANSITION_MS:
        ap.error(f"--frame-transition-ms must be between 0 and {MAX_FRAME_TRANSITION_MS:g}")

    try:
        validate_atlas_occupancy(
            sheet,
            args.cols,
            args.rows,
            cw,
            ch,
            sprite_version_number=args.sprite_version_number,
        )
    except ValueError as exc:
        ap.error(str(exc))

    frames_by_row, content_rect = detect(
        sheet,
        args.cols,
        args.rows,
        cw,
        ch,
        sprite_version_number=args.sprite_version_number,
    )
    frame_durations = {
        name: durations_for(name, frames_by_row.get(name, 1))
        for name in STATE_ROWS
        if STATE_ROWS[name] < args.rows
    }
    state_rows = {name: r for name, r in STATE_ROWS.items() if r < args.rows}

    asset_url = args.asset_url or f"/api/v1/assets/images/motion_avatars/{os.path.basename(args.sheet)}"
    config = {
        "format": "petdex-atlas.v1",
        "spriteVersionNumber": args.sprite_version_number,
        "asset_url": asset_url,
        "frame_width": cw,
        "frame_height": ch,
        "columns": args.cols,
        "rows": args.rows,
        "frames_by_row": frames_by_row,
        "state_rows": state_rows,
        "loop_ms": args.loop_ms,
        "frame_durations_ms": frame_durations,
        "scale": args.scale,
        "content_rect": content_rect,
        "default_state": "idle",
    }
    if args.sprite_version_number == 2:
        config["look_deadzone_px"] = args.look_deadzone_px
    if args.frame_transition_ms > 0:
        config["frame_transition_ms"] = args.frame_transition_ms
    print(json.dumps(config, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

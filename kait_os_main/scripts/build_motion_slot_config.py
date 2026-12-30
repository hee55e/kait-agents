#!/usr/bin/env python3
"""Build a KAIT ``motion-slots.v1`` motion_avatar config from video clips.

This is the video-lane counterpart of ``build_motion_avatar_config.py``. That
script turns a PetDex sprite atlas into an atlas config; this one turns a set of
mp4/webm clips into per-activity slots, and extracts the poster still each video
slot needs.

Why the poster matters: mobile Chromium does not paint a first frame from
``preload="metadata"`` alone, so a video slot with no ``poster_url`` is a black
box on a phone (measured 2026-12-11 on the kait-media VideoCard). The poster is
therefore not decoration; it is what the Owner sees before playback starts.

Usage:
  # one video per activity, posters extracted next to the clips
  python build_motion_slot_config.py \
      --slot idle=files/mascot/video/bat-idle.mp4 \
      --slot thinking=files/mascot/video/bat-thinking.mp4 \
      --asset-url-prefix /files/mascot/video/ \
      --fallback idle

  # reuse existing sprite art for an activity with no new rendering work
  python build_motion_slot_config.py \
      --slot idle=files/mascot/video/bat-idle.mp4 \
      --atlas-slot waiting=waiting \
      --asset-url-prefix /files/mascot/video/

Prints the config JSON to stdout. Every emitted payload is validated through the
real ``AiMotionAvatar`` schema before it is printed, so an invalid activity key,
a missing asset_url or a duplicate activity fails here instead of silently
producing an avatar the renderer ignores.

Requires ffmpeg/ffprobe on PATH. No Pillow, no network.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

VIDEO_SUFFIXES = {".mp4", ".webm", ".mov", ".m4v"}
SURFACES = ("profile", "overlay", "both")
# A square clip with a solid background must not land in the transparent
# desktop overlay, so the default is the profile surface.
DEFAULT_SURFACE = "profile"
POSTER_QUALITY = "3"


class BuildError(Exception):
    """A user-correctable input problem, reported without a traceback."""


def _require_tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise BuildError(f"{name} is required on PATH (install ffmpeg)")
    return path


def probe_video(ffprobe: str, path: Path) -> dict:
    """Read duration and pixel size. Missing metadata is an error, not a default."""
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,duration,codec_name",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise BuildError(f"ffprobe could not read {path.name}: {result.stderr.strip()}")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise BuildError(f"ffprobe returned unreadable JSON for {path.name}: {exc}") from exc

    streams = payload.get("streams") or []
    if not streams:
        raise BuildError(f"{path.name} has no video stream")
    stream = streams[0]
    width = int(stream.get("width") or 0)
    height = int(stream.get("height") or 0)
    if width <= 0 or height <= 0:
        raise BuildError(f"{path.name} reports no usable frame size")

    duration_raw = stream.get("duration") or (payload.get("format") or {}).get("duration")
    try:
        duration = float(duration_raw)
    except (TypeError, ValueError):
        raise BuildError(f"{path.name} reports no usable duration") from None
    if duration <= 0:
        raise BuildError(f"{path.name} reports a non-positive duration")

    return {
        "width": width,
        "height": height,
        "duration": duration,
        "codec": stream.get("codec_name") or "",
    }


def extract_poster(
    ffmpeg: str,
    source: Path,
    destination: Path,
    *,
    at_seconds: float,
    width: int,
    height: int,
) -> None:
    """Write a single still frame. Frame 0 by default so playback does not jump."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-ss",
            f"{at_seconds:.3f}",
            "-i",
            str(source),
            "-frames:v",
            "1",
            "-vf",
            f"scale={width}:{height}:flags=lanczos",
            "-q:v",
            POSTER_QUALITY,
            str(destination),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise BuildError(f"ffmpeg could not extract a poster from {source.name}: {result.stderr.strip()}")
    if not destination.is_file() or destination.stat().st_size == 0:
        raise BuildError(f"poster {destination.name} was not written")


def parse_slot_spec(spec: str) -> dict:
    """Parse ``activity=path[:surface[:label]]``.

    The activity key is an open string on purpose; this parser never validates it
    against a vocabulary. Only the schema gate decides what is acceptable.
    """
    if "=" not in spec:
        raise BuildError(f"--slot expects activity=path, got {spec!r}")
    activity, rest = spec.split("=", 1)
    activity = activity.strip()
    if not activity:
        raise BuildError(f"--slot has an empty activity in {spec!r}")

    parts = rest.split(":")
    # A Windows drive letter ("C:\\...") is not a surface field.
    if len(parts) > 1 and len(parts[0]) == 1 and parts[0].isalpha():
        head = parts[0]
        tail = parts[1:]
        if tail and tail[0].startswith(("\\", "/")):
            parts = [head + ":" + tail[0], *tail[1:]]
    path_part = parts[0]
    surface = DEFAULT_SURFACE
    label = None
    if len(parts) >= 2 and parts[1].strip():
        surface = parts[1].strip()
    if len(parts) >= 3 and parts[2].strip():
        label = parts[2].strip()

    if surface not in SURFACES:
        raise BuildError(f"slot {activity!r} has surface {surface!r}; expected one of {', '.join(SURFACES)}")
    return {"activity": activity, "path": path_part.strip(), "surface": surface, "label": label}


def parse_atlas_slot_spec(spec: str) -> dict:
    """Parse ``activity=state[:surface[:label]]`` for an atlas-lane slot."""
    if "=" not in spec:
        raise BuildError(f"--atlas-slot expects activity=state, got {spec!r}")
    activity, rest = spec.split("=", 1)
    activity = activity.strip()
    parts = rest.split(":")
    state = parts[0].strip()
    surface = parts[1].strip() if len(parts) >= 2 and parts[1].strip() else DEFAULT_SURFACE
    label = parts[2].strip() if len(parts) >= 3 and parts[2].strip() else None
    if not activity:
        raise BuildError(f"--atlas-slot has an empty activity in {spec!r}")
    if not state:
        raise BuildError(f"atlas slot {activity!r} has an empty state")
    if surface not in SURFACES:
        raise BuildError(f"slot {activity!r} has surface {surface!r}; expected one of {', '.join(SURFACES)}")
    return {"activity": activity, "state": state, "surface": surface, "label": label}


def poster_name_for(video: Path) -> str:
    return f"{video.stem}-poster.jpg"


def build(args: argparse.Namespace) -> dict:
    ffmpeg = _require_tool("ffmpeg")
    ffprobe = _require_tool("ffprobe")

    video_specs = [parse_slot_spec(spec) for spec in args.slot or []]
    atlas_specs = [parse_atlas_slot_spec(spec) for spec in args.atlas_slot or []]
    if not video_specs and not atlas_specs:
        raise BuildError("nothing to build: pass at least one --slot or --atlas-slot")

    seen: set[str] = set()
    slots: list[dict] = []
    report: list[dict] = []

    for spec in video_specs:
        activity = spec["activity"]
        if activity in seen:
            raise BuildError(f"duplicate activity {activity!r}: each activity may bind one slot")
        seen.add(activity)

        source = Path(spec["path"]).expanduser()
        if not source.is_absolute():
            source = (Path.cwd() / source).resolve()
        if not source.is_file():
            raise BuildError(f"slot {activity!r} points at a missing file: {source}")
        if source.suffix.lower() not in VIDEO_SUFFIXES:
            raise BuildError(
                f"slot {activity!r} is {source.suffix!r}; expected one of {', '.join(sorted(VIDEO_SUFFIXES))}"
            )

        info = probe_video(ffprobe, source)

        poster_path = None
        poster_url = None
        if not args.no_poster:
            if args.poster_dir:
                target = Path(args.poster_dir).expanduser()
                if not target.is_absolute():
                    target = (Path.cwd() / target).resolve()
                poster_file = target / poster_name_for(source)
            else:
                poster_file = source.with_name(poster_name_for(source))
            at_seconds = args.poster_at
            if at_seconds is None:
                at_seconds = 0.0
            if at_seconds >= info["duration"]:
                raise BuildError(
                    f"slot {activity!r}: --poster-at {at_seconds:g}s is past the {info['duration']:.3f}s clip"
                )
            extract_poster(
                ffmpeg,
                source,
                poster_file,
                at_seconds=at_seconds,
                width=info["width"],
                height=info["height"],
            )
            poster_path = poster_file
            poster_url = f"{args.asset_url_prefix.rstrip('/')}/{poster_file.name}" if args.asset_url_prefix else None

        asset_url = f"{args.asset_url_prefix.rstrip('/')}/{source.name}" if args.asset_url_prefix else None
        if not asset_url:
            raise BuildError(f"slot {activity!r} needs --asset-url-prefix so the renderer can reach the clip")

        slot: dict = {
            "activity": activity,
            "media": "video",
            "surface": spec["surface"],
            "asset_url": asset_url,
            "loop": not args.no_loop,
            "muted": not args.unmuted,
        }
        if poster_url:
            slot["poster_url"] = poster_url
        if spec["label"]:
            slot["label"] = spec["label"]
        slots.append(slot)
        report.append(
            {
                "activity": activity,
                "source": str(source),
                "poster": str(poster_path) if poster_path else None,
                "width": info["width"],
                "height": info["height"],
                "duration": info["duration"],
                "codec": info["codec"],
            }
        )

    for spec in atlas_specs:
        activity = spec["activity"]
        if activity in seen:
            raise BuildError(f"duplicate activity {activity!r}: each activity may bind one slot")
        seen.add(activity)
        slot = {
            "activity": activity,
            "media": "atlas",
            "surface": spec["surface"],
            "state": spec["state"],
        }
        if spec["label"]:
            slot["label"] = spec["label"]
        slots.append(slot)

    config: dict = {
        "format": "motion-slots.v1",
        "enabled": True,
        "slots": slots,
        "fallback": list(args.fallback or []),
    }
    if args.atlas_asset_url:
        config["asset_url"] = args.atlas_asset_url
        for key, value in (
            ("frame_width", args.frame_width),
            ("frame_height", args.frame_height),
            ("columns", args.columns),
            ("rows", args.rows),
        ):
            if value:
                config[key] = value

    validate(config)
    return {"config": config, "clips": report}


def validate(config: dict) -> None:
    """Gate the payload through the real schema, not a local re-implementation."""
    try:
        from kait_os_main.schemas.cognitive_architecture import AiMotionAvatar
    except ImportError as exc:  # pragma: no cover - environment hint
        raise BuildError(
            "cannot import kait_os_main.schemas.cognitive_architecture; "
            "run with PYTHONPATH pointing at the repository root"
        ) from exc

    try:
        AiMotionAvatar.model_validate(config)
    except Exception as exc:  # pydantic ValidationError, reported as user input
        raise BuildError(f"emitted config fails the motion_avatar contract: {exc}") from exc


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Build a KAIT motion-slots.v1 config from video clips, extracting posters.",
    )
    ap.add_argument(
        "--slot",
        action="append",
        default=[],
        metavar="ACTIVITY=PATH[:SURFACE[:LABEL]]",
        help="Bind an activity to a clip. Repeatable. SURFACE defaults to profile.",
    )
    ap.add_argument(
        "--atlas-slot",
        action="append",
        default=[],
        metavar="ACTIVITY=STATE[:SURFACE[:LABEL]]",
        help="Bind an activity to an existing atlas sprite row (no new art). Repeatable.",
    )
    ap.add_argument(
        "--asset-url-prefix",
        default="",
        help="URL prefix the renderer uses to reach the clips, e.g. /files/mascot/video/",
    )
    ap.add_argument(
        "--atlas-asset-url",
        default="",
        help="Optional spritesheet URL when the avatar also carries an atlas.",
    )
    ap.add_argument("--frame-width", type=int, default=0)
    ap.add_argument("--frame-height", type=int, default=0)
    ap.add_argument("--columns", type=int, default=0)
    ap.add_argument("--rows", type=int, default=0)
    ap.add_argument(
        "--fallback",
        action="append",
        default=[],
        metavar="ACTIVITY",
        help="Resolution chain for activities with no slot, in order. Repeatable.",
    )
    ap.add_argument("--poster-dir", default="", help="Where to write posters. Default: beside each clip.")
    ap.add_argument(
        "--poster-at",
        type=float,
        default=None,
        help="Seek time for the poster still, in seconds. Default 0 so playback does not jump.",
    )
    ap.add_argument("--no-poster", action="store_true", help="Skip poster extraction.")
    ap.add_argument("--no-loop", action="store_true", help="Mark slots as play-once.")
    ap.add_argument("--unmuted", action="store_true", help="Mark slots as audible (muted by default).")
    ap.add_argument("--report", action="store_true", help="Print per-clip measurements to stderr.")
    ap.add_argument("--out", default="", help="Write the config JSON to this file instead of stdout.")
    args = ap.parse_args()

    try:
        result = build(args)
    except BuildError as exc:
        sys.stderr.write(f"error: {exc}\n")
        raise SystemExit(2) from None

    if args.report:
        for clip in result["clips"]:
            sys.stderr.write(
                f"{clip['activity']}: {clip['width']}x{clip['height']} "
                f"{clip['duration']:.3f}s {clip['codec']} poster={clip['poster']}\n"
            )

    rendered = json.dumps(result["config"], indent=2, ensure_ascii=False)
    if args.out:
        destination = Path(args.out).expanduser()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(rendered + "\n", encoding="utf-8")
        sys.stderr.write(f"wrote {destination}\n")
    else:
        print(rendered)


if __name__ == "__main__":
    main()

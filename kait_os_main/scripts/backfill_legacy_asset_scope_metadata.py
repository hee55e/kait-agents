from __future__ import annotations

import argparse
import asyncio
import json

from kait_os_main.services.assets.legacy_backfill import MEDIA_KINDS, backfill_legacy_asset_scope_metadata


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Backfill image/video/audio metadata.json entries with asset metadata v2 scope fields.",
    )
    parser.add_argument(
        "--media",
        choices=["all", *MEDIA_KINDS],
        default="all",
        help="Media metadata set to scan. Defaults to all.",
    )
    parser.add_argument("--owner-user-id", default=None, help="Assign legacy assets to this user id. If omitted, mark as legacy_unscoped.")
    parser.add_argument("--owner-ai-instance-id", default=None, help="Optional AI sub-scope to assign with the owner user.")
    parser.add_argument("--no-profile-hints", action="store_true", help="Do not convert legacy profile tags/descriptions to asset_role=profile_image.")
    parser.add_argument(
        "--normalize-manual-uploads-user-root",
        action="store_true",
        help="Also repair already-v2 manual Gallery uploads that were accidentally AI-scoped back to user-root/common scope.",
    )
    parser.add_argument("--write", action="store_true", help="Persist metadata changes. Default is dry-run.")
    return parser.parse_args()


async def _amain() -> int:
    args = _parse_args()
    media_types = list(MEDIA_KINDS) if args.media == "all" else [args.media]
    result = await backfill_legacy_asset_scope_metadata(
        media_types=media_types,
        owner_user_id=args.owner_user_id,
        owner_ai_instance_id=args.owner_ai_instance_id,
        include_profile_hints=not args.no_profile_hints,
        normalize_manual_uploads_user_root=bool(args.normalize_manual_uploads_user_root),
        write=bool(args.write),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    return asyncio.run(_amain())


if __name__ == "__main__":
    raise SystemExit(main())

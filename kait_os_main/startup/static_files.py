from __future__ import annotations

import mimetypes
import os
import shutil
from collections.abc import Iterable
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles

from kait_os_main.contracts.api_routes import (
    API_V1_ASSETS_IMAGES_PATH,
    API_V1_STATIC_GEMINI_IMAGES_PATH,
    API_V1_STATIC_OPENAI_IMAGES_PATH,
    ASSETS_IMAGES_PATH,
    FILES_PATH,
)
from kait_os_main.core.config import Config as CoreConfig
from kait_os_main.core.system.path_provider import is_packaged_runtime

mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("application/vnd.android.package-archive", ".apk")
mimetypes.add_type("application/octet-stream", ".aab")


class ManagedFiles(StaticFiles):
    """Keep private browser state out of the public mount, including legacy files."""

    def lookup_path(self, path: str):
        from kait_os_main.core.common.sensitive_file_source import is_sensitive_upload_source

        resolved, stat = super().lookup_path(path)
        if stat is None:
            return resolved, stat
        root = Path(str(self.directory)).resolve()
        try:
            relative = Path(resolved).resolve().relative_to(root)
        except (ValueError, OSError, RuntimeError):
            return '', None
        for value in (path, relative):
            parts = tuple(p.lower().rstrip(' .') for p in str(value).replace('\\', '/').split('/') if p)
            if is_sensitive_upload_source(value) or parts[:2] in {
                ('browser', 'profiles'), ('browser', 'downloads'), ('browser', 'asset-captures'),
            }:
                return '', None
        return resolved, stat

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if response.status_code >= 400:
            return response
        from kait_os_main.services.assets.contracts import STATIC_SVG_RESPONSE_HEADERS
        from kait_os_main.services.browser.runtime_adapters.browser_use_downloads import quarantine_reason

        target = Path(getattr(response, 'path', None) or path)
        if target.suffix.lower() == '.download':
            raise HTTPException(status_code=404)
        if quarantine_reason(target) or quarantine_reason(Path(path)):
            response.headers.update(STATIC_SVG_RESPONSE_HEADERS)
            if target.suffix.lower() != '.svg':
                response.headers['Content-Disposition'] = 'attachment'
                response.headers['Content-Type'] = 'application/octet-stream'
        return response


class FrontendStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):  # type: ignore[override]
        requested_path = str(scope.get("path") or "").lstrip("/") or path
        response = await super().get_response(path, scope)
        if response.status_code == 404 and scope.get("method") in {"GET", "HEAD"}:
            response = await super().get_response("index.html", scope)

        if response.status_code >= 400:
            return response

        normalized = requested_path.lstrip("/")
        if normalized.startswith("assets/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif normalized in {
            "mobile-public.html",
            "mobile-public.webmanifest",
            "mobile-public-sw.js",
            ".well-known/assetlinks.json",
            "index.html",
        } or normalized.endswith(".html"):
            response.headers["Cache-Control"] = "no-cache"

        if normalized == "mobile-public-sw.js":
            response.headers["Service-Worker-Allowed"] = "/"

        return response


def seed_builtin_image_assets(source_roots: Iterable[Path], destination_root: Path) -> int:
    """Copy missing immutable built-in images into the writable runtime tree."""
    copied = 0
    destination_root.mkdir(parents=True, exist_ok=True)
    for source_root in source_roots:
        if not source_root.is_dir():
            continue
        for source in source_root.rglob("*"):
            if not source.is_file():
                continue
            relative = source.relative_to(source_root)
            destination = destination_root / relative
            if destination.exists():
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(source), str(destination))
            copied += 1
    return copied


def should_mount_frontend_static(frontend_build_dir) -> bool:
    if frontend_build_dir is None:
        return False
    return (
        os.getenv("ENVIRONMENT", "development").strip().lower() == "production"
        or bool(os.getenv("KAIT_FRONTEND_DIST"))
        or os.getenv("KAIT_ENABLE_FRONTEND_STATIC", "false").strip().lower() in {"1", "true", "yes", "on"}
    )


def setup_static_files(app: FastAPI, logger) -> None:
    """정적 파일 서빙 설정."""
    try:
        from kait_os_main.services.system.app_paths import (
            get_bundle_root,
            get_package_root,
            get_temp_root,
        )
        from kait_os_main.startup.runtime_contracts import (
            get_frontend_build_candidates,
            resolve_frontend_build_dir,
        )

        frozen = is_packaged_runtime()
        bundle_root = get_bundle_root()

        static_dir = CoreConfig.FILES_DIR
        static_dir.mkdir(parents=True, exist_ok=True)
        app.mount(FILES_PATH, ManagedFiles(directory=str(static_dir)), name="files")
        logger.debug("Static files mounted at /files")

        writable_assets_images_dir = CoreConfig.ASSETS_DIR
        writable_assets_images_dir.mkdir(parents=True, exist_ok=True)

        builtin_assets_images_dir = get_package_root() / "builtin_assets" / "images"
        legacy_bundled_assets_images_dir = bundle_root / "assets" / "images"
        try:
            sources = [builtin_assets_images_dir]
            if frozen:
                sources.append(legacy_bundled_assets_images_dir)
            copied_assets = seed_builtin_image_assets(sources, writable_assets_images_dir)
            if copied_assets:
                logger.debug("Seeded %s built-in image assets into %s", copied_assets, writable_assets_images_dir)
        except Exception as exc:
            logger.warning("Failed to seed bundled assets into writable assets: %s", exc)

        app.mount(ASSETS_IMAGES_PATH, StaticFiles(directory=str(writable_assets_images_dir)), name="assets_images")
        logger.debug("Assets images mounted at /assets/images (%s)", writable_assets_images_dir)

        app.mount(API_V1_ASSETS_IMAGES_PATH, StaticFiles(directory=str(writable_assets_images_dir)), name="api_assets_images")
        logger.debug("Assets images mounted at /api/v1/assets/images (%s)", writable_assets_images_dir)

        gemini_images_dir = get_temp_root() / "kait_gemini_images"
        gemini_images_dir.mkdir(exist_ok=True)
        app.mount(
            API_V1_STATIC_GEMINI_IMAGES_PATH,
            StaticFiles(directory=str(gemini_images_dir)),
            name="gemini_images",
        )
        logger.debug("Gemini images mounted")

        openai_images_dir = get_temp_root() / "kait_openai_images"
        openai_images_dir.mkdir(exist_ok=True)
        app.mount(
            API_V1_STATIC_OPENAI_IMAGES_PATH,
            StaticFiles(directory=str(openai_images_dir)),
            name="openai_images",
        )
        logger.debug("OpenAI images mounted")

        frontend_build_dir = resolve_frontend_build_dir()
        if should_mount_frontend_static(frontend_build_dir):
            app.mount("/", FrontendStaticFiles(directory=str(frontend_build_dir), html=True), name="frontend")
            logger.debug("Frontend mounted at / (%s)", frontend_build_dir)
        elif frontend_build_dir is None and (
            bool(os.getenv("KAIT_FRONTEND_DIST"))
            or os.getenv("KAIT_ENABLE_FRONTEND_STATIC", "false").strip().lower() in {"1", "true", "yes", "on"}
        ):
            logger.warning(
                "Frontend build directory not found (candidates: %s)",
                [str(path) for path in get_frontend_build_candidates()],
            )

    except Exception as exc:
        logger.warning("Static files mount skipped: %s", exc)

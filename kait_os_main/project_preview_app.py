"""Dedicated listener: uvicorn kait_os_main.project_preview_app:create_app --factory.

Bind privately behind a TLS terminator; do not point public ingress at the
normal KAIT API listener. Requires a standalone Studio preview build.
"""

import os
from pathlib import Path
from uuid import UUID

from starlette.responses import FileResponse
from starlette.staticfiles import StaticFiles

from kait_os_main.services.system.project_preview_boundary import ProjectPreviewBoundary


def create_app():
    from kait_os_main.services.system.project_preview_auth import create_preview_api

    directory = Path(os.environ['KAIT_PROJECT_PREVIEW_DIST']).resolve(strict=True)
    entry = directory / 'project-preview.html'
    if not entry.is_file() or (directory / 'index.html').exists():
        raise RuntimeError('Expected a dedicated project preview build, not the generic Studio distribution')
    assets = StaticFiles(directory=directory / 'assets')
    projects = frozenset(UUID(item.strip()) for item in os.environ['KAIT_PROJECT_PREVIEW_PROJECT_IDS'].split(','))
    api = ProjectPreviewBoundary(create_preview_api(), projects=projects)

    async def preview(scope, receive, send):
        if scope['type'] == 'http' and scope['method'] in ('GET', 'HEAD') and not scope.get('root_path'):
            path = scope['path']
            raw = scope.get('raw_path')
            if path == '/' and raw == b'/':
                await FileResponse(entry, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
                    'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})(scope, receive, send)
                return
            if path.startswith('/assets/') and raw == path.encode('utf-8') and '/' not in path[8:]:
                try:
                    await assets({**scope, 'path': path[7:]}, receive, send)
                except Exception as exc:
                    from starlette.exceptions import HTTPException
                    if not isinstance(exc, HTTPException) or exc.status_code != 404:
                        raise
                    await api(scope, receive, send)
                return
        await api(scope, receive, send)

    return preview

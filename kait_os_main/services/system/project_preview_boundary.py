"""Default-deny ASGI boundary for the dedicated project preview origin.

Mount only on the preview listener, in front of the authenticated API app.
This wrapper admits neither generic Studio assets nor HTML; a dedicated
frontend must be delivered independently as static files.
"""

import re
from uuid import UUID

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

_UUID = r'[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}'
_PROJECT = rf'/api/v1/projects/{_UUID}'
_RULES = tuple((methods, re.compile(path, re.ASCII)) for methods, path in (
    ({'POST'}, r'/api/v1/auth/login'),
    ({'POST'}, r'/api/v1/auth/enroll'),
    ({'GET'}, r'/api/v1/auth/me'),
    ({'GET', 'POST'}, r'/api/v1/projects'),
    ({'GET'}, r'/api/v1/projects/invitations'),
    ({'GET'}, _PROJECT),
    ({'GET'}, _PROJECT + '/access'),
    ({'GET', 'PUT'}, _PROJECT + '/graph'),
    ({'POST'}, _PROJECT + '/invitations'),
    ({'POST'}, _PROJECT + rf'/invitations/{_UUID}/accept'),
    ({'PATCH', 'DELETE'}, _PROJECT + rf'/members/{_UUID}'),
    ({'POST'}, _PROJECT + '/run-grants'),
    ({'DELETE'}, _PROJECT + rf'/run-grants/{_UUID}'),
    ({'POST'}, _PROJECT + '/(?:automation/)?runs'),
    ({'GET'}, _PROJECT + rf'/(?:automation/)?runs/{_UUID}'),
))


class ProjectPreviewBoundary:
    def __init__(self, upstream: ASGIApp, *, projects: frozenset[UUID] | None = None):
        self.upstream = upstream
        self.projects = projects

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] == 'lifespan':
            await self.upstream(scope, receive, send)
            return
        if scope['type'] == 'websocket':
            await send({'type': 'websocket.close', 'code': 1008})
            return
        path = scope.get('path', '')
        try:
            canonical = path.encode('ascii')
        except UnicodeEncodeError:
            canonical = None
        scoped = re.match(rf'/api/v1/projects/({_UUID})(?:/|$)', path)
        excluded = self.projects is not None and (
            (scoped is not None and UUID(scoped.group(1)) not in self.projects)
            or (path == '/api/v1/projects' and scope.get('method') == 'POST')
        )
        if (excluded or scope['type'] != 'http' or not canonical or scope.get('raw_path') != canonical
                or scope.get('root_path') or not any(
                    scope.get('method') in methods and pattern.fullmatch(path) for methods, pattern in _RULES
                )):
            await PlainTextResponse('Not found', status_code=404, headers={'Cache-Control': 'no-store'})(
                scope, receive, send,
            )
            return
        if self.projects is not None:
            scope = {**scope, 'state': {**scope.get('state', {}), 'preview_projects': self.projects}}
        await self.upstream(scope, receive, send)

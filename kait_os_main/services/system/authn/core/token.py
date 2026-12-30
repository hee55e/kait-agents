"""Token extraction helpers shared by auth runtime modules."""

from __future__ import annotations

from fastapi import Request


def extract_bearer_token(request: Request, token: str | None) -> str | None:
    """Extract bearer token from query parameter or Authorization header."""
    if isinstance(token, str) and token:
        return token
    auth_header = request.headers.get("Authorization")
    if auth_header:
        parts = auth_header.split()
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1]
    query_token = request.query_params.get("token")
    if query_token:
        return query_token
    return None

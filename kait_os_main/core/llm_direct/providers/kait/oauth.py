"""Device-flow (RFC 8628) client for connecting KAIT OS to the Control
Plane — the "one-click connect" path. The obtained access token is a CP
project API key, stored locally for the kait provider to pick up.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Callable

import httpx

DEFAULT_BASE_URL = "http://localhost:8080"
CLIENT_ID = "kait-os-main"
GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"

_CREDENTIALS_PATH = Path.home() / ".kait" / "credentials.json"


def load_stored_token() -> str | None:
    """Return the device-flow token stored by connect(), if any."""
    try:
        data = json.loads(_CREDENTIALS_PATH.read_text(encoding="utf-8"))
        token = data.get("kait_api_key")
        return token if isinstance(token, str) and token else None
    except (OSError, ValueError):
        return None


def store_token(token: str) -> None:
    _CREDENTIALS_PATH.parent.mkdir(parents=True, exist_ok=True)
    _CREDENTIALS_PATH.write_text(
        json.dumps({"kait_api_key": token}, indent=2), encoding="utf-8"
    )
    try:  # best-effort tightening; no-op on Windows ACL semantics
        os.chmod(_CREDENTIALS_PATH, 0o600)
    except OSError:
        pass


def connect(
    base_url: str | None = None,
    client_id: str = CLIENT_ID,
    notify: Callable[[str], None] = print,
    timeout_seconds: int = 600,
) -> str:
    """Run the full device flow: request a code, show the verification URI,
    poll until the user approves in the console, store and return the token.
    """
    base = (base_url or os.getenv("KAIT_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    with httpx.Client(timeout=10.0) as client:
        auth = client.post(
            base + "/v1/oauth/device/code", json={"client_id": client_id}
        )
        auth.raise_for_status()
        grant = auth.json()
        notify(
            f"KAIT 연결: {grant['verification_uri']} 에서 코드 {grant['user_code']} 를 입력하세요."
        )
        interval = int(grant.get("interval", 5))
        deadline = time.monotonic() + min(timeout_seconds, int(grant.get("expires_in", 600)))
        while time.monotonic() < deadline:
            time.sleep(interval)
            poll = client.post(
                base + "/v1/oauth/token",
                json={
                    "grant_type": GRANT_TYPE,
                    "device_code": grant["device_code"],
                    "client_id": client_id,
                },
            )
            if poll.status_code == 200:
                token = poll.json()["access_token"]
                store_token(token)
                notify("KAIT 연결 완료 — 자격증명이 저장되었습니다.")
                return token
            error = poll.json().get("error", "")
            if error == "slow_down":
                interval += 5
                continue
            if error == "authorization_pending":
                continue
            raise RuntimeError(f"device flow failed: {error or poll.status_code}")
    raise TimeoutError("device flow expired before approval")

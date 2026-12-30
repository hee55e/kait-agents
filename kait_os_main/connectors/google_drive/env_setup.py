"""Environment setup for the Google Drive connector."""

import json
import logging
import time
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.config.loaders.env_integration import env_resolver
from kait_os_main.crud.user import crud_user_connector
from kait_os_main.services.system import app_paths
from kait_os_main.utils.logger import summarize_path
from kait_os_main.utils.token_encryption import get_token_encryption

logger = logging.getLogger(__name__)


async def get_env_defaults(
    user_id: UUID,
    db: AsyncSession,
) -> dict[str, str]:
    """
    Prepares default environment variables required for the Google Drive connector.
    OAuth 토큰을 MCP 서버가 읽을 수 있는 credential 파일에 저장합니다.
    """
    connector_id = "google_drive"
    env_vars = {}

    # 기본 경로 설정
    base_dir = app_paths.get_app_data_root() / "mcp_state" / connector_id
    base_dir.mkdir(parents=True, exist_ok=True)
    credentials_path = base_dir / ".gdrive-server-credentials.json"
    oauth_path = base_dir / "gcp-oauth.keys.json"

    # 1. OAuth 토큰 조회 및 credential 파일 생성
    connector = await crud_user_connector.get_connector(db, user_id, connector_id)
    if connector and connector.encrypted_credentials:
        try:
            encryption = get_token_encryption()
            # encrypted_credentials는 JSON 문자열 (개별 토큰이 암호화됨)
            # 형식: {"access_token": "<encrypted>", "refresh_token": "<encrypted>"}
            stored_creds = json.loads(connector.encrypted_credentials)

            # 개별 토큰 복호화
            encrypted_access = stored_creds.get("access_token")
            encrypted_refresh = stored_creds.get("refresh_token")

            access_token = encryption.decrypt(encrypted_access) if encrypted_access else None
            refresh_token = encryption.decrypt(encrypted_refresh) if encrypted_refresh else None

            if access_token:
                # MCP 서버가 읽는 credential 파일 형식으로 저장
                # @modelcontextprotocol/server-gdrive가 기대하는 형식
                credentials = {
                    "access_token": access_token,
                    "token_type": stored_creds.get("token_type", "Bearer"),
                    "scope": "https://www.googleapis.com/auth/drive.readonly",
                }

                if refresh_token:
                    credentials["refresh_token"] = refresh_token

                # 만료 시간 설정 (있으면)
                if connector.expires_at:
                    credentials["expiry_date"] = int(connector.expires_at.timestamp() * 1000)
                else:
                    # 기본 1시간
                    credentials["expiry_date"] = int((time.time() + 3600) * 1000)

                credentials_path.write_text(json.dumps(credentials, indent=2), encoding="utf-8")
                logger.debug("Wrote OAuth credentials file: %s", summarize_path(credentials_path))

        except Exception as e:
            logger.warning(f"Failed to write credentials file: {e}")

    # 2. OAuth 클라이언트 설정 파일 생성 (gcp-oauth.keys.json)
    if not oauth_path.exists():
        client_id = await env_resolver.get(
            key="GOOGLE_CLIENT_ID",
            user_id=user_id,
            db=db,
        )
        client_secret = await env_resolver.get(
            key="GOOGLE_CLIENT_SECRET",
            user_id=user_id,
            db=db,
        )
        if client_id and client_secret:
            payload = {
                "installed": {
                    "client_id": client_id,
                    "project_id": "kait-project",
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
                    "client_secret": client_secret,
                    "redirect_uris": ["http://localhost"],
                }
            }
            oauth_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        else:
            logger.debug(
                "Missing GOOGLE_CLIENT_ID/SECRET; using stored OAuth credentials instead",
            )

    env_vars["GDRIVE_OAUTH_PATH"] = str(oauth_path)
    env_vars["GDRIVE_CREDENTIALS_PATH"] = str(credentials_path)

    return env_vars

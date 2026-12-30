# 파일명: services/system/authn/runtime/security.py

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Depends, HTTPException, Query, Request, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.config import Config
from kait_os_main.crud.auth import crud_user
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from ..core import extract_bearer_token

# Auth runtime settings must share the same owner as the rest of the app.
# Do not duplicate env defaults here.
SECRET_KEY = Config.SECRET_KEY
ALGORITHM = Config.ALGORITHM
ACCESS_TOKEN_EXPIRE_MINUTES = Config.ACCESS_TOKEN_EXPIRE_MINUTES

# --- 비밀번호 해싱 설정은 kait_os_main.core.security.hashing 으로 이동됨 ---


# --- JWT 토큰 생성 및 검증 ---
def create_access_token(data: dict, expires_delta: timedelta | None = None) -> str:
    """액세스 토큰을 생성합니다."""
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.now(UTC) + expires_delta
    else:
        expire = datetime.now(UTC) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt


# --- [수정] OAuth2 스킴 정의 ---
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")


@dataclass(frozen=True, slots=True)
class TokenData:
    email: str


# --- [수정] 토큰 검증 함수 (페이로드 반환) ---
def verify_token(token: str, credentials_exception) -> TokenData:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        email: str = payload.get("sub")
        if email is None:
            raise credentials_exception
        token_data = TokenData(email=email)
    except JWTError:
        raise credentials_exception
    return token_data


# --- [✨핵심✨] 현재 사용자 객체를 가져오는 의존성 함수 ---
async def get_current_user(token: str = Depends(oauth2_scheme), db: AsyncSession = Depends(get_db)) -> User:
    """
    토큰을 검증하고 현재 사용자 DB 객체를 반환합니다.
    모든 인증이 필요한 API에서 이 함수를 사용합니다.
    """
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    token_data = verify_token(token, credentials_exception)
    user = await crud_user.get_user_by_email(db, email=token_data.email)
    if user is None:
        raise credentials_exception
    return user


async def get_current_active_user(current_user: User = Depends(get_current_user)) -> User:
    """활성화된 사용자인지 확인합니다."""
    if not current_user.is_active:
        raise HTTPException(status_code=400, detail="Inactive user")
    return current_user


# --- 스트리밍 엔드포인트 전용 (DB 세션을 짧게 유지) ---
async def get_current_user_short(token: str = Depends(oauth2_scheme)) -> User:
    """
    스트리밍 응답에서 DB 세션을 장시간 점유하지 않도록
    로컬 세션을 짧게 열고 즉시 닫는 버전.
    """
    return await get_current_user_short_from_token(token)


async def get_current_user_short_from_token(token: str) -> User:
    """토큰 문자열로 사용자 조회 (short session)."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    token_data = verify_token(token, credentials_exception)

    # 로컬 세션으로 짧게 조회 후 즉시 닫기
    from kait_os_main.db_models.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        user = await crud_user.get_user_by_email(db, email=token_data.email)
        if user is None:
            raise credentials_exception
        return user


async def get_current_active_user_short(current_user: User = Depends(get_current_user_short)) -> User:
    """스트리밍 전용 활성 사용자 체크 (short session)."""
    if not current_user.is_active:
        raise HTTPException(status_code=400, detail="Inactive user")
    return current_user


# --- SSE/EventSource 전용 (쿼리 토큰 허용) ---
async def get_current_user_sse(request: Request, token: str | None = Query(None)) -> User:
    """
    SSE(EventSource)에서 Authorization 헤더를 사용할 수 없으므로
    쿼리 파라미터 token도 허용하는 사용자 조회.
    """
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    resolved_token = extract_bearer_token(request, token)
    if not resolved_token:
        raise credentials_exception
    return await get_current_user_short_from_token(resolved_token)


async def get_current_active_user_sse(current_user: User = Depends(get_current_user_sse)) -> User:
    """SSE 전용 활성 사용자 체크."""
    if not current_user.is_active:
        raise HTTPException(status_code=400, detail="Inactive user")
    return current_user

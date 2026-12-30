# 파일명: routers/auth.py

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.security.hashing import verify_password
from kait_os_main.crud.auth import crud_user
from kait_os_main.db_models.database import get_db
from kait_os_main.schemas.user import Token, User, UserCreate, UserUpdate
from kait_os_main.services.system import authn as security
from kait_os_main.services.system.authn import get_current_active_user

router = APIRouter()


def _build_login_page_html() -> str:
    return """
<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>KAIT Backend Login</title>
  <link rel="icon" href="data:,">
  <style>
    :root { color-scheme: dark; }
    body {
      margin: 0;
      background: #0b1020;
      color: #e6edf3;
      font-family: ui-sans-serif, -apple-system, Segoe UI, Roboto, Helvetica, Arial, sans-serif;
      min-height: 100vh;
      display: grid;
      place-items: center;
      padding: 20px;
    }
    .card {
      width: min(680px, 96vw);
      background: #141b2d;
      border: 1px solid #253152;
      border-radius: 14px;
      padding: 20px;
    }
    h1 { margin: 0 0 6px; font-size: 22px; }
    p { margin: 0 0 16px; color: #a8b6d3; }
    .row { display: grid; gap: 10px; margin-bottom: 14px; }
    label { font-size: 13px; color: #a8b6d3; }
    input {
      width: 100%;
      box-sizing: border-box;
      background: #0f162a;
      color: #e6edf3;
      border: 1px solid #2a3656;
      border-radius: 8px;
      padding: 10px 12px;
    }
    .btn {
      background: #2f67ff;
      border: 0;
      color: #fff;
      border-radius: 8px;
      padding: 10px 14px;
      cursor: pointer;
      font-weight: 600;
    }
    .btn.secondary { background: #334155; }
    .tabs { display: flex; gap: 8px; margin-bottom: 12px; }
    .tab {
      background: #1b2540;
      color: #a8b6d3;
      border: 1px solid #2a3656;
      border-radius: 8px;
      padding: 8px 12px;
      cursor: pointer;
    }
    .tab.active { color: #fff; border-color: #3f74ff; }
    .pane { display: none; }
    .pane.active { display: block; }
    pre {
      background: #0f162a;
      border: 1px solid #2a3656;
      border-radius: 8px;
      padding: 10px;
      white-space: pre-wrap;
      word-break: break-all;
      font-size: 12px;
    }
    .status { margin-top: 10px; font-size: 13px; }
    .ok { color: #53d18f; }
    .err { color: #ff7b7b; }
  </style>
</head>
<body>
  <div class="card">
    <h1>KAIT Backend Login</h1>
    <p>계정 로그인(JWT) 또는 AI/API 토큰으로 인증하고, CLI에서 `/login`으로 열었으면 자동 적용됩니다.</p>

    <div class="tabs">
      <button id="tab-account" class="tab active" type="button">계정 로그인</button>
      <button id="tab-token" class="tab" type="button">AI/API 토큰</button>
    </div>

    <section id="pane-account" class="pane active">
      <div class="row">
        <label for="email">Email</label>
        <input id="email" placeholder="user@example.com" autocomplete="username">
      </div>
      <div class="row">
        <label for="password">Password</label>
        <input id="password" type="password" placeholder="password" autocomplete="current-password">
      </div>
      <button id="btn-login" class="btn" type="button">로그인 후 JWT 발급</button>
      <button id="btn-copy-jwt" class="btn secondary" type="button">JWT 복사</button>
      <div id="account-status" class="status"></div>
      <pre id="jwt-out"></pre>
    </section>

    <section id="pane-token" class="pane">
      <div class="row">
        <label for="ai-token">Token (`kait_ai_*`, `kait_dev_*`, `kait_live_*`)</label>
        <input id="ai-token" placeholder="kait_ai_xxx...">
      </div>
      <button id="btn-verify-token" class="btn" type="button">토큰 검증 (/v1/models)</button>
      <button id="btn-copy-token" class="btn secondary" type="button">토큰 복사</button>
      <div id="token-status" class="status"></div>
      <pre id="token-out"></pre>
    </section>
  </div>

  <script>
    const query = new URLSearchParams(window.location.search);
    const cliCallback = String(query.get('cli_callback') || '').trim();
    const cliState = String(query.get('cli_state') || '').trim();

    function pushTokenToCli(token, mode) {
      if (!cliCallback || !cliState || !token) return false;
      try {
        const callbackUrl = new URL(cliCallback);
        const isLocalhost = callbackUrl.hostname === 'localhost' || callbackUrl.hostname === '127.0.0.1';
        if (!isLocalhost) {
          alert("안전하지 않은 콜백 URL이 감지되어 토큰 전송이 차단되었습니다.");
          return false;
        }
        callbackUrl.searchParams.set('state', cliState);
        callbackUrl.searchParams.set('token', token);
        callbackUrl.searchParams.set('mode', mode || '');
        callbackUrl.searchParams.set('ts', String(Date.now()));
        window.location.href = callbackUrl.toString();
        return true;
      } catch (err) {
        return false;
      }
    }

    const tabAccount = document.getElementById('tab-account');
    const tabToken = document.getElementById('tab-token');
    const paneAccount = document.getElementById('pane-account');
    const paneToken = document.getElementById('pane-token');

    function setTab(mode) {
      const account = mode === 'account';
      tabAccount.classList.toggle('active', account);
      tabToken.classList.toggle('active', !account);
      paneAccount.classList.toggle('active', account);
      paneToken.classList.toggle('active', !account);
    }

    tabAccount.addEventListener('click', () => setTab('account'));
    tabToken.addEventListener('click', () => setTab('token'));

    const emailEl = document.getElementById('email');
    const passwordEl = document.getElementById('password');
    const accountStatus = document.getElementById('account-status');
    const jwtOut = document.getElementById('jwt-out');
    const btnLogin = document.getElementById('btn-login');
    const btnCopyJwt = document.getElementById('btn-copy-jwt');

    const aiTokenEl = document.getElementById('ai-token');
    const tokenStatus = document.getElementById('token-status');
    const tokenOut = document.getElementById('token-out');
    const btnVerifyToken = document.getElementById('btn-verify-token');
    const btnCopyToken = document.getElementById('btn-copy-token');

    let issuedJwt = '';

    btnLogin.addEventListener('click', async () => {
      accountStatus.textContent = '로그인 중...';
      accountStatus.className = 'status';
      jwtOut.textContent = '';
      issuedJwt = '';

      const email = String(emailEl.value || '').trim();
      const password = String(passwordEl.value || '');
      if (!email || !password) {
        accountStatus.textContent = '이메일/비밀번호를 입력하세요.';
        accountStatus.className = 'status err';
        return;
      }

      const body = new URLSearchParams();
      body.set('username', email);
      body.set('password', password);

      try {
        const res = await fetch('/api/v1/auth/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
          body: body.toString(),
        });
        const data = await res.json();
        if (!res.ok) {
          accountStatus.textContent = data?.detail || '로그인 실패';
          accountStatus.className = 'status err';
          jwtOut.textContent = JSON.stringify(data, null, 2);
          return;
        }
        issuedJwt = String(data?.access_token || '');
        accountStatus.textContent = '로그인 성공';
        accountStatus.className = 'status ok';
        jwtOut.textContent = issuedJwt || JSON.stringify(data, null, 2);
        if (pushTokenToCli(issuedJwt, 'account_jwt')) {
          accountStatus.textContent = '로그인 성공. CLI에 토큰 적용 중...';
        }
      } catch (err) {
        accountStatus.textContent = '네트워크 오류';
        accountStatus.className = 'status err';
        jwtOut.textContent = String(err);
      }
    });

    btnCopyJwt.addEventListener('click', async () => {
      const value = issuedJwt || String(jwtOut.textContent || '').trim();
      if (!value) return;
      await navigator.clipboard.writeText(value);
      accountStatus.textContent = 'JWT 복사 완료';
      accountStatus.className = 'status ok';
    });

    btnVerifyToken.addEventListener('click', async () => {
      tokenStatus.textContent = '검증 중...';
      tokenStatus.className = 'status';
      tokenOut.textContent = '';
      const token = String(aiTokenEl.value || '').trim();
      if (!token) {
        tokenStatus.textContent = '토큰을 입력하세요.';
        tokenStatus.className = 'status err';
        return;
      }
      try {
        const res = await fetch('/v1/models', {
          method: 'GET',
          headers: { Authorization: `Bearer ${token}` },
        });
        const data = await res.json();
        tokenOut.textContent = JSON.stringify(data, null, 2);
        if (res.ok) {
          tokenStatus.textContent = '토큰 검증 성공';
          tokenStatus.className = 'status ok';
          if (pushTokenToCli(token, 'openai_token')) {
            tokenStatus.textContent = '토큰 검증 성공. CLI에 토큰 적용 중...';
          }
        } else {
          tokenStatus.textContent = '토큰 검증 실패';
          tokenStatus.className = 'status err';
        }
      } catch (err) {
        tokenStatus.textContent = '네트워크 오류';
        tokenStatus.className = 'status err';
        tokenOut.textContent = String(err);
      }
    });

    btnCopyToken.addEventListener('click', async () => {
      const value = String(aiTokenEl.value || '').trim();
      if (!value) return;
      await navigator.clipboard.writeText(value);
      tokenStatus.textContent = '토큰 복사 완료';
      tokenStatus.className = 'status ok';
    });
  </script>
</body>
</html>
"""


@router.get("/login", response_class=HTMLResponse)
async def login_page() -> HTMLResponse:
    """백엔드 내장 로그인 페이지 (GET)."""
    return HTMLResponse(content=_build_login_page_html())


@router.post("/register", response_model=User, status_code=status.HTTP_201_CREATED)
async def register_user(user: UserCreate, db: AsyncSession = Depends(get_db)):
    """
    새로운 사용자 계정을 생성합니다.
    """
    db_user = await crud_user.get_user_by_email(db, email=user.email)
    if db_user:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="이미 등록된 이메일입니다.")
    new_user = await crud_user.create_user(db=db, user_data=user)
    await db.commit()
    return new_user


@router.post("/login", response_model=Token)
async def login_for_access_token(form_data: OAuth2PasswordRequestForm = Depends(), db: AsyncSession = Depends(get_db)):
    """
    사용자 로그인 및 JWT 액세스 토큰 발급
    """
    user = await crud_user.get_user_by_email(db, email=form_data.username)
    if not user or not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="이메일 또는 비밀번호가 올바르지 않습니다.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    access_token_expires = timedelta(minutes=security.ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token = security.create_access_token(data={"sub": user.email}, expires_delta=access_token_expires)

    return {"access_token": access_token, "token_type": "bearer"}


@router.get("/me", response_model=User)
async def get_current_user_info(
    current_user: User = Depends(get_current_active_user),
):
    """
    현재 로그인한 사용자의 정보를 반환합니다.
    """
    return current_user


@router.put("/me", response_model=User)
async def update_current_user_profile(
    user_update: UserUpdate,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """
    현재 로그인한 사용자의 프로필 정보를 업데이트합니다.
    """
    db_user = await crud_user.get_user(db, current_user.user_id)
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="사용자를 찾을 수 없습니다.")

    try:
        updated_user = await crud_user.update_user(db, db_user, user_update)
        await db.commit()
        return updated_user
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

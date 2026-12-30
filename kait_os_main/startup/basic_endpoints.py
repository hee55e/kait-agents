from __future__ import annotations

import json
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from kait_os_main.contracts.api_routes import (
    AI_INSTANCES_TEST_PATH,
    API_BUILD_INFO_PATH,
    API_VERSION_PATH,
    AUTH_UNIVERSAL_CALLBACK_PATH,
    BUILD_INFO_PATH,
    DEMO_DEEP_SMOKE_PATH,
    AUTH_LOGIN_PATH,
    FAVICON_PATH,
    CONVERSATION_SESSIONS_TEST_PATH,
    HEALTH_PATH,
    LOADING_PATH,
    LOGIN_PATH,
    ROOT_PATH,
    TOOLS_LIST_PATH,
    VERSION_PATH,
)
from kait_os_main.utils.datetime_utils import get_utc_now
from kait_os_main.platforms.client.build_identity import get_build_identity, get_version_label
from kait_os_main.startup.boot_profile import mark_boot_checkpoint, snapshot_boot_profile
from kait_os_main.startup.policy import (
    is_production_environment,
    resolve_startup_status_in_health_payload_visibility,
    collect_startup_failures_by_severity,
)
from kait_os_main.startup.runtime_contracts import (
    APP_VERSION,
    resolve_frontend_build_dir,
)
from kait_os_main.startup.packaged_runtime_smoke import (
    collect_packaged_runtime_deep_smoke,
    is_packaged_deep_smoke_enabled,
)


def _build_loading_page_html(next_url: str) -> str:
    next_url_json = json.dumps(next_url)
    return (
        """
        <!doctype html>
        <html lang="ko">
        <head>
            <meta charset="utf-8"/>
            <meta name="viewport" content="width=device-width, initial-scale=1"/>
            <title>KAIT Loading</title>
            <script>
                (function () {
                    try {
                        const storedTheme = localStorage.getItem('kait-theme');
                        const theme = storedTheme === 'light' || storedTheme === 'dark'
                            ? storedTheme
                            : (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
                        document.documentElement.setAttribute('data-theme', theme);
                    } catch (_) {
                        document.documentElement.setAttribute('data-theme', 'dark');
                    }
                })();
            </script>
            <style>
                :root {
                    color-scheme: light dark;
                    --titlebar-height: 32px;
                    --header-height: 52px;
                    --bg: #0b1020;
                    --bg-accent: rgba(88, 101, 242, 0.18);
                    --titlebar-bg: #171a22;
                    --titlebar-border: rgba(255,255,255,0.08);
                    --header-bg: #1d2230;
                    --header-border: rgba(255,255,255,0.06);
                    --text: #e6edf3;
                    --muted: #9da7b3;
                    --surface: rgba(15, 23, 42, 0.42);
                    --surface-border: rgba(148, 163, 184, 0.16);
                    --accent: #7c71ff;
                    --accent-strong: #635bff;
                    --accent-soft: rgba(124, 113, 255, 0.16);
                    --ok: #22c55e;
                    --warn: #f59e0b;
                }
                html[data-theme="light"] {
                    --bg: #f6f7fb;
                    --bg-accent: rgba(99, 91, 255, 0.09);
                    --titlebar-bg: #fbfbfc;
                    --titlebar-border: rgba(24, 24, 27, 0.12);
                    --header-bg: #d8d4cf;
                    --header-border: rgba(24, 24, 27, 0.08);
                    --text: #18181b;
                    --muted: #5f6875;
                    --surface: rgba(255,255,255,0.7);
                    --surface-border: rgba(148, 163, 184, 0.2);
                    --accent: #6d5efc;
                    --accent-strong: #574cf7;
                    --accent-soft: rgba(87, 76, 247, 0.14);
                }
                html, body {
                    height: 100%;
                }
                body {
                    margin: 0;
                    font-family: Inter, 'Pretendard Variable', 'Pretendard', 'Noto Sans KR', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
                    background: radial-gradient(1200px 600px at 20% 0%, var(--bg-accent), transparent 48%), var(--bg);
                    color: var(--text);
                }
                .loading-shell {
                    min-height: 100vh;
                    display: flex;
                    flex-direction: column;
                    overflow: hidden;
                    background: inherit;
                }
                .loading-titlebar {
                    height: var(--titlebar-height);
                    display: flex;
                    align-items: center;
                    justify-content: space-between;
                    padding: 0 10px 0 12px;
                    background: var(--titlebar-bg);
                    border-bottom: 1px solid var(--titlebar-border);
                    flex-shrink: 0;
                    box-sizing: border-box;
                }
                .loading-titlebar__brand {
                    display: flex;
                    align-items: center;
                    gap: 10px;
                    color: var(--muted);
                    font-size: 12px;
                    font-weight: 500;
                    letter-spacing: 0.01em;
                }
                .loading-titlebar__menu {
                    width: 14px;
                    display: grid;
                    gap: 3px;
                }
                .loading-titlebar__menu span {
                    height: 1px;
                    background: currentColor;
                    opacity: 0.72;
                    display: block;
                }
                .loading-titlebar__logo {
                    width: 14px;
                    height: 14px;
                    border-radius: 4px;
                    border: 1px solid color-mix(in srgb, var(--accent-strong) 72%, transparent);
                    background: color-mix(in srgb, var(--accent) 24%, transparent);
                    box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent-soft) 72%, transparent);
                    box-sizing: border-box;
                }
                .loading-titlebar__controls {
                    display: flex;
                    align-items: center;
                    gap: 8px;
                    opacity: 0.48;
                }
                .loading-titlebar__control {
                    width: 10px;
                    height: 10px;
                    border-radius: 2px;
                    border: 1px solid currentColor;
                    color: var(--muted);
                    box-sizing: border-box;
                }
                .loading-header-placeholder {
                    height: var(--header-height);
                    flex-shrink: 0;
                    border-bottom: 1px solid var(--header-border);
                    background: var(--header-bg);
                }
                .loading-main {
                    position: relative;
                    flex: 1 1 auto;
                    min-height: 0;
                    display: flex;
                    align-items: center;
                    justify-content: center;
                    padding: 40px 24px;
                    overflow: hidden;
                }
                .loading-ambient {
                    position: absolute;
                    inset: -30%;
                    pointer-events: none;
                    background:
                        radial-gradient(circle at 30% 35%, color-mix(in srgb, var(--accent) 16%, transparent) 0%, transparent 42%),
                        radial-gradient(circle at 70% 65%, color-mix(in srgb, var(--accent) 10%, transparent) 0%, transparent 48%);
                    opacity: 0.9;
                }
                .loading-content {
                    position: relative;
                    z-index: 1;
                    width: min(540px, calc(100vw - 48px));
                    display: flex;
                    flex-direction: column;
                    align-items: center;
                    text-align: center;
                    gap: 18px;
                }
                .loading-emblem {
                    position: relative;
                    width: 120px;
                    height: 120px;
                }
                .loading-emblem__core {
                    position: absolute;
                    top: 50%;
                    left: 50%;
                    width: 28px;
                    height: 28px;
                    border-radius: 8px;
                    transform: translate(-50%, -50%);
                    border: 2px solid color-mix(in srgb, var(--accent-strong) 82%, transparent);
                    background: color-mix(in srgb, var(--accent) 18%, transparent);
                    box-shadow: 0 0 24px color-mix(in srgb, var(--accent-soft) 78%, transparent);
                }
                .loading-emblem__ring {
                    position: absolute;
                    inset: 8px;
                    border-radius: 999px;
                    border: 1px solid color-mix(in srgb, var(--accent) 30%, transparent);
                }
                .loading-emblem__ring--one {
                    transform: rotate(22deg);
                }
                .loading-emblem__ring--two {
                    inset: 18px;
                    transform: rotate(-18deg);
                    border-color: color-mix(in srgb, var(--text) 16%, transparent);
                }
                .loading-label {
                    font-size: 0.9rem;
                    font-weight: 700;
                    letter-spacing: 0.35em;
                    text-transform: uppercase;
                    color: var(--text);
                }
                .loading-status {
                    display: inline-flex;
                    align-items: center;
                    gap: 10px;
                    font-size: 14px;
                    color: var(--muted);
                }
                .loading-status__dot {
                    width: 10px;
                    height: 10px;
                    border-radius: 999px;
                    background: var(--warn);
                    animation: pulse 1.2s ease-in-out infinite;
                    box-shadow: 0 0 0 6px color-mix(in srgb, var(--warn) 14%, transparent);
                }
                @keyframes pulse {
                    0% { transform: scale(0.92); opacity: 0.64; }
                    50% { transform: scale(1.08); opacity: 1; }
                    100% { transform: scale(0.92); opacity: 0.64; }
                }
                .checks {
                    width: min(420px, 100%);
                    display: grid;
                    gap: 8px;
                    font-size: 12px;
                }
                .check {
                    display: flex;
                    justify-content: space-between;
                    align-items: center;
                    gap: 12px;
                    padding: 10px 12px;
                    background: var(--surface);
                    border: 1px solid var(--surface-border);
                    border-radius: 12px;
                    backdrop-filter: blur(12px);
                    -webkit-backdrop-filter: blur(12px);
                    box-sizing: border-box;
                }
                .check span:first-child {
                    overflow: hidden;
                    text-overflow: ellipsis;
                    white-space: nowrap;
                }
                .check span:last-child {
                    color: var(--muted);
                    flex-shrink: 0;
                }
                .ok {
                    color: var(--ok) !important;
                }
            </style>
        </head>
        <body>
            <div class="loading-shell">
                <div class="loading-titlebar" aria-hidden="true">
                    <div class="loading-titlebar__brand">
                        <div class="loading-titlebar__menu"><span></span><span></span><span></span></div>
                        <div class="loading-titlebar__logo"></div>
                        <span>KAIT Studio</span>
                    </div>
                    <div class="loading-titlebar__controls">
                        <span class="loading-titlebar__control"></span>
                        <span class="loading-titlebar__control"></span>
                        <span class="loading-titlebar__control"></span>
                    </div>
                </div>
                <div class="loading-header-placeholder" aria-hidden="true"></div>
                <main class="loading-main">
                    <div class="loading-ambient" aria-hidden="true"></div>
                    <section class="loading-content" aria-live="polite">
                        <div class="loading-emblem" aria-hidden="true">
                            <div class="loading-emblem__core"></div>
                            <div class="loading-emblem__ring loading-emblem__ring--one"></div>
                            <div class="loading-emblem__ring loading-emblem__ring--two"></div>
                        </div>
                        <div class="loading-label">KAIT</div>
                        <div class="loading-status">
                            <div class="loading-status__dot"></div>
                            <div id="status-text">로딩 상태 확인 중...</div>
                        </div>
                        <div class="checks" id="checks"></div>
                    </section>
                </main>
            </div>
            <script>
                const statusText = document.getElementById('status-text');
                const checksEl = document.getElementById('checks');
                const nextUrl = __NEXT_URL__;

                function renderChecks(checks) {
                    checksEl.innerHTML = '';
                    const keys = Object.keys(checks || {}).sort();
                    if (!keys.length) return;
                    for (const key of keys) {
                        const entry = checks[key] || {};
                        const ok = entry.ok === true;
                        const row = document.createElement('div');
                        row.className = 'check';
                        row.innerHTML = `<span>${key}</span><span class='${ok ? 'ok' : ''}'>${ok ? 'OK' : 'PENDING'}</span>`;
                        checksEl.appendChild(row);
                    }
                }

                async function poll() {
                    try {
                        const res = await fetch(`/health?ts=${Date.now()}`);
                        const data = await res.json();
                        if (data.startup) {
                            if (data.startup.checks) {
                                renderChecks(data.startup.checks);
                            }
                            if (data.startup.ok) {
                                statusText.textContent = '준비 완료. 이동합니다...';
                                setTimeout(() => { window.location.href = nextUrl; }, 400);
                                return;
                            }
                            if ((data.startup.failed_count || 0) > 0) {
                                statusText.textContent = '초기화 실패 감지: 서버 로그 확인 필요';
                            } else {
                                statusText.textContent = '초기화 진행 중...';
                            }
                        } else {
                            statusText.textContent = '서버 응답 확인됨. 이동합니다...';
                            setTimeout(() => { window.location.href = nextUrl; }, 400);
                            return;
                        }
                    } catch (e) {
                        statusText.textContent = '서버 응답 대기 중...';
                    }
                    setTimeout(poll, 800);
                }
                poll();
            </script>
        </body>
        </html>
        """.replace("__NEXT_URL__", next_url_json).strip()
    )


def setup_basic_endpoints(app: FastAPI, logger) -> None:
    """기본 엔드포인트 설정."""

    @app.get(ROOT_PATH, response_class=HTMLResponse)
    def read_root(request: Request):
        if request.query_params.get("code") and request.query_params.get("state"):
            return """
        <!DOCTYPE html>
        <html>
        <head>
            <title>KAIT AI OS</title>
            <style>
                body { font-family: sans-serif; background: #1e1e1e; color: #d4d4d4; display: flex; flex-direction: column; align-items: center; justify-content: center; height: 100vh; margin: 0; }
                .card { background: #252526; padding: 2rem; border-radius: 8px; box-shadow: 0 4px 6px rgba(0,0,0,0.3); text-align: center; max-width: 400px; }
                h1 { margin-top: 0; color: #61afef; }
                .status { margin-top: 1rem; padding: 0.5rem; border-radius: 4px; background: #333; }
                .success { color: #98c379; }
                .error { color: #e06c75; }
                .hidden { display: none; }
            </style>
        </head>
        <body>
            <div class="card">
                <h1>KAIT AI OS</h1>
                <p>System is running.</p>
                <div id="status" class="status hidden">Processing authentication...</div>
            </div>
            <script>
                const params = new URLSearchParams(window.location.search);
                const code = params.get('code');
                const state = params.get('state');
                const statusDiv = document.getElementById('status');

                if (code && state) {
                    statusDiv.textContent = '인증 마무리 중...';
                    statusDiv.classList.remove('hidden');

                    fetch(`__AUTH_UNIVERSAL_CALLBACK_PATH__?code=${code}&state=${state}`)
                        .then(async res => {
                            if (res.ok) {
                                statusDiv.innerHTML = '<span class="success">✓ 연결 완료!</span><br>이 창을 닫아도 됩니다.';
                                setTimeout(() => window.close(), 2000);
                            } else {
                                const text = await res.text();
                                statusDiv.innerHTML = `<span class="error">오류 발생</span><br>${text}`;
                            }
                        })
                        .catch(err => {
                            statusDiv.innerHTML = `<span class="error">네트워크 오류</span><br>${err}`;
                        });
                }
            </script>
        </body>
        </html>
        """.replace("__AUTH_UNIVERSAL_CALLBACK_PATH__", AUTH_UNIVERSAL_CALLBACK_PATH)
        if is_production_environment():
            try:
                frontend_build_dir = resolve_frontend_build_dir(require_index_html=True)
                if frontend_build_dir is not None:
                    return FileResponse(frontend_build_dir / "index.html")
            except Exception as exc:
                logger.warning("Production root HTML fallback path resolution skipped: %s", exc)

        return """
        <!DOCTYPE html>
        <html>
        <head>
            <title>KAIT AI OS</title>
            <style>
                body { font-family: sans-serif; background: #1e1e1e; color: #d4d4d4; display: flex; flex-direction: column; align-items: center; justify-content: center; height: 100vh; margin: 0; }
                .card { background: #252526; padding: 2rem; border-radius: 8px; box-shadow: 0 4px 6px rgba(0,0,0,0.3); text-align: center; max-width: 400px; }
                h1 { margin-top: 0; color: #61afef; }
                .status { margin-top: 1rem; padding: 0.5rem; border-radius: 4px; background: #333; }
                .success { color: #98c379; }
                .error { color: #e06c75; }
                .hidden { display: none; }
            </style>
        </head>
        <body>
            <div class="card">
                <h1>KAIT AI OS</h1>
                <p>System is running.</p>
                <div id="status" class="status hidden">Processing authentication...</div>
            </div>
        </body>
        </html>
        """

    @app.get(VERSION_PATH)
    @app.get(API_VERSION_PATH)
    def get_version_endpoint():
        return {"version": get_version_label(), "build_info_path": BUILD_INFO_PATH}

    @app.get(BUILD_INFO_PATH)
    @app.get(API_BUILD_INFO_PATH)
    def get_build_info_endpoint():
        return get_build_identity()

    @app.get(LOGIN_PATH, include_in_schema=False)
    def login_redirect():
        """백엔드 내장 로그인 페이지로 리다이렉트."""
        return RedirectResponse(url=AUTH_LOGIN_PATH, status_code=307)

    @app.get(FAVICON_PATH, include_in_schema=False)
    def favicon_noop():
        """기본 favicon 요청에 대한 404 방지."""
        return Response(status_code=204)

    @app.get(HEALTH_PATH)
    def health_check():
        mark_boot_checkpoint("http.health.requested", once=True)
        startup_results = dict(getattr(app.state, "startup_results", {}) or {})
        router_setup = getattr(app.state, "router_setup_diagnostics", None)
        if isinstance(router_setup, dict):
            router_setup_ok = bool(router_setup.get("ok"))
            router_setup_status = str(router_setup.get("status") or ("healthy" if router_setup_ok else "degraded")).lower()
            startup_results["router_setup"] = {
                "ok": router_setup_ok,
                "status": router_setup_status,
                "error": router_setup.get("error"),
                "failed_spec": router_setup.get("failed_spec"),
                "registered_specs": router_setup.get("registered_specs"),
                "total_specs": router_setup.get("total_specs"),
            }

        startup_failures, startup_failure_buckets = collect_startup_failures_by_severity(startup_results)
        has_startup_failures = bool(startup_failures)

        response = {
            "status": "degraded" if has_startup_failures else "healthy",
            "timestamp": get_utc_now().isoformat(),
            "version": APP_VERSION,
        }

        startup_policy = getattr(app.state, "startup_policy", None)
        include_startup_checks = resolve_startup_status_in_health_payload_visibility(startup_policy)

        if startup_results or include_startup_checks:
            if not has_startup_failures:
                mark_boot_checkpoint("http.health.first_healthy", once=True)
            startup_payload = {
                "ok": not has_startup_failures,
                "total_count": len(startup_results),
                "failed_count": len(startup_failures),
                "failed_checks": startup_failures,
            }
            if isinstance(startup_policy, dict):
                startup_payload["policy"] = startup_policy
                startup_payload["error_buckets"] = startup_policy.get(
                    "error_buckets",
                    startup_failure_buckets,
                )
            if include_startup_checks:
                startup_payload["checks"] = startup_results
                startup_payload["boot_profile"] = snapshot_boot_profile()
            if "error_buckets" not in startup_payload:
                startup_payload["error_buckets"] = startup_failure_buckets
            response["startup"] = startup_payload
        return response

    @app.get(LOADING_PATH, response_class=HTMLResponse)
    def loading_page(request: Request):
        mark_boot_checkpoint("http.loading_page.served", once=True)
        next_url = request.query_params.get("next", ROOT_PATH)
        return HTMLResponse(content=_build_loading_page_html(next_url))

    @app.get(DEMO_DEEP_SMOKE_PATH)
    def packaged_runtime_deep_smoke():
        if not is_packaged_deep_smoke_enabled():
            raise HTTPException(status_code=404, detail="Packaged runtime deep smoke endpoint is disabled.")
        return collect_packaged_runtime_deep_smoke(app)

    @app.get(AI_INSTANCES_TEST_PATH)
    def test_ai_instances():
        return {"message": "AI Instances endpoint is working", "instances": [], "count": 0}

    @app.get(CONVERSATION_SESSIONS_TEST_PATH)
    def test_conversation_sessions(ai_instance_id: str):
        return {
            "message": "Conversation sessions endpoint is working",
            "ai_instance_id": ai_instance_id,
            "sessions": [],
        }

    @app.get(TOOLS_LIST_PATH)
    def test_tools_list():
        return {"message": "Tools list endpoint is working", "tools": []}

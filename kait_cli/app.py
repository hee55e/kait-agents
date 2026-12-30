from __future__ import annotations

import asyncio
import json
import os
import queue
import secrets
import threading
import webbrowser
from dataclasses import dataclass
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlencode, urlparse, urlsplit, urlunsplit
from uuid import UUID

from kait_os_main.core.common.content import ensure_ucf, extract_text
from kait_os_main.kait_sdk.client import KAITClient
from kait_os_main.kait_sdk.exceptions import KAITAPIException
from kait_os_main.kait_sdk.models import AIInstance, SSEEvent

from .commands import (
    CommandCallbacks,
    build_palette_command_input,
    create_default_registry,
    parse_slash_command,
    process_slash_command,
)
from .commands.types import SlashCommandResult
from .output import CLIOutput
from .segment_stream import ChatSegmentStream, looks_like_diff

AUTH_NONE = "none"
AUTH_ACCOUNT_JWT = "account_jwt"
AUTH_API_TOKEN = "api_token"
# Backward-compat alias (tests/contracts and existing callers may still import this name).
AUTH_OPENAI_TOKEN = AUTH_API_TOKEN
API_TOKEN_PREFIXES = ("kait_ai_", "kait_dev_", "kait_live_")
OPENAI_TOKEN_PREFIXES = API_TOKEN_PREFIXES
LOGIN_CALLBACK_WAIT_SECONDS = 180
RESUME_HISTORY_RENDER_LIMIT = 80
AUTH_STATE_ENV_VAR = "KAIT_CLI_AUTH_STATE_PATH"
AUTH_STATE_DEFAULT_PATH = Path.home() / ".kait" / "cli_auth_state.json"
AUTH_STATE_VERSION = 1


def infer_token_auth_mode(token: str) -> str:
    normalized = token.strip()
    if normalized.startswith(API_TOKEN_PREFIXES):
        return AUTH_API_TOKEN
    return AUTH_ACCOUNT_JWT


def build_login_url(
    base_url: str,
    *,
    explicit_login_url: str | None = None,
) -> str:
    if explicit_login_url:
        trimmed = explicit_login_url.rstrip("/")
        if trimmed.endswith("/login"):
            return trimmed
        return f"{trimmed}/login"

    parsed = urlparse(base_url)
    scheme = parsed.scheme or "http"
    netloc = parsed.netloc or parsed.path
    path = parsed.path or ""
    normalized_path = path.rstrip("/")

    if normalized_path.endswith("/api/v1/auth"):
        target_path = f"{normalized_path}/login"
    elif normalized_path.endswith("/api/v1"):
        target_path = f"{normalized_path}/auth/login"
    elif normalized_path.endswith("/api"):
        target_path = f"{normalized_path}/v1/auth/login"
    else:
        target_path = f"{normalized_path}/api/v1/auth/login" if normalized_path else "/api/v1/auth/login"

    return f"{scheme}://{netloc}{target_path}"


def append_query_params(url: str, updates: dict[str, str]) -> str:
    """URL 쿼리스트링에 key/value를 병합한다."""
    parts = urlsplit(url)
    query_items = dict(parse_qsl(parts.query, keep_blank_values=True))
    query_items.update({k: v for k, v in updates.items() if v})
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query_items), parts.fragment))


def normalize_ai_session_summaries(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        sessions = payload.get("sessions")
        if isinstance(sessions, list):
            return [dict(item) for item in sessions if isinstance(item, dict)]
        return []
    if isinstance(payload, list):
        return [dict(item) for item in payload if isinstance(item, dict)]
    return []


def normalize_history_messages(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [dict(item) for item in payload if isinstance(item, dict)]
    return []


def extract_history_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if content in (None, ""):
        return ""
    try:
        return extract_text(ensure_ucf(content))
    except Exception:
        return str(content)


def extract_session_seed(payload: Any) -> UUID | None:
    if not isinstance(payload, dict):
        return None
    candidate = payload.get("session_seed") or payload.get("session_id")
    if not candidate:
        return None
    try:
        return UUID(str(candidate))
    except (TypeError, ValueError, AttributeError):
        return None


class CLILoginCallbackServer:
    """브라우저 인증 결과를 CLI로 전달받는 로컬 one-shot 콜백 서버."""

    def __init__(self, *, expected_state: str) -> None:
        self.expected_state = expected_state
        self._queue: queue.Queue[dict[str, str]] = queue.Queue(maxsize=1)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> str:
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:  # noqa: A003
                return

            def _send_html(self, status_code: int, body: str) -> None:
                payload = body.encode("utf-8", errors="replace")
                self.send_response(status_code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlsplit(self.path)
                if parsed.path != "/callback":
                    self._send_html(404, "<h1>Not Found</h1>")
                    return

                params = parse_qs(parsed.query)
                state = (params.get("state") or [""])[0]
                token = (params.get("token") or [""])[0]
                mode = (params.get("mode") or [""])[0]

                if state != server_ref.expected_state:
                    self._send_html(400, "<h1>Invalid state</h1>")
                    return
                if not token:
                    self._send_html(400, "<h1>Missing token</h1>")
                    return

                try:
                    server_ref._queue.put_nowait({"token": token, "mode": mode})
                except queue.Full:
                    pass

                self._send_html(
                    200,
                    "<h1>CLI Login Completed</h1><p>브라우저 인증이 CLI에 전달되었습니다. 이 창을 닫아도 됩니다.</p>",
                )
                threading.Thread(target=server_ref.stop, daemon=True).start()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{self._server.server_port}/callback"

    def wait_payload(self, timeout: float) -> dict[str, str] | None:
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def stop(self) -> None:
        if self._server is None:
            return
        try:
            self._server.shutdown()
            self._server.server_close()
        except Exception:
            pass
        self._server = None


def mask_token(token: str) -> str:
    value = token.strip()
    if len(value) <= 12:
        return value
    return f"{value[:8]}...{value[-4:]}"


def resolve_auth_state_path() -> Path:
    raw = os.getenv(AUTH_STATE_ENV_VAR, "").strip()
    if raw:
        return Path(raw).expanduser()
    return AUTH_STATE_DEFAULT_PATH


def normalize_base_url(base_url: str) -> str:
    return base_url.strip().rstrip("/")


@dataclass(frozen=True)
class AgentCLIOptions:
    base_url: str
    token: str | None = None
    email: str | None = None
    password: str | None = None
    ai_selector: str | None = None
    session_id: str | None = None
    raw_events: bool = False
    single_message: str | None = None
    login_url: str | None = None


@dataclass
class AgentCLIState:
    auth_mode: str = AUTH_NONE
    auth_identity: str | None = None
    auth_token: str | None = None
    selected_ai: AIInstance | None = None
    session_id: UUID | None = None
    raw_events: bool = False


class AgentCLIApp:
    def __init__(self, options: AgentCLIOptions, *, output: CLIOutput | None = None) -> None:
        self.options = options
        self.output = output or CLIOutput()
        self.state = AgentCLIState(raw_events=options.raw_events)
        self._auth_state_path = resolve_auth_state_path()
        self._client: KAITClient | None = None
        self._command_registry = create_default_registry(
            CommandCallbacks(
                login=self._cmd_login,
                ai=self._cmd_ai,
                resume=self._cmd_resume,
                session=self._cmd_session,
                raw=self._cmd_raw,
                clear=self._cmd_clear,
                exit_cli=self._cmd_exit,
            )
        )

        if options.session_id:
            maybe_uuid = self._parse_uuid(options.session_id)
            if maybe_uuid:
                self.state.session_id = maybe_uuid

    async def run(self) -> int:
        try:
            await self._bootstrap_auth_from_options()

            if self.options.single_message:
                if not self._is_authenticated():
                    self.output.error("비인증 상태입니다. `--token` 또는 `/login`으로 먼저 로그인하세요.")
                    return 2
                await self._chat_once(self.options.single_message)
                return 0

            await self._run_repl()
            return 0
        finally:
            await self._close_client()
            await self.output.aclose()

    async def _run_repl(self) -> None:
        self.output.banner(
            "KAIT Agent CLI Frontend",
            "인증 전 사용 가능. `/login`으로 계정 로그인 또는 AI 토큰 인증",
        )
        self.output.info(f"입력 UI 모드: {self.output.input_mode()}")
        if self.output.input_mode() != "fixed-tui":
            reason = self.output.input_mode_reason() or "unknown"
            self.output.warning(f"fixed-tui 비활성 원인: {reason}")
        slash_registry = tuple(self._command_registry)

        while True:
            try:
                user_input = (
                    await self.output.prompt_chat_input(
                        prompt_label=self._build_prompt().strip(),
                        toolbar_context=self._build_input_toolbar_context(),
                        slash_commands=slash_registry,
                    )
                ).strip()
            except KeyboardInterrupt:
                self.output.warning("\n중단 신호를 받았습니다. /exit로 종료하세요.")
                continue
            except EOFError:
                self.output.info("\n입력이 종료되어 CLI를 종료합니다.")
                break

            if not user_input:
                continue

            if user_input == "/":
                result = await self._run_slash_palette(initial_query="/")
                if result.message:
                    self.output.info(result.message)
                if result.exit_cli:
                    break
                continue

            if user_input.startswith("/"):
                if self._is_known_slash_command(user_input):
                    result = await process_slash_command(user_input, self._command_registry)
                else:
                    result = await self._run_slash_palette(initial_query=user_input)
                if result.message:
                    self.output.info(result.message)
                if result.exit_cli:
                    break
                continue

            await self._chat_once(user_input)

    def _build_prompt(self) -> str:
        if self.state.auth_mode == AUTH_NONE:
            return "you[guest]"
        ai_name = self.state.selected_ai.name if self.state.selected_ai else "no-ai"
        if self.state.auth_mode == AUTH_API_TOKEN:
            prefix = f"token:{ai_name}"
            if self.state.session_id:
                return f"you[{prefix}:{str(self.state.session_id)[:8]}]"
            return f"you[{prefix}]"
        if self.state.session_id:
            return f"you[{ai_name}:{str(self.state.session_id)[:8]}]"
        return f"you[{ai_name}]"

    def _build_input_toolbar_context(self) -> str:
        if self.state.auth_mode == AUTH_NONE:
            return "인증 필요: /login | / : 슬래시 검색"
        if self.state.selected_ai is None:
            return "/ai list, /ai use <번호|id|name> | / : 슬래시 검색"
        if self.state.session_id is None:
            return f"AI={self.state.selected_ai.name} | 새 세션(자동 생성) | / : 슬래시 검색"
        return f"AI={self.state.selected_ai.name} | session={str(self.state.session_id)[:8]} | / : 슬래시 검색"

    async def _chat_once(self, message: str) -> None:
        if not self._is_authenticated():
            self.output.warning("비인증 상태입니다. `/login`으로 먼저 인증하세요.")
            return

        self.output.user_bubble(message)
        await self._chat_once_conversation(message)

    async def _run_slash_palette(self, *, initial_query: str = "/") -> SlashCommandResult:
        registry = tuple(self._command_registry)
        if not registry:
            return SlashCommandResult("등록된 슬래시 명령이 없습니다.")

        try:
            selection = (await self.output.prompt_slash_palette(registry, initial_query=initial_query)).strip()
        except KeyboardInterrupt:
            return SlashCommandResult("명령 선택을 취소했습니다.")
        except EOFError:
            return SlashCommandResult("입력이 종료되어 명령 선택을 취소했습니다.")

        command_input, error = build_palette_command_input(selection, registry)
        if error:
            return SlashCommandResult(error)
        if not command_input:
            return SlashCommandResult("명령 선택을 취소했습니다.")

        return await process_slash_command(command_input, registry)

    def _is_known_slash_command(self, user_input: str) -> bool:
        parsed = parse_slash_command(user_input)
        if parsed is None:
            return False

        normalized = parsed.name.strip().lower()
        if not normalized:
            return False

        for command in self._command_registry:
            if command.name == normalized:
                return True
            if any(alias.strip().lower() == normalized for alias in command.aliases):
                return True
        return False

    async def _chat_once_conversation(self, message: str) -> None:
        client = self._require_client()
        selected_ai = self._require_selected_ai()
        session_seed = await self._ensure_conversation_session()

        stream = ChatSegmentStream(self.output, ai_name=selected_ai.name)
        try:
            async for event in client.conversation.stream(
                ai_instance_id=selected_ai.ai_instance_id,
                message=message,
                session_id=self.state.session_id,
                session_seed=session_seed,
            ):
                self._consume_event(stream, event)
        except KAITAPIException as exc:
            self.output.error(f"채팅 실패 ({exc.status_code}): {exc.detail}")
            return

        result = stream.finalize()
        if result.session_id:
            parsed = self._parse_uuid(result.session_id)
            if parsed:
                self.state.session_id = parsed

    def _consume_event(self, stream: ChatSegmentStream, event: SSEEvent) -> None:
        if self.state.raw_events:
            self.output.data_block({"event": event.event, "data": event.data}, title="Raw SSE")

        wrapper = {"event": event.event, "data": event.data}
        stream.consume(wrapper)

        if event.event in {"session_initialized", "pipeline_complete"}:
            session_id = event.data.get("session_id")
            parsed = self._parse_uuid(str(session_id)) if session_id else None
            if parsed:
                self.state.session_id = parsed

    async def _bootstrap_auth_from_options(self) -> None:
        try:
            if self.options.token:
                message = await self._authenticate_with_token(self.options.token)
                self.output.success(message)
                return
            if self.options.email and self.options.password:
                message = await self._authenticate_with_account(self.options.email, self.options.password)
                self.output.success(message)
                return
            restored = await self._restore_persisted_auth()
            if restored:
                self.output.success(restored)
        except Exception as exc:  # noqa: BLE001
            self.output.warning(f"초기 인증 실패: {exc}")
            await self._close_client()
            self._reset_auth_state()

    async def _authenticate_with_token(
        self,
        token: str,
        *,
        selector: str | None = None,
        persist: bool = True,
    ) -> str:
        mode = infer_token_auth_mode(token)
        if mode == AUTH_API_TOKEN:
            return await self._authenticate_with_api_token(token, selector=selector, persist=persist)
        return await self._authenticate_with_account_jwt(token, selector=selector, persist=persist)

    async def _authenticate_with_account(
        self,
        email: str,
        password: str,
        *,
        selector: str | None = None,
        persist: bool = True,
    ) -> str:
        candidate = KAITClient(base_url=self.options.base_url)
        try:
            token = await candidate.login(email, password)
            user = await candidate.get_current_user()
            await self._activate_client(
                candidate,
                auth_mode=AUTH_ACCOUNT_JWT,
                auth_identity=user.email,
                auth_token=token,
            )
            await self._refresh_conversation_context(selector=selector or self.options.ai_selector)
            if persist:
                self._persist_auth_state()
            return f"계정 로그인 완료: {user.email}"
        except Exception:
            await candidate.close()
            raise

    async def _authenticate_with_account_jwt(
        self,
        jwt_token: str,
        *,
        selector: str | None = None,
        persist: bool = True,
    ) -> str:
        candidate = KAITClient(base_url=self.options.base_url, token=jwt_token)
        try:
            user = await candidate.get_current_user()
            await self._activate_client(
                candidate,
                auth_mode=AUTH_ACCOUNT_JWT,
                auth_identity=user.email,
                auth_token=jwt_token,
            )
            await self._refresh_conversation_context(selector=selector or self.options.ai_selector)
            if persist:
                self._persist_auth_state()
            return f"계정 토큰 로그인 완료: {user.email}"
        except Exception:
            await candidate.close()
            raise

    async def _authenticate_with_api_token(
        self,
        api_token: str,
        *,
        selector: str | None = None,
        persist: bool = True,
    ) -> str:
        candidate = KAITClient(base_url=self.options.base_url, api_key=api_token)
        try:
            await self._activate_client(
                candidate,
                auth_mode=AUTH_API_TOKEN,
                auth_identity=mask_token(api_token),
                auth_token=api_token,
            )
            await self._refresh_conversation_context(selector=selector or self.options.ai_selector)
            if persist:
                self._persist_auth_state()
            selected_ai = self.state.selected_ai
            if selected_ai is None:
                raise RuntimeError("토큰으로 접근 가능한 AI 인스턴스가 없습니다.")
            return f"AI/API 토큰 로그인 완료: ai={selected_ai.name} ({selected_ai.ai_instance_id})"
        except Exception:
            await candidate.close()
            raise

    async def _activate_client(
        self,
        client: KAITClient,
        *,
        auth_mode: str,
        auth_identity: str | None,
        auth_token: str | None,
    ) -> None:
        if self._client is not None and self._client is not client:
            await self._client.close()
        self._client = client
        self.state.auth_mode = auth_mode
        self.state.auth_identity = auth_identity
        self.state.auth_token = auth_token
        self.state.selected_ai = None
        self.state.session_id = None

    async def _refresh_conversation_context(self, *, selector: str | None) -> None:
        instances = await self._list_ai_instances()
        if not instances:
            self.state.selected_ai = None
            return

        selected = self._resolve_ai_selection(instances, selector)
        if selected is None and self.state.selected_ai:
            selected = next(
                (item for item in instances if item.ai_instance_id == self.state.selected_ai.ai_instance_id),
                None,
            )
        if selected is None:
            selected = await self._select_recent_active_ai(instances)
        self.state.selected_ai = selected or instances[0]

    async def _cmd_login(self, args: list[str]) -> SlashCommandResult:
        if args and args[0].lower() == "logout":
            return await self._cmd_logout([])

        if not args:
            return await self._login_via_browser_callback()

        login_url = self._resolve_login_url()
        opened, error = self._open_login_browser(login_url)
        open_line = f"브라우저 열기 성공: {login_url}" if opened else f"브라우저 자동 열기 실패: {error}\n수동 접속: {login_url}"

        if args and args[0].lower() in {"account", "email"}:
            email = args[1] if len(args) > 1 else await self._prompt_login_value("email")
            password = args[2] if len(args) > 2 else await self._prompt_login_secret("password")
            if not email or not password:
                return SlashCommandResult(f"{open_line}\n이메일/비밀번호를 모두 입력해야 합니다.")
            try:
                result = await self._authenticate_with_account(email, password)
                return SlashCommandResult(f"{open_line}\n{result}")
            except Exception as exc:  # noqa: BLE001
                return SlashCommandResult(f"{open_line}\n로그인 실패: {exc}")

        if args and args[0].lower() in {"token", "ai-token"}:
            token = args[1] if len(args) > 1 else await self._prompt_login_secret("AI/API token")
            if not token:
                return SlashCommandResult(f"{open_line}\n토큰을 입력해야 합니다.")
            try:
                result = await self._authenticate_with_token(token)
                return SlashCommandResult(f"{open_line}\n{result}")
            except Exception as exc:  # noqa: BLE001
                return SlashCommandResult(f"{open_line}\n토큰 인증 실패: {exc}")

        return SlashCommandResult("사용법: /login [account|token|logout]")

    async def _login_via_browser_callback(self) -> SlashCommandResult:
        login_url = self._resolve_login_url()
        cli_state = secrets.token_urlsafe(24)
        callback_server = CLILoginCallbackServer(expected_state=cli_state)
        callback_url = callback_server.start()
        url_for_browser = append_query_params(
            login_url,
            {
                "cli_callback": callback_url,
                "cli_state": cli_state,
                "cli_source": "kait_cli",
            },
        )

        opened, error = self._open_login_browser(url_for_browser)
        open_line = (
            f"브라우저 열기 성공: {url_for_browser}"
            if opened
            else f"브라우저 자동 열기 실패: {error}\n수동 접속: {url_for_browser}"
        )

        payload = await asyncio.to_thread(callback_server.wait_payload, LOGIN_CALLBACK_WAIT_SECONDS)
        callback_server.stop()

        if payload is None:
            return SlashCommandResult(
                f"{open_line}\n{LOGIN_CALLBACK_WAIT_SECONDS}초 내 인증 콜백을 받지 못했습니다.\n"
                "브라우저에서 토큰을 복사해 `/login token`으로 직접 적용하세요."
            )

        token = payload.get("token", "").strip()
        if not token:
            return SlashCommandResult(f"{open_line}\n콜백에 토큰이 없어 인증에 실패했습니다.")

        try:
            result = await self._authenticate_with_token(token)
            mode = payload.get("mode") or "unknown"
            return SlashCommandResult(f"{open_line}\n브라우저 인증 완료(mode={mode}).\n{result}")
        except Exception as exc:  # noqa: BLE001
            return SlashCommandResult(f"{open_line}\n콜백 토큰 적용 실패: {exc}")

    async def _cmd_logout(self, _: list[str]) -> SlashCommandResult:
        await self._close_client()
        self._reset_auth_state()
        self._clear_persisted_auth_state()
        return SlashCommandResult("로그아웃 완료")

    async def _cmd_ai(self, args: list[str]) -> SlashCommandResult:
        if not self._is_authenticated():
            return SlashCommandResult("비인증 상태입니다. `/login`으로 로그인하세요.")
        return await self._cmd_ai_conversation_mode(args)

    async def _cmd_ai_conversation_mode(self, args: list[str]) -> SlashCommandResult:
        instances = await self._list_ai_instances()
        if not instances:
            return SlashCommandResult("AI Instance가 없습니다.")

        if not args:
            return SlashCommandResult(self._format_ai_instances(instances))

        if args[0] in {"show", "current"}:
            selected = self.state.selected_ai
            if not selected:
                return SlashCommandResult("선택된 AI가 없습니다.")
            return SlashCommandResult(f"현재 AI: {selected.name} ({selected.ai_instance_id})")

        sub = args[0].lower()
        if sub == "list":
            return SlashCommandResult(self._format_ai_instances(instances))

        if sub == "use":
            if len(args) < 2:
                return SlashCommandResult("사용법: /ai use <id|index|name>")
            target = self._resolve_ai_selection(instances, args[1])
            if target is None:
                return SlashCommandResult(f"대상을 찾지 못했습니다: {args[1]}")
            self.state.selected_ai = target
            self.state.session_id = None
            self._persist_auth_state()
            return SlashCommandResult(f"AI 전환 완료: {target.name} ({target.ai_instance_id})")

        return SlashCommandResult("사용법: /ai [list|show|use <id|index|name>]")

    def _format_ai_instances(self, instances: list[AIInstance]) -> str:
        lines: list[str] = []
        current_id = self.state.selected_ai.ai_instance_id if self.state.selected_ai else None
        for idx, instance in enumerate(instances, start=1):
            mark = " (current)" if current_id and instance.ai_instance_id == current_id else ""
            lines.append(f"{idx}. {instance.name} ({instance.ai_instance_id}){mark}")

        auth_identity = self.state.auth_identity or ""
        is_ai_bound_token = self.state.auth_mode == AUTH_API_TOKEN and auth_identity.startswith("kait_ai_")
        if is_ai_bound_token and len(instances) == 1:
            lines.append("")
            lines.append("참고: 현재 인증이 `kait_ai_*` 바운드 토큰이라 이 AI 1개만 노출됩니다.")
            lines.append("전체 AI 목록은 계정 로그인(JWT) 또는 사용자 API 키(kait_dev_*/kait_live_*)로 확인할 수 있습니다.")
        return "\n".join(lines)

    async def _cmd_resume(self, args: list[str]) -> SlashCommandResult:
        if not self._is_authenticated():
            return SlashCommandResult("비인증 상태입니다. `/login`으로 로그인하세요.")

        selected_ai = self.state.selected_ai
        if selected_ai is None:
            await self._refresh_conversation_context(selector=self.options.ai_selector)
            selected_ai = self.state.selected_ai
        if selected_ai is None:
            return SlashCommandResult("선택된 AI가 없습니다. `/ai use <id|index|name>`로 먼저 선택하세요.")
        sessions = await self._list_ai_sessions(selected_ai.ai_instance_id)

        sub = args[0].lower() if args else ""
        if sub == "show":
            if not self.state.session_id:
                return SlashCommandResult("현재 복원된 세션이 없습니다.")
            return SlashCommandResult(f"현재 세션: {self.state.session_id}")

        if sub == "new":
            self.state.session_id = None
            return SlashCommandResult("새 세션으로 전환했습니다.")

        if not sessions:
            return SlashCommandResult("복원 가능한 세션이 없습니다.")

        if not args:
            self._render_resume_sessions(sessions)
            try:
                selection = (
                    await self.output.prompt_chat_input(
                        prompt_label="resume",
                        toolbar_context="세션 선택: 번호/세션ID/new/cancel",
                        slash_commands=(),
                    )
                ).strip()
            except KeyboardInterrupt:
                return SlashCommandResult("세션 복원을 취소했습니다.")
            except EOFError:
                return SlashCommandResult("입력이 종료되어 세션 복원을 취소했습니다.")

            if not selection or selection.lower() in {"cancel", "c"}:
                return SlashCommandResult("세션 복원을 취소했습니다.")
            if selection.lower() in {"new", "n"}:
                self.state.session_id = None
                return SlashCommandResult("새 세션으로 전환했습니다.")

            target = self._resolve_session_selection(sessions, selection)
            if target is None:
                return SlashCommandResult(f"세션을 찾지 못했습니다: {selection}")
            return await self._resume_session(target)

        if sub == "list":
            self._render_resume_sessions(sessions)
            return SlashCommandResult("세션 목록을 출력했습니다. `/resume use <번호|세션ID|이름>`로 복원하세요.")

        if sub == "use":
            if len(args) < 2:
                return SlashCommandResult("사용법: /resume use <번호|세션ID|이름>")
            selector = " ".join(args[1:])
            target = self._resolve_session_selection(sessions, selector)
            if target is None:
                return SlashCommandResult(f"세션을 찾지 못했습니다: {selector}")
            return await self._resume_session(target)

        return SlashCommandResult("사용법: /resume [list|show|new|use <번호|세션ID|이름>]")

    async def _cmd_session(self, args: list[str]) -> SlashCommandResult:
        if not args or args[0] == "show":
            if not self.state.session_id:
                return SlashCommandResult("현재 세션 없음 (새 대화 시 자동 생성).")
            return SlashCommandResult(f"현재 세션: {self.state.session_id}")

        sub = args[0].lower()
        if sub == "new":
            self.state.session_id = None
            return SlashCommandResult("세션을 초기화했습니다. 다음 메시지부터 새 세션이 생성됩니다.")

        if sub == "set":
            if len(args) < 2:
                return SlashCommandResult("사용법: /session set <uuid>")
            parsed = self._parse_uuid(args[1])
            if not parsed:
                return SlashCommandResult(f"유효한 UUID가 아닙니다: {args[1]}")
            self.state.session_id = parsed
            return SlashCommandResult(f"세션 고정: {parsed}")

        return SlashCommandResult("사용법: /session [show|new|set <uuid>] (`/resume` 권장)")

    async def _cmd_raw(self, args: list[str]) -> SlashCommandResult:
        if not args or args[0] == "show":
            return SlashCommandResult(f"raw events: {'ON' if self.state.raw_events else 'OFF'}")

        mode = args[0].lower()
        if mode == "on":
            self.state.raw_events = True
        elif mode == "off":
            self.state.raw_events = False
        elif mode == "toggle":
            self.state.raw_events = not self.state.raw_events
        else:
            return SlashCommandResult("사용법: /raw [on|off|toggle|show]")
        return SlashCommandResult(f"raw events: {'ON' if self.state.raw_events else 'OFF'}")

    async def _cmd_clear(self, _: list[str]) -> SlashCommandResult:
        self.state.session_id = None
        self.output.clear_view()
        return SlashCommandResult("화면 및 세션을 초기화했습니다.")

    async def _cmd_exit(self, _: list[str]) -> SlashCommandResult:
        return SlashCommandResult("CLI를 종료합니다.", exit_cli=True)

    async def _list_ai_instances(self) -> list[AIInstance]:
        client = self._require_client()
        return await client.conversation.list_accessible_ai_instances()

    async def _ensure_conversation_session(self) -> UUID | None:
        if self.state.session_id is not None:
            return self.state.session_id

        client = self._require_client()
        try:
            payload = await client.conversation.issue_session_seed()
            seeded = extract_session_seed(payload)
            if seeded is not None:
                self.state.session_id = seeded
                return seeded
        except Exception as exc:  # noqa: BLE001
            self.output.warning(f"세션 시드 발급 실패(자동 생성으로 진행): {exc}")
        return self.state.session_id

    async def _list_ai_sessions(self, ai_instance_id: UUID) -> list[dict[str, Any]]:
        return await self._list_ai_sessions_with_limit(ai_instance_id, limit=200)

    async def _list_ai_sessions_with_limit(self, ai_instance_id: UUID, *, limit: int) -> list[dict[str, Any]]:
        client = self._require_client()
        payload = await client.conversation.list_sessions(ai_instance_id=ai_instance_id, limit=limit)
        return normalize_ai_session_summaries(payload)

    def _parse_iso_datetime(self, value: Any) -> datetime | None:
        if value in (None, ""):
            return None
        raw = str(value).strip()
        if not raw:
            return None
        normalized = raw.replace("Z", "+00:00") if raw.endswith("Z") else raw
        try:
            return datetime.fromisoformat(normalized)
        except ValueError:
            return None

    async def _select_recent_active_ai(self, instances: list[AIInstance]) -> AIInstance | None:
        if not instances:
            return None

        async def _fetch_latest(instance: AIInstance) -> tuple[AIInstance, datetime | None]:
            try:
                sessions = await self._list_ai_sessions_with_limit(instance.ai_instance_id, limit=1)
            except Exception:
                return instance, None
            if not sessions:
                return instance, None
            latest = sessions[0].get("last_message_time")
            return instance, self._parse_iso_datetime(latest)

        rows = await asyncio.gather(*(_fetch_latest(item) for item in instances))
        ranked = [row for row in rows if row[1] is not None]
        if not ranked:
            return None
        ranked.sort(key=lambda row: row[1], reverse=True)
        return ranked[0][0]

    async def _load_session_history(self, session_id: UUID) -> list[dict[str, Any]]:
        client = self._require_client()
        payload = await client.conversation._request(  # noqa: SLF001 - SDK 내부 리소스 재사용
            "GET",
            f"/api/v1/conversation/history/{session_id}",
        )
        return normalize_history_messages(payload)

    async def _resume_session(self, session: dict[str, Any]) -> SlashCommandResult:
        session_id = self._parse_uuid(str(session.get("session_id") or ""))
        if session_id is None:
            return SlashCommandResult("세션 ID가 유효하지 않아 복원할 수 없습니다.")

        self.state.session_id = session_id
        history = await self._load_session_history(session_id)
        self._render_loaded_history(history)

        session_name = str(session.get("name") or "unnamed")
        return SlashCommandResult(
            f"세션 복원 완료: {session_name} ({session_id}) · history={len(history)}"
        )

    def _render_resume_sessions(self, sessions: list[dict[str, Any]]) -> None:
        rows: list[str] = []
        current_id = str(self.state.session_id) if self.state.session_id else ""
        for index, session in enumerate(sessions, start=1):
            session_id = str(session.get("session_id") or "-")
            short_id = session_id[:8]
            message_count = int(session.get("message_count") or 0)
            updated = str(session.get("last_message_time") or "-")
            title = str(session.get("name") or session.get("summary") or "untitled")
            current_mark = " (current)" if current_id and current_id == session_id else ""
            rows.append(
                f"`{index}` `{short_id}` {title}{current_mark} · messages={message_count} · updated={updated}"
            )
        self.output.md_list(rows, title="Resume Sessions")

    def _render_loaded_history(self, history: list[dict[str, Any]]) -> None:
        if not history:
            self.output.info("세션 히스토리가 비어 있습니다.")
            return

        total_count = len(history)
        render_items = history[-RESUME_HISTORY_RENDER_LIMIT:]
        if total_count > len(render_items):
            self.output.info(
                f"히스토리 {total_count}개 중 최근 {len(render_items)}개를 표시합니다."
            )
        else:
            self.output.info(f"히스토리 {total_count}개를 로드했습니다.")

        ai_title = self.state.selected_ai.name if self.state.selected_ai else "AI"
        for item in render_items:
            sender = str(item.get("sender_type") or item.get("role") or "").lower()
            text = extract_history_text(item.get("content")).strip()
            if not text:
                continue

            if sender == "user":
                self.output.user_bubble(text)
                continue
            if sender in {"assistant", "ai"} or sender.startswith("ai:"):
                if looks_like_diff(text):
                    self.output.diff_block(text, title=ai_title, symbol=self.output.SYM_AI)
                else:
                    self.output.markdown_block(text, title=ai_title, symbol=self.output.SYM_AI)
                continue

            self.output.segment_card(
                title=f"History:{sender or 'message'}",
                body=text,
                symbol=self.output.SYM_WARN,
            )

    def _resolve_session_selection(self, sessions: list[dict[str, Any]], selector: str | None) -> dict[str, Any] | None:
        if not selector:
            return None

        normalized = selector.strip()
        if not normalized:
            return None

        if normalized.isdigit():
            index = int(normalized)
            if 1 <= index <= len(sessions):
                return sessions[index - 1]
            return None

        parsed_uuid = self._parse_uuid(normalized)
        if parsed_uuid:
            for session in sessions:
                if str(session.get("session_id") or "") == str(parsed_uuid):
                    return session

        normalized_lower = normalized.lower()
        for session in sessions:
            name = str(session.get("name") or "")
            if name and name.lower() == normalized_lower:
                return session

        for session in sessions:
            summary = str(session.get("summary") or "")
            if summary and normalized_lower in summary.lower():
                return session
        return None

    def _resolve_ai_selection(self, instances: list[AIInstance], selector: str | None) -> AIInstance | None:
        if not selector:
            return None

        normalized = selector.strip()
        if not normalized:
            return None

        if normalized.isdigit():
            index = int(normalized)
            if 1 <= index <= len(instances):
                return instances[index - 1]
            return None

        parsed_uuid = self._parse_uuid(normalized)
        if parsed_uuid:
            for instance in instances:
                if instance.ai_instance_id == parsed_uuid:
                    return instance

        normalized_lower = normalized.lower()
        for instance in instances:
            if instance.name.lower() == normalized_lower:
                return instance

        for instance in instances:
            if normalized_lower in instance.name.lower():
                return instance

        return None

    def _resolve_login_url(self) -> str:
        explicit = self.options.login_url or os.getenv("KAIT_LOGIN_URL")
        return build_login_url(
            base_url=self.options.base_url,
            explicit_login_url=explicit,
        )

    def _open_login_browser(self, login_url: str) -> tuple[bool, str | None]:
        try:
            opened = webbrowser.open(login_url, new=2)
            if opened:
                return True, None
            return False, "브라우저 핸들러가 URL을 열지 못했습니다."
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)

    async def _prompt_login_value(self, label: str) -> str:
        try:
            return (
                await self.output.prompt_chat_input(
                    prompt_label=f"login:{label}",
                    toolbar_context=f"{label} 입력 · Enter 전송",
                    slash_commands=(),
                )
            ).strip()
        except (KeyboardInterrupt, EOFError):
            return ""

    async def _prompt_login_secret(self, label: str) -> str:
        try:
            return (
                await self.output.prompt_secret_input(
                    prompt_label=f"login:{label}",
                    toolbar_context=f"{label} 입력 · 화면 마스킹 · Enter 전송",
                )
            ).strip()
        except (KeyboardInterrupt, EOFError):
            return ""

    def _parse_uuid(self, value: str | None) -> UUID | None:
        if not value:
            return None
        try:
            return UUID(str(value))
        except ValueError:
            return None

    def _is_authenticated(self) -> bool:
        return self._client is not None and self.state.auth_mode != AUTH_NONE

    def _require_client(self) -> KAITClient:
        if self._client is None:
            raise RuntimeError("Client is not initialized")
        return self._client

    def _require_selected_ai(self) -> AIInstance:
        if self.state.selected_ai is None:
            raise RuntimeError("No selected AI")
        return self.state.selected_ai

    def _reset_auth_state(self) -> None:
        self.state.auth_mode = AUTH_NONE
        self.state.auth_identity = None
        self.state.auth_token = None
        self.state.selected_ai = None
        self.state.session_id = None

    async def _restore_persisted_auth(self) -> str | None:
        payload = self._load_persisted_auth_state()
        if not payload:
            return None

        token = str(payload.get("token") or "").strip()
        if not token:
            self._clear_persisted_auth_state()
            return None

        selected_ai_id = str(payload.get("selected_ai_id") or "").strip()
        selector = selected_ai_id or self.options.ai_selector
        try:
            message = await self._authenticate_with_token(token, selector=selector, persist=True)
        except Exception as exc:  # noqa: BLE001
            self._clear_persisted_auth_state()
            await self._close_client()
            self._reset_auth_state()
            self.output.warning(f"저장된 인증 복원 실패: {exc} (저장 정보 삭제)")
            return None
        return f"저장된 인증 복원 완료: {message}"

    def _auth_state_key(self) -> str:
        return normalize_base_url(self.options.base_url)

    def _load_persisted_auth_state(self) -> dict[str, Any] | None:
        store = self._read_auth_state_store()
        targets = store.get("targets")
        if not isinstance(targets, dict):
            return None
        payload = targets.get(self._auth_state_key())
        if not isinstance(payload, dict):
            return None
        return payload

    def _persist_auth_state(self) -> None:
        token = (self.state.auth_token or "").strip()
        if not token:
            return

        store = self._read_auth_state_store()
        targets = store.get("targets")
        if not isinstance(targets, dict):
            targets = {}

        payload: dict[str, Any] = {
            "token": token,
            "auth_mode": self.state.auth_mode,
            "updated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        }
        if self.state.selected_ai is not None:
            payload["selected_ai_id"] = str(self.state.selected_ai.ai_instance_id)

        targets[self._auth_state_key()] = payload
        self._write_auth_state_store({"version": AUTH_STATE_VERSION, "targets": targets})

    def _clear_persisted_auth_state(self) -> None:
        store = self._read_auth_state_store()
        targets = store.get("targets")
        if not isinstance(targets, dict):
            return

        key = self._auth_state_key()
        if key not in targets:
            return

        targets.pop(key, None)
        if targets:
            self._write_auth_state_store({"version": AUTH_STATE_VERSION, "targets": targets})
            return

        try:
            self._auth_state_path.unlink()
        except FileNotFoundError:
            return
        except OSError as exc:
            self.output.warning(f"인증 상태 파일 정리 실패: {exc}")

    def _read_auth_state_store(self) -> dict[str, Any]:
        try:
            raw = self._auth_state_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as exc:
            self.output.warning(f"인증 상태 파일 읽기 실패: {exc}")
            return {}

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        if not isinstance(payload, dict):
            return {}
        return payload

    def _write_auth_state_store(self, payload: dict[str, Any]) -> None:
        try:
            self._auth_state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self._auth_state_path.with_suffix(f"{self._auth_state_path.suffix}.tmp")
            tmp_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            tmp_path.replace(self._auth_state_path)
            try:
                os.chmod(self._auth_state_path, 0o600)
            except OSError:
                pass
        except OSError as exc:
            self.output.warning(f"인증 상태 파일 저장 실패: {exc}")

    async def _close_client(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None

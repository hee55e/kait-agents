from __future__ import annotations

import argparse
import asyncio
import os
from collections.abc import Sequence

from .app import AgentCLIApp, AgentCLIOptions
from .output import CLIOutput


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kait-cli",
        description="KAIT 엔진 기반 Agent CLI Frontend",
    )
    parser.add_argument(
        "--base-url",
        default=os.getenv("KAIT_BASE_URL", "http://localhost:17801"),
        help="KAIT API base URL",
    )
    parser.add_argument(
        "--token",
        default=os.getenv("KAIT_TOKEN"),
        help="JWT 또는 AI/API 토큰 (kait_ai_*, kait_dev_*, kait_live_*)",
    )
    parser.add_argument("--email", default=os.getenv("KAIT_EMAIL"), help="로그인 이메일")
    parser.add_argument("--password", default=os.getenv("KAIT_PASSWORD"), help="로그인 비밀번호")
    parser.add_argument("--ai", dest="ai_selector", default=os.getenv("KAIT_AI"), help="초기 AI 선택 (id/index/name)")
    parser.add_argument("--session", dest="session_id", default=None, help="고정 세션 UUID")
    parser.add_argument("--login-url", default=os.getenv("KAIT_LOGIN_URL"), help="브라우저 로그인 페이지 URL")
    parser.add_argument("--raw-events", action="store_true", help="raw SSE 이벤트 출력")
    parser.add_argument("--message", dest="single_message", help="단일 메시지 실행 후 종료")
    parser.add_argument("--no-color", action="store_true", help="색상 출력 비활성화")
    return parser


async def _async_main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    options = AgentCLIOptions(
        base_url=args.base_url,
        token=args.token,
        email=args.email,
        password=args.password,
        ai_selector=args.ai_selector,
        session_id=args.session_id,
        raw_events=bool(args.raw_events),
        single_message=args.single_message,
        login_url=args.login_url,
    )
    output = CLIOutput(no_color=bool(args.no_color))
    app = AgentCLIApp(options, output=output)
    return await app.run()


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(_async_main(argv))


if __name__ == "__main__":
    raise SystemExit(main())

"""Bounded JSON CLI for managed-restart v2 runtime readiness evidence."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from kait_os_main.services.execution.managed_restart_runtime_contract import (
    ManagedRestartRuntimeError,
    complete_managed_restart_operation,
    describe_managed_restart_resume_envelope,
    fail_managed_restart_before_launcher_invocation,
    mark_managed_restart_verification_required_after_launcher_invocation,
    parse_managed_restart_runtime_environment,
    record_managed_restart_component,
    settle_managed_restart_post_launcher_unverified,
    verify_managed_restart_component,
    verify_managed_restart_operation,
    verify_ordinary_start_admission,
)


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_cli_usage_error",
            {"message": str(message)[:500]},
        )


def _uuid_argument(value: str) -> str:
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError, AttributeError) as exc:
        raise argparse.ArgumentTypeError("UUID required") from exc


def _positive_int_argument(value: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("positive integer required") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("positive integer required")
    return parsed


def _integer_argument(value: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("integer required") from exc


def _json_object_argument(value: str) -> dict[str, Any]:
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise argparse.ArgumentTypeError("JSON object required") from exc
    if not isinstance(parsed, dict):
        raise argparse.ArgumentTypeError("JSON object required")
    return parsed


def _json_object_file_argument(value: str) -> dict[str, Any]:
    try:
        content = Path(value).read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise argparse.ArgumentTypeError("readable UTF-8 JSON file required") from exc
    return _json_object_argument(content)


def build_parser() -> argparse.ArgumentParser:
    parser = _JsonArgumentParser(prog="managed-restart-runtime")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("verify-operation")
    verify_component = subcommands.add_parser("verify-component")
    verify_component.add_argument("--component", required=True)
    record_component = subcommands.add_parser("record-component")
    record_component.add_argument("--component", required=True)
    record_component.add_argument("--actual-process-generation", type=_uuid_argument)
    record_component.add_argument("--pid", type=_positive_int_argument)
    subcommands.add_parser("complete")
    subcommands.add_parser("fail-before-launcher-invocation")

    post_launcher = subcommands.add_parser("mark-post-launcher-unverified")
    post_launcher.add_argument("--launcher-exit-code", required=True, type=_integer_argument)
    diagnostics = post_launcher.add_mutually_exclusive_group(required=True)
    diagnostics.add_argument("--diagnostics-json", type=_json_object_argument)
    diagnostics.add_argument(
        "--diagnostics-json-file", dest="diagnostics_json", type=_json_object_file_argument
    )
    subcommands.add_parser("ordinary-start-admission")
    settle_post_launcher = subcommands.add_parser("settle-post-launcher-unverified")
    settle_post_launcher.add_argument("--operation-id", type=_uuid_argument)
    subcommands.add_parser("resume-envelope")
    return parser


def _bounded_json(payload: dict[str, Any], *, limit: int = 16_384) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if len(encoded.encode("utf-8")) <= limit:
        return encoded
    fallback = {
        "ok": False,
        "error": {
            "code": "managed_restart_runtime_output_too_large",
            "detail": {"limit_bytes": limit},
        },
    }
    return json.dumps(fallback, sort_keys=True, separators=(",", ":"))


async def _run(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "ordinary-start-admission":
        return await verify_ordinary_start_admission()
    if args.command == "settle-post-launcher-unverified":
        operation_id = args.operation_id
        if operation_id is None:
            binding = parse_managed_restart_runtime_environment()
            if binding is not None:
                operation_id = str(binding.operation_id)
        return await settle_managed_restart_post_launcher_unverified(
            operation_id=operation_id
        )
    if args.command == "resume-envelope":
        return await describe_managed_restart_resume_envelope()
    binding = parse_managed_restart_runtime_environment()
    if binding is None:
        raise ManagedRestartRuntimeError("managed_restart_runtime_environment_absent")
    if args.command == "verify-operation":
        return await verify_managed_restart_operation(binding)
    if args.command == "verify-component":
        return await verify_managed_restart_component(binding, component=args.component)
    if args.command == "record-component":
        return await record_managed_restart_component(
            binding,
            component=args.component,
            actual_process_generation=args.actual_process_generation,
            pid=args.pid,
        )
    if args.command == "complete":
        return await complete_managed_restart_operation(binding)
    if args.command == "fail-before-launcher-invocation":
        return await fail_managed_restart_before_launcher_invocation(binding)

    if args.command == "mark-post-launcher-unverified":
        diagnostics = dict(args.diagnostics_json)
        diagnostics["launcher_exit_code"] = args.launcher_exit_code
        return await mark_managed_restart_verification_required_after_launcher_invocation(
            binding,
            diagnostics=diagnostics,
        )
    raise ManagedRestartRuntimeError(
        "managed_restart_runtime_command_invalid", {"command": str(args.command)}
    )


async def _run_with_database_cleanup(args: argparse.Namespace) -> dict[str, Any]:
    """Run one bounded command and close any lazily imported async DB engine.

    The CLI is a short-lived process.  Leaving asyncpg connections for interpreter
    teardown can emit a ``ResourceWarning`` on stderr after the JSON response.  The
    PowerShell restart supervisor treats stdout as the machine-readable channel,
    but closing the engine here also keeps stderr free of misleading leak warnings.
    """

    try:
        return await _run(args)
    finally:
        database_module = sys.modules.get("kait_os_main.db_models.database")
        engine = getattr(database_module, "engine", None)
        dispose = getattr(engine, "dispose", None)
        if callable(dispose):
            try:
                await dispose()
            except (OSError, RuntimeError):
                # Runtime connection teardown failures must not replace the command result.
                pass


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        payload = asyncio.run(_run_with_database_cleanup(args))
        print(_bounded_json(payload))
        return 0
    except ManagedRestartRuntimeError as exc:
        print(
            _bounded_json(
                {"ok": False, "error": {"code": exc.code, "detail": exc.detail}}
            )
        )
        return 2
    except KeyboardInterrupt:
        print(
            _bounded_json(
                {"ok": False, "error": {"code": "managed_restart_runtime_interrupted", "detail": {}}}
            )
        )
        return 130
    except Exception as exc:
        print(
            _bounded_json(
                {
                    "ok": False,
                    "error": {
                        "code": "managed_restart_runtime_unexpected_failure",
                        "detail": {"error_type": type(exc).__name__},
                    },
                }
            )
        )
        return 3


if __name__ == "__main__":
    sys.exit(main())
